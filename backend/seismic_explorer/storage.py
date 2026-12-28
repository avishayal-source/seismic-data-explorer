"""Partitioned Parquet storage for measurements.

Each row is one measurement. Rows inside a file are ordered by time, then channel.
Every file covers a contiguous block of time samples and channels.
"""

from __future__ import annotations

import shutil
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path
from typing import Literal, Protocol

import numpy as np
import pyarrow as pa
import pyarrow.parquet as pq
from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator, model_validator

from .config import COMPRESSION_CODECS, Settings, compression_levels
from .errors import InvalidInputError, RawFormatError, StorageInconsistencyError
from .raw import RawDataset

LAYOUT = "time_partitioned_v1"
SCHEMA_VERSION = 1
MAX_FILES = 5_000

SCHEMA = pa.schema(
    [
        pa.field("timestamp", pa.timestamp("us", tz="UTC"), nullable=False),
        pa.field("channel", pa.int32(), nullable=False),
        pa.field("distance", pa.float64(), nullable=False),
        pa.field("value", pa.float32(), nullable=False),
    ],
    metadata={"seismic.schema_version": str(SCHEMA_VERSION), "seismic.layout": LAYOUT},
)


def normalize_codec(codec: str) -> str:
    codec = codec.strip().lower()
    return {"uncompressed": "none", "zstandard": "zstd"}.get(codec, codec)


class StorageOptions(BaseModel):
    """Configuration of one physical storage layout."""

    model_config = ConfigDict(extra="forbid", allow_inf_nan=False, frozen=True)

    strategy: Literal["time", "spatial", "time_spatial"] = "time"
    partition_duration_s: float = Field(2.0, gt=0, le=86_400)
    channels_per_partition: int = Field(8, ge=1, le=2_048)
    row_group_size: int = Field(ge=1, le=2_000_000)
    compression: str
    compression_level: int | None = None

    @field_validator("compression")
    @classmethod
    def _codec(cls, value: str) -> str:
        codec = normalize_codec(value)
        if codec not in COMPRESSION_CODECS:
            raise ValueError(f"compression must be one of {', '.join(COMPRESSION_CODECS)}")
        return codec

    @model_validator(mode="after")
    def _level(self) -> "StorageOptions":
        if self.compression_level is not None:
            levels = compression_levels(self.compression)
            if levels is None:
                raise ValueError(f"{self.compression} does not support a compression level")
            if not levels[0] <= self.compression_level <= levels[1]:
                raise ValueError(f"{self.compression} compression_level must be between {levels[0]} and {levels[1]}")
        return self

    @property
    def layout_name(self) -> str:
        return f"{self.strategy}_partitioned_v1"

    @classmethod
    def resolve(cls, settings: Settings, **overrides: object) -> "StorageOptions":
        values = {
            "strategy": settings.partition_strategy,
            "partition_duration_s": settings.partition_duration_s,
            "channels_per_partition": settings.channels_per_partition,
            "row_group_size": settings.row_group_size,
            "compression": settings.compression,
            "compression_level": settings.compression_level or None,
        }
        overrides = {k: v for k, v in overrides.items() if v is not None}
        if "compression" in overrides and "compression_level" not in overrides:
            if normalize_codec(str(overrides["compression"])) != settings.compression:
                values["compression_level"] = None
        values.update(overrides)
        try:
            return cls(**values)
        except ValidationError as exc:
            problems = [e["msg"].removeprefix("Value error, ") if not e["loc"] else f"{e['loc'][0]}: "
                        f"{e['msg'].removeprefix('Value error, ')}" for e in exc.errors()]
            raise InvalidInputError(f"Invalid storage options: {'; '.join(problems)}", problems) from exc


@dataclass(frozen=True)
class StoredFile:
    partition_index: int
    path: str  # relative to the storage root
    start_us: int
    end_us: int
    min_channel: int
    max_channel: int
    row_count: int
    file_size: int
    compression: str


@dataclass(frozen=True)
class MeasurementChunk:
    timestamps_us: np.ndarray
    channels: np.ndarray
    values: np.ndarray


@dataclass
class ReadStats:
    files_read: int = 0
    row_groups_total: int = 0
    row_groups_read: int = 0
    rows_scanned: int = 0
    bytes_read: int = 0
    accessed_file_bytes: int = 0


class MeasurementStore(Protocol):
    """Interface between ingestion/query and a physical layout."""

    def write(self, layout_id: str, raw: RawDataset, options: StorageOptions) -> list[StoredFile]: ...

    def read(
        self,
        files: list[StoredFile],
        start_us: int,
        end_us: int,
        min_channel: int,
        max_channel: int,
        stats: ReadStats,
    ) -> Iterator[MeasurementChunk]: ...

    def remove(self, layout_id: str) -> None: ...


