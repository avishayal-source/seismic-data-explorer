"""Typed request and response models for the REST API."""

from __future__ import annotations

from datetime import datetime
from typing import Any, Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field

from .generator import GeneratorParams

Strategy = Literal["time", "spatial", "time_spatial"]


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


class LevelRange(BaseModel):
    minimum: int
    maximum: int
    default: int


class AppConfig(BaseModel):
    max_query_samples: int
    max_generated_samples: int
    partition_duration_s: float
    row_group_size: int
    compression: str
    compression_codecs: list[str]
    generator_defaults: GeneratorParams
    partition_strategy: Strategy
    channels_per_partition: int
    compression_level: int | None
    compression_levels: dict[str, LevelRange]
    max_benchmark_samples: int
    benchmark_patterns: dict[str, str]



class Source(BaseModel):
    id: UUID
    name: str
    kind: str
    raw_path: str
    checksum: str
    metadata: dict[str, Any]
    created_at: datetime
    dataset_id: UUID | None = None


class LayoutOptions(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)

    strategy: Strategy | None = None
    partition_duration_s: float | None = Field(None, gt=0, le=86_400)
    channels_per_partition: int | None = Field(None, ge=1, le=2_048)
    row_group_size: int | None = Field(None, ge=1, le=2_000_000)
    compression: Literal["zstd", "zstandard", "snappy", "gzip", "lz4", "none", "uncompressed"] | None = None
    compression_level: int | None = None


class ImportRequest(LayoutOptions):
    source_id: UUID


class LayoutRequest(LayoutOptions):
    name: str | None = Field(None, min_length=1, max_length=120)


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
    layout_id: UUID = Field(description="Primary storage layout")
    layout_count: int
    partition_strategy: Strategy
    total_storage_bytes: int


class DatasetDetail(Dataset):
    generator: dict[str, Any]
    ground_truth: dict[str, Any]


class ParquetFile(BaseModel):
    dataset_id: UUID
    layout_id: UUID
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
    metadata_lookup_ms: float
    parquet_retrieval_ms: float
    files_total: int
    files_candidates: int = Field(description="Files matching along the layout's primary partition axis")
    files_read: int = Field(description="Files opened")
    accessed_file_bytes: int = Field(description="Combined on-disk size of the opened files, not bytes read")
    row_groups_total: int
    row_groups_read: int
    rows_scanned: int
    rows_returned: int
    bytes_read: int = Field(description="Compressed size of the decoded column chunks, from Parquet metadata")
    sample_limit: int


class Measurements(BaseModel):
    dataset_id: UUID
    layout_id: UUID
    start_time: datetime | None
    end_time: datetime | None
    first_sample_index: int
    times_s: list[float] = Field(description="Seconds after the dataset start time, one per row")
    channels: list[int]
    distances_m: list[float]
    values: list[list[float]] = Field(description="Rows follow times_s, columns follow channels")
    units: str
    stats: QueryStats


class StorageLayout(BaseModel):
    id: UUID
    dataset_id: UUID
    name: str
    strategy: Strategy
    partition_duration_s: float | None
    channels_per_partition: int | None
    row_group_size: int
    compression: str
    compression_level: int | None
    location: str
    file_count: int
    row_count: int
    storage_bytes: int
    compression_ratio: float
    ingestion_ms: float
    created_at: datetime
    primary: bool


class RowGroupInfo(BaseModel):
    index: int
    num_rows: int
    uncompressed_bytes: int


class ColumnInfo(BaseModel):
    name: str
    physical_type: str
    compression: str
    encodings: list[str]
    compressed_bytes: int
    uncompressed_bytes: int


class ParquetFileDetail(ParquetFile):
    num_rows: int
    num_row_groups: int
    format_version: str
    created_by: str
    footer_bytes: int
    layout: str
    row_groups: list[RowGroupInfo]
    columns: list[ColumnInfo]


class BenchmarkResult(BaseModel):
    layout_key: str
    layout_exists: bool
    pattern: str
    correct: bool
    error: str | None
    samples: int
    limited: bool
    runs: int
    min_ms: float | None
    median_ms: float | None
    max_ms: float | None
    mean_ms: float | None
    latencies_ms: list[float]
    metadata_lookup_ms: float | None
    parquet_retrieval_ms: float | None
    files_candidates: int
    files_read: int
    row_groups_read: int
    rows_scanned: int
    accessed_file_bytes: int


class BenchmarkLayout(BaseModel):
    key: str
    name: str
    strategy: Strategy
    partition_duration_s: float | None
    channels_per_partition: int | None
    row_group_size: int
    compression: str
    compression_level: int | None
    file_count: int
    row_count: int
    storage_bytes: int
    ingestion_ms: float
    compression_ratio: float


class BenchmarkRun(BaseModel):
    id: UUID
    dataset_id: UUID
    dataset_name: str
    name: str
    config: dict[str, Any]
    layouts: list[BenchmarkLayout]
    correct: bool
    duration_ms: float
    created_at: datetime


class BenchmarkDetail(BenchmarkRun):
    results: list[BenchmarkResult]
