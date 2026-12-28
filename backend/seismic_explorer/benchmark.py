"""Reproducible comparisons of storage layouts."""

from __future__ import annotations

import statistics
import time
from dataclasses import asdict, dataclass
from typing import Any, Literal, get_args
from uuid import UUID, uuid4

import numpy as np
from pydantic import BaseModel, ConfigDict, Field

from .catalog import Catalog
from .errors import InvalidInputError, StorageInconsistencyError
from .layouts import LayoutService, compression_ratio
from .query import QueryEngine, dataset_axis
from .timeaxis import from_us

Pattern = Literal["narrow_time", "long_time_narrow_space", "small_region", "large_region", "full"]
PATTERNS: tuple[str, ...] = get_args(Pattern)

# (time fraction, channel fraction, label)
PATTERN_SHAPES = {
    "narrow_time": (0.05, 1.0, "Narrow time range, all channels"),
    "long_time_narrow_space": (1.0, 0.05, "Full time range, narrow spatial region"),
    "small_region": (0.10, 0.10, "Small time-distance region"),
    "large_region": (0.60, 0.60, "Large time-distance region"),
    "full": (1.0, 1.0, "Full dataset"),
}


@dataclass(frozen=True)
class WorkloadItem:
    pattern: str
    t0: int
    t1: int  # exclusive
    c0: int
    c1: int  # exclusive
    limited: bool

    @property
    def size(self) -> int:
        return (self.t1 - self.t0) * (self.c1 - self.c0)

    def describe(self) -> dict[str, Any]:
        return {**asdict(self), "samples": self.size}


class BenchmarkRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    dataset_id: UUID
    layout_ids: list[UUID] = Field(min_length=1, max_length=8)
    patterns: list[Pattern] = Field(default_factory=lambda: list(PATTERNS), min_length=1, max_length=5)
    repetitions: int = Field(5, ge=1, le=50)
    seed: int = Field(0, ge=0, le=2**32 - 1)
    max_samples: int | None = Field(None, ge=1)
    name: str | None = Field(None, min_length=1, max_length=120)