def partition_blocks(n_samples: int, n_channels: int, frequency_hz: float,
                     options: StorageOptions) -> list[tuple[int, int, int, int]]:
    """Split the grid into half-open (t0, t1, c0, c1) blocks, time-major."""
    t_step = n_samples
    if options.strategy in ("time", "time_spatial"):
        t_step = max(1, int(round(options.partition_duration_s * frequency_hz)))
    c_step = n_channels if options.strategy == "time" else options.channels_per_partition
    count = -(-n_samples // t_step) * -(-n_channels // c_step)
    if count > MAX_FILES:
        raise InvalidInputError(f"Partitions are too small: this layout would create {count:,} files "
                                f"(limit {MAX_FILES:,})")
    return [(t, min(t + t_step, n_samples), c, min(c + c_step, n_channels))
            for t in range(0, n_samples, t_step) for c in range(0, n_channels, c_step)]


class ParquetStore:
    def __init__(self, root: Path) -> None:
        self.root = Path(root).resolve()

    def resolve(self, relative: str) -> Path:
        path = (self.root / relative).resolve()
        if path == self.root or not path.is_relative_to(self.root):
            raise StorageInconsistencyError(f"Registered path escapes the storage root: {relative}")
        return path

    def write(self, layout_id: str, raw: RawDataset, options: StorageOptions) -> list[StoredFile]:
        final = self.resolve(layout_id)
        if final.exists():
            raise StorageInconsistencyError(f"Storage location {layout_id} already exists")
        meta = raw.metadata
        blocks = partition_blocks(meta.n_samples, meta.n_channels, meta.sampling_frequency_hz, options)
        staging = self.root / f".staging-{layout_id}"
        shutil.rmtree(staging, ignore_errors=True)
        staging.mkdir(parents=True)
        try:
            schema = SCHEMA.with_metadata({**SCHEMA.metadata, b"seismic.layout": options.layout_name.encode()})
            files = [self._write_block(staging, layout_id, i, block, raw, options, schema)
                     for i, block in enumerate(blocks)]
            staging.rename(final)
        except BaseException:
            shutil.rmtree(staging, ignore_errors=True)
            raise
        return files

    def _write_block(self, staging: Path, layout_id: str, index: int, block: tuple[int, int, int, int],
                     raw: RawDataset, options: StorageOptions, schema: pa.Schema) -> StoredFile:
        start, stop, c0, c1 = block
        meta = raw.metadata
        axis = meta.axis
        width = c1 - c0
        channels = np.arange(c0, c1, dtype=np.int32)
        distances = meta.distances()[c0:c1]
        # Build each table from whole time steps so writes stay bounded in memory.
        steps_per_chunk = max(1, min(options.row_group_size, 262_144) // width)
        name = f"partition-{index:05d}.parquet"
        path = staging / name
        buffer: list[pa.Table] = []
        buffered = 0
        writer_args: dict[str, object] = {"compression": options.compression}
        if options.compression_level is not None:
            writer_args["compression_level"] = options.compression_level
        with pq.ParquetWriter(path, schema, use_dictionary=["channel", "distance"], **writer_args) as writer:
            for chunk_start in range(start, stop, steps_per_chunk):
                chunk_stop = min(chunk_start + steps_per_chunk, stop)
                values = np.ascontiguousarray(raw.measurements[chunk_start:chunk_stop, c0:c1])
                if not np.isfinite(values).all():
                    raise RawFormatError(f"Non-finite values near sample {chunk_start}")
                count = chunk_stop - chunk_start
                table = pa.Table.from_arrays(
                    [
                        pa.array(np.repeat(axis.timestamps_us(chunk_start, chunk_stop), width),
                                 type=schema.field("timestamp").type),
                        pa.array(np.tile(channels, count)),
                        pa.array(np.tile(distances, count)),
                        pa.array(values.reshape(-1)),
                    ],
                    schema=schema,
                )
                buffer.append(table)
                buffered += table.num_rows
                if buffered >= options.row_group_size:
                    pending = pa.concat_tables(buffer)
                    flush = (pending.num_rows // options.row_group_size) * options.row_group_size
                    writer.write_table(pending.slice(0, flush), row_group_size=options.row_group_size)
                    buffered = pending.num_rows - flush
                    buffer = [pending.slice(flush)] if buffered else []
            if buffered:
                writer.write_table(pa.concat_tables(buffer), row_group_size=options.row_group_size)

        if pq.read_metadata(path).num_rows != (stop - start) * width:
            raise StorageInconsistencyError(f"{name} was not written completely")
        return StoredFile(
            partition_index=index,
            path=f"{layout_id}/{name}",
            start_us=axis.timestamp_us(start),
            end_us=axis.timestamp_us(stop - 1),
            min_channel=c0,
            max_channel=c1 - 1,
            row_count=(stop - start) * width,
            file_size=path.stat().st_size,
            compression=options.compression,
        )

    def _open(self, stored: StoredFile) -> pq.ParquetFile:
        path = self.resolve(stored.path)
        if not path.is_file():
            raise StorageInconsistencyError(f"Registered Parquet file is missing: {stored.path}")
        try:
            parquet = pq.ParquetFile(path)
        except (pa.ArrowException, OSError) as exc:
            raise StorageInconsistencyError(f"Cannot open Parquet file {stored.path}: {exc}") from exc
        if parquet.metadata.num_rows != stored.row_count or path.stat().st_size != stored.file_size:
            parquet.close()
            raise StorageInconsistencyError(f"Parquet file {stored.path} does not match its catalog entry")
        return parquet

    def read(
        self,
        files: list[StoredFile],
        start_us: int,
        end_us: int,
        min_channel: int,
        max_channel: int,
        stats: ReadStats,
    ) -> Iterator[MeasurementChunk]:
        for stored in files:
            parquet = self._open(stored)
            try:
                yield from self._read_file(parquet, stored, start_us, end_us, min_channel, max_channel, stats)
            finally:
                parquet.close()

    def _read_file(self, parquet: pq.ParquetFile, stored: StoredFile, start_us: int, end_us: int,
                   min_channel: int, max_channel: int, stats: ReadStats) -> Iterator[MeasurementChunk]:
            footer = parquet.metadata
            stats.files_read += 1
            stats.accessed_file_bytes += stored.file_size
            stats.row_groups_total += footer.num_row_groups
            for rg in range(footer.num_row_groups):
                group = footer.row_group(rg)
                if not _overlaps(group, 0, start_us, end_us) or not _overlaps(group, 1, min_channel, max_channel):
                    continue
                try:
                    table = parquet.read_row_group(rg, columns=["timestamp", "channel", "value"])
                except (pa.ArrowException, OSError) as exc:
                    raise StorageInconsistencyError(f"Cannot read Parquet file {stored.path}: {exc}") from exc
                stats.row_groups_read += 1
                stats.rows_scanned += table.num_rows
                stats.bytes_read += sum(group.column(i).total_compressed_size for i in (0, 1, 3))
                ts = table.column("timestamp").cast(pa.int64()).to_numpy()
                ch = table.column("channel").to_numpy()
                values = table.column("value").to_numpy()
                mask = (ts >= start_us) & (ts <= end_us) & (ch >= min_channel) & (ch <= max_channel)
                if mask.any():
                    yield MeasurementChunk(ts[mask], ch[mask], values[mask])

    def remove(self, layout_id: str) -> None:
        shutil.rmtree(self.resolve(layout_id), ignore_errors=True)

    def inspect(self, stored: StoredFile) -> dict[str, object]:
        """Describe one file from its Parquet footer."""
        parquet = self._open(stored)
        try:
            footer = parquet.metadata
            groups = [footer.row_group(i) for i in range(footer.num_row_groups)]
            columns = []
            for c in range(footer.num_columns):
                chunks = [g.column(c) for g in groups]
                columns.append({
                    "name": footer.schema.column(c).name,
                    "physical_type": footer.schema.column(c).physical_type,
                    "compression": chunks[0].compression if chunks else "UNCOMPRESSED",
                    "encodings": sorted({e for ch in chunks for e in ch.encodings}),
                    "compressed_bytes": sum(ch.total_compressed_size for ch in chunks),
                    "uncompressed_bytes": sum(ch.total_uncompressed_size for ch in chunks),
                })
            meta = parquet.schema_arrow.metadata or {}
            return {
                "num_rows": footer.num_rows,
                "num_row_groups": footer.num_row_groups,
                "format_version": str(footer.format_version),
                "created_by": footer.created_by or "",
                "footer_bytes": footer.serialized_size,
                "layout": meta.get(b"seismic.layout", b"").decode(),
                "row_groups": [
                    {"index": i, "num_rows": g.num_rows, "uncompressed_bytes": g.total_byte_size}
                    for i, g in enumerate(groups[:100])
                ],
                "columns": columns,
            }
        finally:
            parquet.close()


def _overlaps(group: pq.RowGroupMetaData, column: int, low: int, high: int) -> bool:
    chunk = group.column(column)
    if not chunk.is_stats_set or not chunk.statistics.has_min_max:
        return True
    stats = chunk.statistics
    return stats.min_raw <= high and stats.max_raw >= low
