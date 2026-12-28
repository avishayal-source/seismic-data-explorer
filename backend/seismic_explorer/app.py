"""Wires the backend components together."""

from __future__ import annotations

from dataclasses import dataclass

from .benchmark import BenchmarkRunner
from .catalog import Catalog
from .config import Settings
from .ingestion import IngestionService
from .layouts import LayoutService
from .query import QueryEngine
from .storage import ParquetStore, StorageOptions


@dataclass(frozen=True)
class Explorer:
    settings: Settings
    catalog: Catalog
    store: ParquetStore
    ingestion: IngestionService
    query: QueryEngine
    layouts: LayoutService
    benchmarks: BenchmarkRunner

    @classmethod
    def create(cls, settings: Settings) -> "Explorer":
        catalog = Catalog(settings.database_url)
        store = ParquetStore(settings.store_dir)
        query = QueryEngine(catalog, store, settings.max_query_samples)
        layouts = LayoutService(catalog, store)
        return cls(
            settings, catalog, store,
            IngestionService(settings, catalog, store),
            query,
            layouts,
            BenchmarkRunner(catalog, query, layouts, settings.max_benchmark_samples),
        )

    def storage_options(self, **overrides: object) -> StorageOptions:
        return StorageOptions.resolve(self.settings, **overrides)
