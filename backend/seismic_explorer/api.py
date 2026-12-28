"""FastAPI application."""

from __future__ import annotations

import logging
from datetime import datetime
from typing import Annotated, Any
from uuid import UUID

import numpy as np
from fastapi import FastAPI, Query, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from fastapi.staticfiles import StaticFiles
from starlette.exceptions import HTTPException as StarletteHTTPException

from . import __version__
from .api_models import (
    AppConfig, Dataset, DatasetDetail, ErrorResponse, Health, ImportRequest,
    IngestionRecord, Measurements, ParquetFile, Source,
)
from .app import Explorer
from .config import COMPRESSION_CODECS, Settings, load_settings
from .errors import ExplorerError
from .generator import GeneratorParams
from .timeaxis import US_PER_SECOND, from_us, to_us

log = logging.getLogger(__name__)


def _error(status: int, code: str, message: str, details: Any = None) -> JSONResponse:
    return JSONResponse(status_code=status, content={"error": {"code": code, "message": message, "details": details}})


def _dataset(row: dict[str, Any]) -> dict[str, Any]:
    origin = row["distance_origin_m"]
    return {
        **row,
        "duration_s": row["n_samples"] / row["sampling_frequency_hz"],
        "min_distance_m": origin,
        "max_distance_m": origin + (row["n_channels"] - 1) * row["channel_spacing_m"],
        "raw_value_bytes": row["n_samples"] * row["n_channels"] * 4,
    }


def _compact(values: np.ndarray) -> list[list[float]]:
    """Shorten float32 values to the 9 significant digits that round-trip exactly."""
    if values.size == 0:
        return []
    text = np.char.mod("%.9g", values.astype(np.float64).ravel())
    return text.astype(np.float64).reshape(values.shape).tolist()


