"""PostgreSQL metadata catalog. Measurement values are never stored here."""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from datetime import datetime, timezone
from typing import Any
from uuid import UUID, uuid4

import psycopg
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb

from .errors import CatalogUnavailableError, ConflictError, NotFoundError
from .storage import StoredFile
from .timeaxis import from_us, to_us

SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS sources (
    id          UUID PRIMARY KEY,
    name        TEXT NOT NULL,
    kind        TEXT NOT NULL,
    raw_path    TEXT NOT NULL UNIQUE,
    checksum    TEXT NOT NULL,
    metadata    JSONB NOT NULL,
    created_at  TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE TABLE IF NOT EXISTS datasets (
    id                     UUID PRIMARY KEY,
    name                   TEXT NOT NULL,
    source_id              UUID NOT NULL UNIQUE REFERENCES sources(id),
    start_time             TIMESTAMPTZ NOT NULL,
    end_time               TIMESTAMPTZ NOT NULL,
    sampling_frequency_hz  DOUBLE PRECISION NOT NULL CHECK (sampling_frequency_hz > 0),
    n_samples              INTEGER NOT NULL CHECK (n_samples > 0),
    n_channels             INTEGER NOT NULL CHECK (n_channels > 0),
    channel_spacing_m      DOUBLE PRECISION NOT NULL,
    distance_origin_m      DOUBLE PRECISION NOT NULL,
    units                  TEXT NOT NULL,
    data_type              TEXT NOT NULL,
    schema_version         INTEGER NOT NULL,
    storage_layout         TEXT NOT NULL,
    partition_duration_s   DOUBLE PRECISION NOT NULL,
    row_group_size         INTEGER NOT NULL,
    compression            TEXT NOT NULL,
    processing_history     JSONB NOT NULL DEFAULT '[]',
    created_at             TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE TABLE IF NOT EXISTS parquet_files (
    id               BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    dataset_id       UUID NOT NULL REFERENCES datasets(id) ON DELETE CASCADE,
    partition_index  INTEGER NOT NULL,
    path             TEXT NOT NULL UNIQUE,
    start_time       TIMESTAMPTZ NOT NULL,
    end_time         TIMESTAMPTZ NOT NULL,
    min_channel      INTEGER NOT NULL,
    max_channel      INTEGER NOT NULL,
    row_count        BIGINT NOT NULL,
    file_size        BIGINT NOT NULL,
    compression      TEXT NOT NULL,
    UNIQUE (dataset_id, partition_index),
    CHECK (end_time >= start_time),
    CHECK (max_channel >= min_channel)
);

CREATE TABLE IF NOT EXISTS ingestion_records (
    id             UUID PRIMARY KEY,
    source_id      UUID REFERENCES sources(id),
    dataset_id     UUID REFERENCES datasets(id) ON DELETE SET NULL,
    input_path     TEXT NOT NULL,
    status         TEXT NOT NULL CHECK (status IN ('succeeded', 'failed')),
    options        JSONB NOT NULL,
    files_written  INTEGER NOT NULL DEFAULT 0,
    rows_written   BIGINT NOT NULL DEFAULT 0,
    error          TEXT,
    started_at     TIMESTAMPTZ NOT NULL,
    finished_at    TIMESTAMPTZ NOT NULL
);

CREATE UNIQUE INDEX IF NOT EXISTS sources_checksum_idx ON sources (checksum);
CREATE INDEX IF NOT EXISTS datasets_created_idx ON datasets (created_at DESC);
CREATE INDEX IF NOT EXISTS datasets_time_idx ON datasets (start_time, end_time);
CREATE INDEX IF NOT EXISTS parquet_files_time_idx ON parquet_files (dataset_id, start_time, end_time);
CREATE INDEX IF NOT EXISTS parquet_files_channel_idx ON parquet_files (dataset_id, min_channel, max_channel);
CREATE INDEX IF NOT EXISTS ingestion_records_time_idx ON ingestion_records (started_at DESC);
"""

_DATASET_SUMMARY = """
SELECT d.*, s.kind AS source_kind,
       COALESCE(f.file_count, 0) AS file_count,
       COALESCE(f.row_count, 0)::BIGINT AS row_count,
       COALESCE(f.storage_bytes, 0)::BIGINT AS storage_bytes
FROM datasets d
JOIN sources s ON s.id = d.source_id
LEFT JOIN LATERAL (
    SELECT count(*) AS file_count, sum(row_count) AS row_count, sum(file_size) AS storage_bytes
    FROM parquet_files p WHERE p.dataset_id = d.id
) f ON TRUE
"""


class Catalog:
    def __init__(self, database_url: str) -> None:
        self.database_url = database_url

    @contextmanager
    def connect(self) -> Iterator[psycopg.Connection]:
        try:
            conn = psycopg.connect(self.database_url, row_factory=dict_row, connect_timeout=5)
        except psycopg.OperationalError as exc:
            raise CatalogUnavailableError(f"Cannot connect to PostgreSQL: {str(exc).strip()}") from exc
        with conn:
            yield conn

    def initialize(self) -> None:
        with self.connect() as conn:
            conn.execute(SCHEMA_SQL)

    def ping(self) -> None:
        with self.connect() as conn:
            try:
                conn.execute("SELECT 1 FROM ingestion_records LIMIT 1")
            except psycopg.errors.UndefinedTable as exc:
                raise CatalogUnavailableError(
                    "Catalog schema is missing. Run `seismic-explorer init-db`."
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
    def source_lock(self, source_id: UUID) -> Iterator[None]:
        """Serialize ingestion of one source across processes."""
        key = source_id.int & 0x7FFF_FFFF_FFFF_FFFF
        try:
            conn = psycopg.connect(self.database_url, autocommit=True, connect_timeout=5)
        except psycopg.OperationalError as exc:
            raise CatalogUnavailableError(f"Cannot connect to PostgreSQL: {str(exc).strip()}") from exc
        try:
            if not conn.execute("SELECT pg_try_advisory_lock(%s)", (key,)).fetchone()[0]:
                raise ConflictError("This source is already being imported")
            yield
        finally:
            conn.close()

    # Datasets and files
    def register_dataset(self, dataset: dict[str, Any], files: list[StoredFile],
                         record: dict[str, Any]) -> None:
        columns = list(dataset)
        values = [Jsonb(v) if isinstance(v, (dict, list)) else v for v in dataset.values()]
        try:
            with self.connect() as conn:
                conn.execute(
                    f"INSERT INTO datasets ({', '.join(columns)}) VALUES ({', '.join(['%s'] * len(columns))})",
                    values,
                )
                with conn.cursor() as cur:
                    cur.executemany(
                        """INSERT INTO parquet_files (dataset_id, partition_index, path, start_time, end_time,
                               min_channel, max_channel, row_count, file_size, compression)
                           VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s)""",
                        [(dataset["id"], f.partition_index, f.path, from_us(f.start_us), from_us(f.end_us),
                          f.min_channel, f.max_channel, f.row_count, f.file_size, f.compression) for f in files],
                    )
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

    def list_files(self, dataset_id: UUID) -> list[StoredFile]:
        with self.connect() as conn:
            rows = conn.execute(
                "SELECT * FROM parquet_files WHERE dataset_id = %s ORDER BY partition_index", (dataset_id,)
            ).fetchall()
        return [_stored_file(r) for r in rows]

    def find_files(self, dataset_id: UUID, start_us: int, end_us: int,
                   min_channel: int, max_channel: int) -> list[StoredFile]:
        with self.connect() as conn:
            rows = conn.execute(
                """SELECT * FROM parquet_files
                   WHERE dataset_id = %s AND start_time <= %s AND end_time >= %s
                     AND min_channel <= %s AND max_channel >= %s
                   ORDER BY partition_index""",
                (dataset_id, from_us(end_us), from_us(start_us), max_channel, min_channel),
            ).fetchall()
        return [_stored_file(r) for r in rows]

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
