"""Time-partitioned Parquet storage for measurements.

Each row is one measurement. Rows are ordered by time, then channel. Every file
covers a contiguous window of the sampling grid and all channels of the dataset.
"""

from __future__ import annotations

import shutil
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path
from typing import Protocol

import numpy as np
import pyarrow as pa
import pyarrow.parquet as pq
from pydantic import BaseModel, ConfigDict, Field

from .config import COMPRESSION_CODECS, Settings
from .errors import InvalidInputError, RawFormatError, StorageInconsistencyError
from .raw import RawDataset

LAYOUT = "time_partitioned_v1"
SCHEMA_VERSION = 1

SCHEMA = pa.schema(
    [
        pa.field("timestamp", pa.timestamp("us", tz="UTC"), nullable=False),
        pa.field("channel", pa.int32(), nullable=False),
        pa.field("distance", pa.float64(), nullable=False),
        pa.field("value", pa.float32(), nullable=False),
    ],
    metadata={"seismic.schema_version": str(SCHEMA_VERSION), "seismic.layout": LAYOUT},
)


class StorageOptions(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False, frozen=True)

    partition_duration_s: float = Field(gt=0, le=86_400)
    row_group_size: int = Field(ge=1, le=2_000_000)
    compression: str

    @classmethod
    def resolve(cls, settings: Settings, **overrides: object) -> "StorageOptions":
        values = {
            "partition_duration_s": settings.partition_duration_s,
            "row_group_size": settings.row_group_size,
            "compression": settings.compression,
        }
        values.update({k: v for k, v in overrides.items() if v is not None})
        try:
            options = cls(**values)
        except ValueError as exc:
            raise InvalidInputError(f"Invalid storage options: {exc}") from exc
        if options.compression not in COMPRESSION_CODECS:
            raise InvalidInputError(f"compression must be one of {', '.join(COMPRESSION_CODECS)}")
        return options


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


class MeasurementStore(Protocol):
    """Interface between ingestion/query and a physical layout."""

    def write(self, dataset_id: str, raw: RawDataset, options: StorageOptions) -> list[StoredFile]: ...

    def read(
        self,
        files: list[StoredFile],
        start_us: int,
        end_us: int,
        min_channel: int,
        max_channel: int,
        stats: ReadStats,
    ) -> Iterator[MeasurementChunk]: ...

    def remove(self, dataset_id: str) -> None: ...


class ParquetStore:
    def __init__(self, root: Path) -> None:
        self.root = Path(root).resolve()

    def resolve(self, relative: str) -> Path:
        path = (self.root / relative).resolve()
        if not path.is_relative_to(self.root):
            raise StorageInconsistencyError(f"Registered path escapes the storage root: {relative}")
        return path

    def write(self, dataset_id: str, raw: RawDataset, options: StorageOptions) -> list[StoredFile]:
        final = self.root / dataset_id
        staging = self.root / f".staging-{dataset_id}"
        shutil.rmtree(staging, ignore_errors=True)
        staging.mkdir(parents=True)
        try:
            files = self._write_partitions(staging, dataset_id, raw, options)
            staging.rename(final)
        except BaseException:
            shutil.rmtree(staging, ignore_errors=True)
            raise
        return files

    def _write_partitions(
        self, staging: Path, dataset_id: str, raw: RawDataset, options: StorageOptions
    ) -> list[StoredFile]:
        meta = raw.metadata
        axis = meta.axis
        n_channels = meta.n_channels
        per_partition = max(1, int(round(options.partition_duration_s * meta.sampling_frequency_hz)))
        if (meta.n_samples + per_partition - 1) // per_partition > 5_000:
            raise InvalidInputError("partition_duration_s is too small: it would create more than 5,000 files")
        distances = meta.distances()
        channels = np.arange(n_channels, dtype=np.int32)
        # Build each table from whole time steps so writes stay bounded in memory.
        steps_per_chunk = max(1, min(options.row_group_size, 262_144) // n_channels)

        files: list[StoredFile] = []
        for index, start in enumerate(range(0, meta.n_samples, per_partition)):
            stop = min(start + per_partition, meta.n_samples)
            name = f"partition-{index:05d}.parquet"
            path = staging / name
            buffer: list[pa.Table] = []
            buffered = 0
            with pq.ParquetWriter(
                path,
                SCHEMA,
                compression=options.compression,
                use_dictionary=["channel", "distance"],
            ) as writer:
                for chunk_start in range(start, stop, steps_per_chunk):
                    chunk_stop = min(chunk_start + steps_per_chunk, stop)
                    block = np.asarray(raw.measurements[chunk_start:chunk_stop])
                    if not np.isfinite(block).all():
                        raise RawFormatError(f"Non-finite values near sample {chunk_start}")
                    count = chunk_stop - chunk_start
                    table = pa.Table.from_arrays(
                        [
                            pa.array(np.repeat(axis.timestamps_us(chunk_start, chunk_stop), n_channels),
                                     type=SCHEMA.field("timestamp").type),
                            pa.array(np.tile(channels, count)),
                            pa.array(np.tile(distances, count)),
                            pa.array(np.ascontiguousarray(block).reshape(-1)),
                        ],
                        schema=SCHEMA,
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

            metadata = pq.read_metadata(path)
            expected = (stop - start) * n_channels
            if metadata.num_rows != expected:
                raise StorageInconsistencyError(f"{name} holds {metadata.num_rows} rows, expected {expected}")
            files.append(
                StoredFile(
                    partition_index=index,
                    path=f"{dataset_id}/{name}",
                    start_us=axis.timestamp_us(start),
                    end_us=axis.timestamp_us(stop - 1),
                    min_channel=0,
                    max_channel=n_channels - 1,
                    row_count=expected,
                    file_size=path.stat().st_size,
                    compression=options.compression,
                )
            )
        return files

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
            path = self.resolve(stored.path)
            if not path.is_file():
                raise StorageInconsistencyError(f"Registered Parquet file is missing: {stored.path}")
            try:
                parquet = pq.ParquetFile(path)
            except (pa.ArrowException, OSError) as exc:
                raise StorageInconsistencyError(f"Cannot open Parquet file {stored.path}: {exc}") from exc
            footer = parquet.metadata
            if footer.num_rows != stored.row_count or path.stat().st_size != stored.file_size:
                raise StorageInconsistencyError(f"Parquet file {stored.path} does not match its catalog entry")
            stats.files_read += 1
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
            parquet.close()

    def remove(self, dataset_id: str) -> None:
        shutil.rmtree(self.resolve(dataset_id), ignore_errors=True)


def _overlaps(group: pq.RowGroupMetaData, column: int, low: int, high: int) -> bool:
    chunk = group.column(column)
    if not chunk.is_stats_set or not chunk.statistics.has_min_max:
        return True
    stats = chunk.statistics
    return stats.min_raw <= high and stats.max_raw >= low
