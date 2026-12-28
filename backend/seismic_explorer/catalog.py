"""PostgreSQL metadata catalog. Measurement values are never stored here."""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from datetime import datetime, timezone
from typing import Any
from uuid import UUID, uuid4

import psycopg
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb

from .errors import CatalogUnavailableError, ConflictError, NotFoundError
from .migrations import CURRENT_VERSION, migrate
from .storage import StoredFile
from .timeaxis import from_us, to_us

# Logical datasets report the totals of their primary (oldest) layout.
_DATASET_SUMMARY = """
SELECT d.*, l.id AS layout_id, l.layout_count, l.strategy AS partition_strategy,
       l.compression AS compression, l.row_group_size AS row_group_size,
       COALESCE(l.partition_duration_s, d.partition_duration_s) AS partition_duration_s,
       l.strategy || '_partitioned_v1' AS storage_layout,
       l.file_count, l.row_count, l.storage_bytes, s.kind AS source_kind,
       (SELECT COALESCE(sum(x.storage_bytes), 0)::BIGINT FROM storage_layouts x WHERE x.dataset_id = d.id)
         AS total_storage_bytes
FROM datasets d
JOIN sources s ON s.id = d.source_id
JOIN LATERAL (
    SELECT sl.*, count(*) OVER () AS layout_count FROM storage_layouts sl
    WHERE sl.dataset_id = d.id ORDER BY sl.created_at, sl.id LIMIT 1
) l ON TRUE
"""