def build_workload(n_samples: int, n_channels: int, patterns: list[str], seed: int,
                   limit: int) -> list[WorkloadItem]:
    """Choose the same windows for a given dataset, pattern and seed."""
    items = []
    for pattern in dict.fromkeys(patterns):
        t_frac, c_frac, _ = PATTERN_SHAPES[pattern]
        rng = np.random.default_rng([seed, PATTERNS.index(pattern)])
        t_len = min(n_samples, max(1, round(n_samples * t_frac)))
        c_len = min(n_channels, max(1, round(n_channels * c_frac)))
        t0 = int(rng.integers(0, n_samples - t_len + 1))
        c0 = int(rng.integers(0, n_channels - c_len + 1))
        limited = t_len * c_len > limit
        if limited:
            # Shorten the longer side of the region, keeping its intent.
            if c_len > limit:
                c_len, t_len = limit, 1
            elif pattern == "long_time_narrow_space":
                c_len = max(1, limit // t_len)
                t_len = min(t_len, limit // c_len)
            else:
                t_len = max(1, limit // c_len)
        items.append(WorkloadItem(pattern, t0, t0 + t_len, c0, c0 + c_len, limited))
    return items


def layout_snapshot(layout: dict[str, Any], raw_bytes: int) -> dict[str, Any]:
    keys = ("name", "strategy", "partition_duration_s", "channels_per_partition", "row_group_size", "compression",
            "compression_level", "file_count", "row_count", "storage_bytes", "ingestion_ms")
    return {"key": str(layout["id"]), **{k: layout[k] for k in keys},
            "compression_ratio": compression_ratio(raw_bytes, layout["storage_bytes"])}


class BenchmarkRunner:
    def __init__(self, catalog: Catalog, query: QueryEngine, layouts: LayoutService, max_samples: int) -> None:
        self.catalog = catalog
        self.query = query
        self.layouts = layouts
        self.max_samples = max_samples

    def run(self, request: BenchmarkRequest) -> dict[str, Any]:
        limit = request.max_samples or self.max_samples
        if limit > self.max_samples:
            raise InvalidInputError(f"max_samples cannot exceed the configured limit of {self.max_samples:,}")
        dataset = self.catalog.get_dataset(request.dataset_id)
        ids = list(dict.fromkeys(request.layout_ids))
        layouts = [self.catalog.get_layout(i, dataset["id"]) for i in ids]
        workload = build_workload(dataset["n_samples"], dataset["n_channels"], list(request.patterns),
                                  request.seed, limit)
        engine = QueryEngine(self.catalog, self.query.store, limit)
        axis = dataset_axis(dataset)
        source = self.layouts.source_data(dataset)
        reference_kind = "raw_source" if source is not None else "first_layout"

        began = time.perf_counter()
        results: list[dict[str, Any]] = []
        for item in workload:
            start, end = from_us(axis.timestamp_us(item.t0)), from_us(axis.timestamp_us(item.t1 - 1))
            expected_ts = axis.timestamps_us(item.t0, item.t1)
            reference = np.array(source.measurements[item.t0:item.t1, item.c0:item.c1]) if source else None
            samples: dict[UUID, list[dict[str, Any]]] = {i: [] for i in ids}
            errors: dict[UUID, str] = {}
            for rep in range(request.repetitions):
                # Rotate the order so no layout always runs first.
                shift = rep % len(ids)
                for layout_id in ids[shift:] + ids[:shift]:
                    try:
                        result = engine.query(dataset["id"], start, end, item.c0, item.c1 - 1, layout_id)
                    except StorageInconsistencyError as exc:
                        errors[layout_id] = exc.message
                        continue
                    samples[layout_id].append(result.stats)
                    if reference is None and layout_id == ids[0]:
                        reference = result.values
                    elif not np.array_equal(result.timestamps_us, expected_ts):
                        errors[layout_id] = "Timestamps do not match the requested window"
                    elif reference is not None and not np.array_equal(result.values, reference):
                        errors[layout_id] = "Measurements differ from the reference"
                    elif reference is None:
                        errors.setdefault(layout_id, "Reference layout could not be read")
                    del result
            for layout_id in ids:
                results.append({
                    "layout_id": layout_id,
                    "layout_key": str(layout_id),
                    "pattern": item.pattern,
                    "metrics": _metrics(item, samples[layout_id], errors.get(layout_id)),
                })

        raw_bytes = dataset["n_samples"] * dataset["n_channels"] * 4
        run_id = uuid4()
        # A layout deleted during the run keeps its results without a live reference.
        live = {l["id"] for l in self.catalog.list_layouts(dataset["id"])}
        for r in results:
            if r["layout_id"] not in live:
                r["layout_id"] = None
        self.catalog.add_benchmark({
            "id": run_id,
            "dataset_id": dataset["id"],
            "name": request.name or f"{dataset['name']} benchmark",
            "config": {
                "repetitions": request.repetitions,
                "seed": request.seed,
                "max_samples": limit,
                "reference": reference_kind,
                "raw_value_bytes": raw_bytes,
                "workload": [i.describe() for i in workload],
            },
            "layouts": [layout_snapshot(l, raw_bytes) for l in layouts],
            "correct": all(r["metrics"]["correct"] for r in results),
            "duration_ms": round((time.perf_counter() - began) * 1000, 3),
        }, results)
        return self.catalog.get_benchmark(run_id)


def _metrics(item: WorkloadItem, stats: list[dict[str, Any]], error: str | None) -> dict[str, Any]:
    base: dict[str, Any] = {
        "correct": error is None and bool(stats),
        "error": error,
        "samples": item.size,
        "limited": item.limited,
        "runs": len(stats),
    }
    if not stats:
        return {**base, **dict.fromkeys(("min_ms", "median_ms", "max_ms", "mean_ms")), "latencies_ms": [],
                "files_candidates": 0, "files_read": 0, "row_groups_read": 0, "rows_scanned": 0,
                "accessed_file_bytes": 0, "metadata_lookup_ms": None, "parquet_retrieval_ms": None}
    latencies = [s["elapsed_ms"] for s in stats]
    first = stats[0]
    return {
        **base,
        "min_ms": min(latencies),
        "median_ms": round(statistics.median(latencies), 3),
        "max_ms": max(latencies),
        "mean_ms": round(statistics.fmean(latencies), 3),
        "latencies_ms": latencies,
        "metadata_lookup_ms": round(statistics.median(s["metadata_lookup_ms"] for s in stats), 3),
        "parquet_retrieval_ms": round(statistics.median(s["parquet_retrieval_ms"] for s in stats), 3),
        **{k: first[k] for k in ("files_candidates", "files_read", "row_groups_read", "rows_scanned",
                                 "accessed_file_bytes")},
    }
