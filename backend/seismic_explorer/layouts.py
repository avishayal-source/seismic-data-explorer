"""Creation and removal of physical storage layouts."""

from __future__ import annotations

import tempfile
import time
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from uuid import UUID, uuid4

import numpy as np

from .catalog import Catalog
from .errors import ConflictError, ExplorerError, NotFoundError, StorageInconsistencyError
from .raw import RawDataset, RawMetadata, load_raw, source_checksum
from .storage import ParquetStore, ReadStats, StorageOptions, partition_blocks

STRATEGY_LABELS = {"time": "Time", "spatial": "Spatial", "time_spatial": "Time + spatial"}


def compression_ratio(raw_bytes: int, stored_bytes: int) -> float:
    """Raw measurement payload bytes divided by stored Parquet bytes. Higher is smaller storage."""
    return round(raw_bytes / stored_bytes, 4) if stored_bytes else 0.0


def write_layout(store: ParquetStore, raw: RawDataset, options: StorageOptions, dataset_id: UUID,
                 layout_id: UUID, name: str | None = None) -> tuple[dict[str, Any], list]:
    began = time.perf_counter()
    files = store.write(str(layout_id), raw, options)
    elapsed = (time.perf_counter() - began) * 1000
    codec = options.compression + (f" {options.compression_level}" if options.compression_level else "")
    layout = {
        "id": layout_id,
        "dataset_id": dataset_id,
        "name": name or f"{STRATEGY_LABELS[options.strategy]} · {codec}",
        "strategy": options.strategy,
        "partition_duration_s": None if options.strategy == "spatial" else options.partition_duration_s,
        "channels_per_partition": None if options.strategy == "time" else options.channels_per_partition,
        "row_group_size": options.row_group_size,
        "compression": options.compression,
        "compression_level": options.compression_level,
        "location": str(layout_id),
        "ingestion_ms": round(elapsed, 3),
        "created_at": datetime.now(timezone.utc),
    }
    return layout, files


class LayoutService:
    def __init__(self, catalog: Catalog, store: ParquetStore) -> None:
        self.catalog = catalog
        self.store = store

    def _lock(self, dataset_id: UUID):
        return self.catalog.source_lock(dataset_id, "Another layout change for this dataset is in progress")

    def create(self, dataset_id: UUID, options: StorageOptions, name: str | None = None) -> dict[str, Any]:
        dataset = self.catalog.get_dataset(dataset_id)
        partition_blocks(dataset["n_samples"], dataset["n_channels"], dataset["sampling_frequency_hz"], options)
        name = name.strip() if name else None
        layout_id = uuid4()
        with self._lock(dataset_id):
            with self.materialize(dataset) as raw:
                layout, files = write_layout(self.store, raw, options, dataset_id, layout_id, name)
                try:
                    self.catalog.add_layout(layout, files)
                except BaseException:
                    self.store.remove(str(layout_id))
                    raise
        return self.catalog.get_layout(layout_id)

    def delete(self, layout_id: UUID) -> None:
        layout = self.catalog.get_layout(layout_id)
        with self._lock(layout["dataset_id"]):
            layouts = self.catalog.list_layouts(layout["dataset_id"])
            if not any(l["id"] == layout_id for l in layouts):
                raise NotFoundError(f"Storage layout {layout_id} not found")
            if len(layouts) == 1:
                raise ConflictError("Cannot delete the only storage layout of a dataset")
            self.catalog.delete_layout(layout_id)
            self.store.remove(layout["location"])

    def source_data(self, dataset: dict[str, Any]) -> RawDataset | None:
        """The registered raw input when it is still present and unchanged."""
        source = self.catalog.get_source(dataset["source_id"])
        try:
            raw = load_raw(source["raw_path"])
        except ExplorerError:
            return None
        return raw if source_checksum(raw.metadata) == source["checksum"] else None

    @contextmanager
    def materialize(self, dataset: dict[str, Any]) -> Iterator[RawDataset]:
        """Provide the dataset grid, from the raw input or rebuilt from an existing layout on disk."""
        raw = self.source_data(dataset)
        if raw is not None:
            yield raw
            return
        source = self.catalog.get_source(dataset["source_id"])
        meta = RawMetadata.model_validate(source["metadata"])
        files = self.catalog.list_files(dataset["layout_id"])
        self.store.root.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(prefix=".rebuild-", dir=self.store.root) as tmp:
            path = Path(tmp) / "measurements.npy"
            grid = np.lib.format.open_memmap(path, mode="w+", dtype=np.float32,
                                             shape=(meta.n_samples, meta.n_channels))
            axis = meta.axis
            freq = meta.sampling_frequency_hz
            written = 0
            for chunk in self.store.read(files, axis.start_us, axis.end_us, 0, meta.n_channels - 1, ReadStats()):
                offsets = chunk.timestamps_us - axis.start_us
                index = np.rint(offsets * freq / 1_000_000).astype(np.int64)
                expected = axis.start_us + np.rint(index.astype(np.float64) * 1_000_000 / freq).astype(np.int64)
                if np.any(expected != chunk.timestamps_us):
                    raise StorageInconsistencyError("Stored timestamps do not match the dataset sampling grid")
                grid[index, chunk.channels] = chunk.values
                written += len(index)
            if written != grid.size:
                raise StorageInconsistencyError(f"Existing layout holds {written:,} of {grid.size:,} measurements")
            grid.flush()
            yield RawDataset(Path(tmp), meta, grid)
            del grid