class Catalog:
    def __init__(self, database_url: str) -> None:
        self.database_url = database_url
        self._shared: ContextVar[psycopg.Connection | None] = ContextVar("catalog_connection", default=None)

    @contextmanager
    def connect(self) -> Iterator[psycopg.Connection]:
        shared = self._shared.get()
        if shared is not None:
            yield shared
            return
        try:
            conn = psycopg.connect(self.database_url, row_factory=dict_row, connect_timeout=5)
        except psycopg.OperationalError as exc:
            raise CatalogUnavailableError(f"Cannot connect to PostgreSQL: {str(exc).strip()}") from exc
        with conn:
            yield conn

    @contextmanager
    def session(self) -> Iterator[None]:
        """Reuse one connection for the catalog calls made inside this block."""
        if self._shared.get() is not None:
            yield
            return
        with self.connect() as conn:
            token = self._shared.set(conn)
            try:
                yield
            finally:
                self._shared.reset(token)

    def initialize(self) -> None:
        with self.connect() as conn:
            migrate(conn)

    def ping(self) -> None:
        with self.connect() as conn:
            try:
                row = conn.execute("SELECT max(version) AS v FROM schema_migrations").fetchone()
                if row["v"] != CURRENT_VERSION:
                    raise CatalogUnavailableError("Catalog schema is out of date. Run `seismic-explorer init-db`.")
            except psycopg.errors.UndefinedTable as exc:
                raise CatalogUnavailableError(
                    "Catalog schema is missing or out of date. Run `seismic-explorer init-db`."
                ) from exc

    # Sources
    def add_source(self, *, source_id: UUID | None = None, name: str, kind: str, raw_path: str,
                   checksum: str, metadata: dict[str, Any]) -> dict[str, Any]:
        with self.connect() as conn:
            try:
                return conn.execute(
                    """INSERT INTO sources (id, name, kind, raw_path, checksum, metadata)
                       VALUES (%s, %s, %s, %s, %s, %s) RETURNING *""",
                    (source_id or uuid4(), name, kind, raw_path, checksum, Jsonb(metadata)),
                ).fetchone()
            except psycopg.errors.UniqueViolation as exc:
                raise ConflictError("A source with the same path or measurement content is already registered") from exc

    def find_source(self, *, raw_path: str | None = None, checksum: str | None = None) -> dict[str, Any] | None:
        with self.connect() as conn:
            return conn.execute(
                "SELECT * FROM sources WHERE raw_path = %s OR checksum = %s LIMIT 1", (raw_path, checksum)
            ).fetchone()

    def get_source(self, source_id: UUID) -> dict[str, Any]:
        with self.connect() as conn:
            row = conn.execute(_SOURCES + " WHERE s.id = %s", (source_id,)).fetchone()
        if row is None:
            raise NotFoundError(f"Source {source_id} not found")
        return row

    def list_sources(self) -> list[dict[str, Any]]:
        with self.connect() as conn:
            return conn.execute(_SOURCES + " ORDER BY s.created_at DESC").fetchall()

    @contextmanager
    def source_lock(self, source_id: UUID, message: str = "This source is already being imported") -> Iterator[None]:
        """Serialize changes to one source or dataset across processes."""
        key = source_id.int & 0x7FFF_FFFF_FFFF_FFFF
        try:
            conn = psycopg.connect(self.database_url, autocommit=True, connect_timeout=5)
        except psycopg.OperationalError as exc:
            raise CatalogUnavailableError(f"Cannot connect to PostgreSQL: {str(exc).strip()}") from exc
        try:
            if not conn.execute("SELECT pg_try_advisory_lock(%s)", (key,)).fetchone()[0]:
                raise ConflictError(message)
            yield
        finally:
            conn.close()

    # Datasets and files
    def register_dataset(self, dataset: dict[str, Any], layout: dict[str, Any], files: list[StoredFile],
                         record: dict[str, Any]) -> None:
        try:
            with self.connect() as conn:
                _insert(conn, "datasets", dataset)
                self._insert_layout(conn, layout, files)
                self._insert_record(conn, record)
        except psycopg.errors.UniqueViolation as exc:
            raise ConflictError("This source has already been imported") from exc

    def list_datasets(self) -> list[dict[str, Any]]:
        with self.connect() as conn:
            return conn.execute(_DATASET_SUMMARY + " ORDER BY d.created_at DESC").fetchall()

    def get_dataset(self, dataset_id: UUID) -> dict[str, Any]:
        with self.connect() as conn:
            row = conn.execute(_DATASET_SUMMARY + " WHERE d.id = %s", (dataset_id,)).fetchone()
        if row is None:
            raise NotFoundError(f"Dataset {dataset_id} not found")
        return row

    # Storage layouts and files
    def add_layout(self, layout: dict[str, Any], files: list[StoredFile]) -> None:
        with self.connect() as conn:
            self._insert_layout(conn, layout, files)

    @staticmethod
    def _insert_layout(conn: psycopg.Connection, layout: dict[str, Any], files: list[StoredFile]) -> None:
        _insert(conn, "storage_layouts", {
            **layout,
            "file_count": len(files),
            "row_count": sum(f.row_count for f in files),
            "storage_bytes": sum(f.file_size for f in files),
        })
        with conn.cursor() as cur:
            cur.executemany(
                """INSERT INTO parquet_files (dataset_id, layout_id, partition_index, path, start_time, end_time,
                       min_channel, max_channel, row_count, file_size, compression)
                   VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)""",
                [(layout["dataset_id"], layout["id"], f.partition_index, f.path, from_us(f.start_us),
                  from_us(f.end_us), f.min_channel, f.max_channel, f.row_count, f.file_size, f.compression)
                 for f in files],
            )

    def list_layouts(self, dataset_id: UUID) -> list[dict[str, Any]]:
        with self.connect() as conn:
            return conn.execute(
                "SELECT * FROM storage_layouts WHERE dataset_id = %s ORDER BY created_at, id", (dataset_id,)
            ).fetchall()

    def get_layout(self, layout_id: UUID, dataset_id: UUID | None = None) -> dict[str, Any]:
        with self.connect() as conn:
            row = conn.execute("SELECT * FROM storage_layouts WHERE id = %s", (layout_id,)).fetchone()
        if row is None or (dataset_id is not None and row["dataset_id"] != dataset_id):
            raise NotFoundError(f"Storage layout {layout_id} not found")
        return row

    def delete_layout(self, layout_id: UUID) -> None:
        with self.connect() as conn:
            conn.execute("DELETE FROM storage_layouts WHERE id = %s", (layout_id,))

    def list_files(self, layout_id: UUID) -> list[StoredFile]:
        with self.connect() as conn:
            rows = conn.execute(
                "SELECT * FROM parquet_files WHERE layout_id = %s ORDER BY partition_index", (layout_id,)
            ).fetchall()
        return [_stored_file(r) for r in rows]

    def find_files(self, layout: dict[str, Any], start_us: int, end_us: int,
                   min_channel: int, max_channel: int) -> tuple[int, list[StoredFile]]:
        """Return the candidate count and the files overlapping both ranges.

        Candidates are the files matching along the layout's primary partition axis
        (space for spatial layouts, time otherwise).
        """
        time_clause = "start_time <= %s AND end_time >= %s"
        space_clause = "min_channel <= %s AND max_channel >= %s"
        params = (layout["id"], max_channel, min_channel) if layout["strategy"] == "spatial" \
            else (layout["id"], from_us(end_us), from_us(start_us))
        clause = space_clause if layout["strategy"] == "spatial" else time_clause
        with self.connect() as conn:
            rows = conn.execute(
                f"SELECT * FROM parquet_files WHERE layout_id = %s AND {clause} ORDER BY partition_index", params
            ).fetchall()
        candidates = [_stored_file(r) for r in rows]
        return len(candidates), [
            f for f in candidates
            if f.start_us <= end_us and f.end_us >= start_us and f.min_channel <= max_channel and f.max_channel >= min_channel
        ]

    # Benchmarks
    def add_benchmark(self, run: dict[str, Any], results: list[dict[str, Any]]) -> None:
        with self.connect() as conn:
            _insert(conn, "benchmark_runs", run)
            for result in results:
                _insert(conn, "benchmark_results", {"run_id": run["id"], **result})

    def list_benchmarks(self, dataset_id: UUID | None = None, limit: int = 50) -> list[dict[str, Any]]:
        with self.connect() as conn:
            return conn.execute(
                """SELECT b.*, d.name AS dataset_name FROM benchmark_runs b JOIN datasets d ON d.id = b.dataset_id
                   WHERE %(d)s::uuid IS NULL OR b.dataset_id = %(d)s ORDER BY b.created_at DESC LIMIT %(n)s""",
                {"d": dataset_id, "n": limit},
            ).fetchall()

    def get_benchmark(self, run_id: UUID) -> dict[str, Any]:
        with self.connect() as conn:
            run = conn.execute(
                "SELECT b.*, d.name AS dataset_name FROM benchmark_runs b JOIN datasets d ON d.id = b.dataset_id "
                "WHERE b.id = %s", (run_id,)).fetchone()
            if run is None:
                raise NotFoundError(f"Benchmark {run_id} not found")
            rows = conn.execute(
                "SELECT * FROM benchmark_results WHERE run_id = %s ORDER BY id", (run_id,)).fetchall()
        run["results"] = [{"layout_key": r["layout_key"], "layout_exists": r["layout_id"] is not None,
                           "pattern": r["pattern"], **r["metrics"]} for r in rows]
        return run

    # Ingestion records
    def add_record(self, record: dict[str, Any]) -> None:
        with self.connect() as conn:
            self._insert_record(conn, record)

    def list_records(self, limit: int = 20) -> list[dict[str, Any]]:
        with self.connect() as conn:
            return conn.execute(
                "SELECT * FROM ingestion_records ORDER BY started_at DESC LIMIT %s", (limit,)
            ).fetchall()

    @staticmethod
    def _insert_record(conn: psycopg.Connection, record: dict[str, Any]) -> None:
        conn.execute(
            """INSERT INTO ingestion_records (id, source_id, dataset_id, input_path, status, options,
                   files_written, rows_written, error, started_at, finished_at)
               VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)""",
            (uuid4(), record.get("source_id"), record.get("dataset_id"), record["input_path"],
             record["status"], Jsonb(record["options"]), record.get("files_written", 0),
             record.get("rows_written", 0), record.get("error"), record["started_at"],
             datetime.now(timezone.utc)),
        )


_SOURCES = """
SELECT s.*, d.id AS dataset_id FROM sources s LEFT JOIN datasets d ON d.source_id = s.id
"""


def _insert(conn: psycopg.Connection, table: str, row: dict[str, Any]) -> None:
    columns = list(row)
    values = [Jsonb(v) if isinstance(v, (dict, list)) else v for v in row.values()]
    conn.execute(
        f"INSERT INTO {table} ({', '.join(columns)}) VALUES ({', '.join(['%s'] * len(columns))})", values
    )


def _stored_file(row: dict[str, Any]) -> StoredFile:
    return StoredFile(
        partition_index=row["partition_index"],
        path=row["path"],
        start_us=to_us(row["start_time"]),
        end_us=to_us(row["end_time"]),
        min_channel=row["min_channel"],
        max_channel=row["max_channel"],
        row_count=row["row_count"],
        file_size=row["file_size"],
        compression=row["compression"],
    )
