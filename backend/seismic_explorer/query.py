"""Selective retrieval of measurement ranges."""

from __future__ import annotations

import time
from dataclasses import dataclass
from datetime import datetime
from typing import Any
from uuid import UUID

import numpy as np

from .catalog import Catalog
from .errors import InvalidInputError, QueryLimitError, StorageInconsistencyError
from .storage import MeasurementStore, ReadStats
from .timeaxis import TimeAxis, to_us


@dataclass(frozen=True)
class QueryPlan:
    first: int  # inclusive sample index
    stop: int  # exclusive sample index
    min_channel: int
    max_channel: int  # inclusive

    @property
    def n_times(self) -> int:
        return self.stop - self.first

    @property
    def n_channels(self) -> int:
        return max(0, self.max_channel - self.min_channel + 1)

    @property
    def size(self) -> int:
        return self.n_times * self.n_channels


@dataclass
class QueryResult:
    dataset_id: UUID
    plan: QueryPlan
    timestamps_us: np.ndarray
    values: np.ndarray  # (n_times, n_channels)
    stats: dict[str, Any]
    layout_id: UUID


def dataset_axis(dataset: dict[str, Any]) -> TimeAxis:
    return TimeAxis(to_us(dataset["start_time"]), dataset["sampling_frequency_hz"], dataset["n_samples"])


def plan_query(
    dataset: dict[str, Any],
    start: datetime | None,
    end: datetime | None,
    min_channel: int | None,
    max_channel: int | None,
    limit: int,
) -> QueryPlan:
    """Validate bounds and clip them to the samples the dataset actually holds."""
    axis = dataset_axis(dataset)
    lower = axis.start_us if start is None else to_us(start)
    upper = axis.end_us if end is None else to_us(end)
    c0 = 0 if min_channel is None else min_channel
    c1 = dataset["n_channels"] - 1 if max_channel is None else max_channel

    if start is not None and end is not None and lower > upper:
        raise InvalidInputError("start must be earlier than or equal to end")
    if min_channel is not None and max_channel is not None and c0 > c1:
        raise InvalidInputError("min_channel must be less than or equal to max_channel")
    if c0 < 0 or c1 < 0:
        raise InvalidInputError("channel identifiers must be non-negative")

    first, stop = axis.index_range(lower, upper)
    c1 = min(c1, dataset["n_channels"] - 1)
    if stop == first or c0 > c1:
        return QueryPlan(0, 0, c0, c0 - 1)

    plan = QueryPlan(first, stop, c0, c1)
    if plan.size > limit:
        raise QueryLimitError(
            f"This range contains {plan.size:,} samples, above the limit of {limit:,}. "
            "Narrow the time or channel range.",
            {"requested": plan.size, "limit": limit},
        )
    return plan


class QueryEngine:
    def __init__(self, catalog: Catalog, store: MeasurementStore, max_samples: int) -> None:
        self.catalog = catalog
        self.store = store
        self.max_samples = max_samples

    def query(
        self,
        dataset_id: UUID,
        start: datetime | None = None,
        end: datetime | None = None,
        min_channel: int | None = None,
        max_channel: int | None = None,
        layout_id: UUID | None = None,
    ) -> QueryResult:
        began = time.perf_counter()
        with self.catalog.session():
            return self._query(began, dataset_id, start, end, min_channel, max_channel, layout_id)

    def _query(self, began: float, dataset_id: UUID, start: datetime | None, end: datetime | None,
               min_channel: int | None, max_channel: int | None, layout_id: UUID | None) -> QueryResult:
        dataset = self.catalog.get_dataset(dataset_id)
        plan = plan_query(dataset, start, end, min_channel, max_channel, self.max_samples)
        layout = self.catalog.get_layout(layout_id or dataset["layout_id"], dataset["id"])
        lookup = time.perf_counter() - began
        read = ReadStats()
        retrieval = 0.0
        candidates = 0
        values = np.empty((plan.n_times, plan.n_channels), dtype=np.float32)
        timestamps = np.empty(0, dtype=np.int64)
        matched = 0
        if plan.size:
            axis = dataset_axis(dataset)
            timestamps = axis.timestamps_us(plan.first, plan.stop)
            lo, hi = int(timestamps[0]), int(timestamps[-1])
            mark = time.perf_counter()
            candidates, files = self.catalog.find_files(layout, lo, hi, plan.min_channel, plan.max_channel)
            lookup += time.perf_counter() - mark
            chunks = self.store.read(files, lo, hi, plan.min_channel, plan.max_channel, read)
            while True:
                mark = time.perf_counter()
                chunk = next(chunks, None)
                retrieval += time.perf_counter() - mark
                if chunk is None:
                    break
                rows = np.searchsorted(timestamps, chunk.timestamps_us)
                if rows.max() >= len(timestamps) or not np.array_equal(timestamps[rows], chunk.timestamps_us):
                    raise StorageInconsistencyError("Stored timestamps do not match the dataset sampling grid")
                values[rows, chunk.channels - plan.min_channel] = chunk.values
                matched += len(rows)
            if matched != plan.size:
                raise StorageInconsistencyError(
                    f"Expected {plan.size:,} samples from storage but found {matched:,}"
                )

        stats = {
            "elapsed_ms": round((time.perf_counter() - began) * 1000, 3),
            "metadata_lookup_ms": round(lookup * 1000, 3),
            "parquet_retrieval_ms": round(retrieval * 1000, 3),
            "files_total": layout["file_count"],
            "files_candidates": candidates,
            "files_read": read.files_read,
            "accessed_file_bytes": read.accessed_file_bytes,
            "row_groups_total": read.row_groups_total,
            "row_groups_read": read.row_groups_read,
            "rows_scanned": read.rows_scanned,
            "rows_returned": plan.size,
            "bytes_read": read.bytes_read,
            "sample_limit": self.max_samples,
        }
        return QueryResult(dataset_id, plan, timestamps, values, stats, layout["id"])
