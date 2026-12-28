"""Typed request and response models for the REST API."""

from __future__ import annotations

from datetime import datetime
from typing import Any, Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field

from .generator import GeneratorParams


class ErrorDetail(BaseModel):
    code: str
    message: str
    details: Any = None


class ErrorResponse(BaseModel):
    error: ErrorDetail


class Health(BaseModel):
    status: Literal["ok", "degraded"]
    version: str
    catalog: Literal["ok", "unavailable"]
    detail: str | None = None


class AppConfig(BaseModel):
    max_query_samples: int
    max_generated_samples: int
    partition_duration_s: float
    row_group_size: int
    compression: str
    compression_codecs: list[str]
    generator_defaults: GeneratorParams


class Source(BaseModel):
    id: UUID
    name: str
    kind: str
    raw_path: str
    checksum: str
    metadata: dict[str, Any]
    created_at: datetime
    dataset_id: UUID | None = None


class ImportRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)

    source_id: UUID
    partition_duration_s: float | None = Field(None, gt=0, le=86_400)
    row_group_size: int | None = Field(None, ge=1, le=2_000_000)
    compression: Literal["zstd", "snappy", "gzip", "lz4", "none"] | None = None


class Dataset(BaseModel):
    id: UUID
    name: str
    source_id: UUID
    source_kind: str
    start_time: datetime
    end_time: datetime
    duration_s: float
    sampling_frequency_hz: float
    n_samples: int
    n_channels: int
    channel_spacing_m: float
    min_distance_m: float
    max_distance_m: float
    units: str
    data_type: str
    schema_version: int
    storage_layout: str
    partition_duration_s: float
    row_group_size: int
    compression: str
    processing_history: list[dict[str, Any]]
    created_at: datetime
    file_count: int
    row_count: int
    storage_bytes: int
    raw_value_bytes: int


class DatasetDetail(Dataset):
    generator: dict[str, Any]
    ground_truth: dict[str, Any]


class ParquetFile(BaseModel):
    dataset_id: UUID
    partition_index: int
    path: str
    start_time: datetime
    end_time: datetime
    min_channel: int
    max_channel: int
    row_count: int
    file_size: int
    compression: str


class IngestionRecord(BaseModel):
    id: UUID
    source_id: UUID | None
    dataset_id: UUID | None
    input_path: str
    status: Literal["succeeded", "failed"]
    options: dict[str, Any]
    files_written: int
    rows_written: int
    error: str | None
    started_at: datetime
    finished_at: datetime


class QueryStats(BaseModel):
    elapsed_ms: float
    files_total: int
    files_read: int
    row_groups_total: int
    row_groups_read: int
    rows_scanned: int
    rows_returned: int
    bytes_read: int
    sample_limit: int


class Measurements(BaseModel):
    dataset_id: UUID
    start_time: datetime | None
    end_time: datetime | None
    first_sample_index: int
    times_s: list[float] = Field(description="Seconds after the dataset start time, one per row")
    channels: list[int]
    distances_m: list[float]
    values: list[list[float]] = Field(description="Rows follow times_s, columns follow channels")
    units: str
    stats: QueryStats