def create_app(settings: Settings | None = None) -> FastAPI:
    settings = settings or load_settings()
    explorer = Explorer.create(settings)
    app = FastAPI(
        title="Seismic Data Explorer",
        version=__version__,
        responses={code: {"model": ErrorResponse} for code in (404, 409, 413, 422, 503)},
    )
    app.state.explorer = explorer

    @app.exception_handler(ExplorerError)
    async def explorer_error(_: Request, exc: ExplorerError) -> JSONResponse:
        if exc.status_code >= 500:
            log.error("%s: %s", exc.code, exc.message)
        return _error(exc.status_code, exc.code, exc.message, exc.details)

    @app.exception_handler(RequestValidationError)
    async def validation_error(_: Request, exc: RequestValidationError) -> JSONResponse:
        details = [
            {"field": ".".join(str(p) for p in e["loc"] if p not in ("body", "query", "path")),
             "message": e["msg"].removeprefix("Value error, ")}
            for e in exc.errors()
        ]
        message = "; ".join(f"{d['field']}: {d['message']}" if d["field"] else d["message"] for d in details)
        return _error(422, "validation_error", message, details)

    @app.exception_handler(StarletteHTTPException)
    async def http_error(_: Request, exc: StarletteHTTPException) -> JSONResponse:
        return _error(exc.status_code, "http_error", str(exc.detail))

    @app.exception_handler(Exception)
    async def unexpected_error(_: Request, exc: Exception) -> JSONResponse:
        log.exception("Unhandled API error", exc_info=exc)
        return _error(500, "internal_error", "An unexpected server error occurred")

    @app.get("/api/health", response_model=Health, responses={503: {"model": Health}})
    def health() -> Any:
        try:
            explorer.catalog.ping()
        except ExplorerError as exc:
            body = Health(status="degraded", version=__version__, catalog="unavailable", detail=exc.message)
            return JSONResponse(status_code=503, content=body.model_dump())
        return Health(status="ok", version=__version__, catalog="ok")

    @app.get("/api/config", response_model=AppConfig)
    def config() -> AppConfig:
        return AppConfig(
            max_query_samples=settings.max_query_samples,
            max_generated_samples=settings.max_generated_samples,
            partition_duration_s=settings.partition_duration_s,
            row_group_size=settings.row_group_size,
            compression=settings.compression,
            compression_codecs=list(COMPRESSION_CODECS),
            generator_defaults=GeneratorParams(),
        )

    @app.get("/api/sources", response_model=list[Source])
    def list_sources() -> Any:
        return explorer.catalog.list_sources()

    @app.post("/api/sources/generate", response_model=Source, status_code=201)
    def generate(params: GeneratorParams) -> Any:
        return explorer.ingestion.generate(params)

    @app.post("/api/datasets/import", response_model=Dataset, status_code=201)
    def import_dataset(request: ImportRequest) -> Any:
        options = explorer.storage_options(**request.model_dump(exclude={"source_id"}))
        return _dataset(explorer.ingestion.ingest_source(request.source_id, options))

    @app.get("/api/datasets", response_model=list[Dataset])
    def list_datasets() -> Any:
        return [_dataset(row) for row in explorer.catalog.list_datasets()]

    @app.get("/api/datasets/{dataset_id}", response_model=DatasetDetail)
    def get_dataset(dataset_id: UUID) -> Any:
        row = explorer.catalog.get_dataset(dataset_id)
        meta = explorer.catalog.get_source(row["source_id"])["metadata"]
        return {**_dataset(row), "generator": meta.get("generator", {}), "ground_truth": meta.get("ground_truth", {})}

    @app.get("/api/datasets/{dataset_id}/files", response_model=list[ParquetFile])
    def list_files(dataset_id: UUID) -> list[ParquetFile]:
        explorer.catalog.get_dataset(dataset_id)
        return [
            ParquetFile(
                dataset_id=dataset_id,
                partition_index=f.partition_index,
                path=str(explorer.store.resolve(f.path)),
                start_time=from_us(f.start_us),
                end_time=from_us(f.end_us),
                min_channel=f.min_channel,
                max_channel=f.max_channel,
                row_count=f.row_count,
                file_size=f.file_size,
                compression=f.compression,
            )
            for f in explorer.catalog.list_files(dataset_id)
        ]

    @app.get("/api/datasets/{dataset_id}/measurements", response_model=Measurements)
    def measurements(
        dataset_id: UUID,
        start: Annotated[datetime | None, Query(description="Inclusive start; naive values are UTC")] = None,
        end: Annotated[datetime | None, Query(description="Inclusive end; naive values are UTC")] = None,
        min_channel: Annotated[int | None, Query(ge=0, le=2**31 - 1)] = None,
        max_channel: Annotated[int | None, Query(ge=0, le=2**31 - 1)] = None,
    ) -> Any:
        result = explorer.query.query(dataset_id, start, end, min_channel, max_channel)
        dataset = explorer.catalog.get_dataset(dataset_id)
        plan = result.plan
        origin = to_us(dataset["start_time"])
        channels = list(range(plan.min_channel, plan.max_channel + 1)) if plan.size else []
        return Measurements(
            dataset_id=dataset_id,
            start_time=from_us(result.timestamps_us[0]) if plan.size else None,
            end_time=from_us(result.timestamps_us[-1]) if plan.size else None,
            first_sample_index=plan.first,
            times_s=((result.timestamps_us - origin) / US_PER_SECOND).tolist(),
            channels=channels,
            distances_m=[dataset["distance_origin_m"] + c * dataset["channel_spacing_m"] for c in channels],
            values=_compact(result.values),
            units=dataset["units"],
            stats=result.stats,
        )

    @app.get("/api/ingestion-records", response_model=list[IngestionRecord])
    def ingestion_records(limit: Annotated[int, Query(ge=1, le=200)] = 20) -> Any:
        return explorer.catalog.list_records(limit)

    if settings.frontend_dir and (settings.frontend_dir / "index.html").is_file():
        app.mount("/", StaticFiles(directory=settings.frontend_dir, html=True), name="frontend")

    return app
