"""Source registration and ingestion of raw datasets into storage and the catalog."""

from __future__ import annotations

import hashlib
import shutil
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from uuid import UUID, uuid4

from .catalog import Catalog
from .config import Settings
from .errors import ConflictError, ExplorerError, NotFoundError
from .generator import GeneratorParams, generate_raw
from .raw import RawMetadata, load_raw
from .storage import LAYOUT, SCHEMA_VERSION, MeasurementStore, StorageOptions
from .timeaxis import from_us, to_us


def source_checksum(meta: RawMetadata) -> str:
    """Identify a measurement series by its values and coordinates."""
    identity = "|".join(map(str, (
        meta.measurements_sha256, to_us(meta.start_time), meta.sampling_frequency_hz,
        meta.channel_spacing_m, meta.distance_origin_m,
    )))
    return hashlib.sha256(identity.encode()).hexdigest()


class IngestionService:
    def __init__(self, settings: Settings, catalog: Catalog, store: MeasurementStore) -> None:
        self.settings = settings
        self.catalog = catalog
        self.store = store

    def generate(self, params: GeneratorParams) -> dict[str, Any]:
        """Generate a raw dataset under the data directory and register it as a source."""
        source_id = uuid4()
        directory = self.settings.raw_dir / str(source_id)
        meta = generate_raw(params, directory, max_values=self.settings.max_generated_samples)
        try:
            checksum = source_checksum(meta)
            existing = self.catalog.find_source(checksum=checksum)
            if existing is not None:
                raise ConflictError(
                    f"Identical data is already registered as source '{existing['name']}'. "
                    "Change the seed or other parameters.",
                    {"source_id": str(existing["id"])},
                )
            self.catalog.add_source(
                source_id=source_id, name=meta.name, kind="synthetic", raw_path=str(directory.resolve()),
                checksum=checksum, metadata=meta.model_dump(mode="json"),
            )
        except BaseException:
            shutil.rmtree(directory, ignore_errors=True)
            raise
        return self.catalog.get_source(source_id)

    def ingest_path(self, directory: str | Path, options: StorageOptions) -> dict[str, Any]:
        """Register (if needed) and ingest a raw dataset directory from the local filesystem."""
        path = Path(directory).resolve()
        started = datetime.now(timezone.utc)
        try:
            meta = load_raw(path).metadata
        except ExplorerError as exc:
            self._record_failure(str(path), options, started, exc)
            raise
        checksum = source_checksum(meta)
        source = self.catalog.find_source(raw_path=str(path), checksum=checksum)
        if source is None:
            source = self.catalog.add_source(
                name=meta.name, kind="synthetic" if meta.generator else "file", raw_path=str(path),
                checksum=checksum, metadata=meta.model_dump(mode="json"),
            )
        elif source["checksum"] != checksum:
            exc = ConflictError(f"{path} changed since it was registered as source {source['id']}")
            self._record_failure(str(path), options, started, exc, source["id"])
            raise exc
        return self.ingest_source(source["id"], options)

    def ingest_source(self, source_id: UUID, options: StorageOptions) -> dict[str, Any]:
        source = self.catalog.get_source(source_id)
        started = datetime.now(timezone.utc)
        dataset_id = uuid4()
        with self.catalog.source_lock(source_id):
            current = self.catalog.get_source(source_id)
            if current["dataset_id"] is not None:
                raise ConflictError(
                    f"Source '{source['name']}' has already been imported",
                    {"dataset_id": str(current["dataset_id"])},
                )
            try:
                if not Path(source["raw_path"]).is_dir():
                    raise NotFoundError(f"Raw data for source '{source['name']}' is missing: {source['raw_path']}")
                raw = load_raw(source["raw_path"])
                meta = raw.metadata
                if source_checksum(meta) != source["checksum"]:
                    raise ConflictError(f"Raw data for source '{source['name']}' changed after registration")
                files = self.store.write(str(dataset_id), raw, options)
                axis = meta.axis
                dataset = {
                    "id": dataset_id,
                    "name": meta.name,
                    "source_id": source_id,
                    "start_time": from_us(axis.start_us),
                    "end_time": from_us(axis.end_us),
                    "sampling_frequency_hz": meta.sampling_frequency_hz,
                    "n_samples": meta.n_samples,
                    "n_channels": meta.n_channels,
                    "channel_spacing_m": meta.channel_spacing_m,
                    "distance_origin_m": meta.distance_origin_m,
                    "units": meta.units,
                    "data_type": meta.dtype,
                    "schema_version": SCHEMA_VERSION,
                    "storage_layout": LAYOUT,
                    "partition_duration_s": options.partition_duration_s,
                    "row_group_size": options.row_group_size,
                    "compression": options.compression,
                    "processing_history": [{
                        "operation": "ingest",
                        "at": started.isoformat(),
                        "input_format": f"{meta.format}/v{meta.format_version}",
                    }],
                }
                self.catalog.register_dataset(dataset, files, {
                    "source_id": source_id,
                    "dataset_id": dataset_id,
                    "input_path": source["raw_path"],
                    "status": "succeeded",
                    "options": options.model_dump(),
                    "files_written": len(files),
                    "rows_written": sum(f.row_count for f in files),
                    "started_at": started,
                })
            except Exception as exc:
                self.store.remove(str(dataset_id))
                self._record_failure(source["raw_path"], options, started, exc, source_id)
                raise
        return self.catalog.get_dataset(dataset_id)

    def _record_failure(self, path: str, options: StorageOptions, started: datetime,
                        exc: Exception, source_id: UUID | None = None) -> None:
        self.catalog.add_record({
            "source_id": source_id,
            "input_path": path,
            "status": "failed",
            "options": options.model_dump(),
            "error": str(exc),
            "started_at": started,
        })
