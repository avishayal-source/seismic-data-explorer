"""Ordered catalog migrations applied by ``seismic-explorer init-db``."""

import psycopg

V1 = """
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

V2 = """
CREATE TABLE storage_layouts (
    id                      UUID PRIMARY KEY,
    dataset_id              UUID NOT NULL REFERENCES datasets(id) ON DELETE CASCADE,
    name                    TEXT NOT NULL,
    strategy                TEXT NOT NULL CHECK (strategy IN ('time', 'spatial', 'time_spatial')),
    partition_duration_s    DOUBLE PRECISION,
    channels_per_partition  INTEGER,
    row_group_size          INTEGER NOT NULL,
    compression             TEXT NOT NULL,
    compression_level       INTEGER,
    location                TEXT NOT NULL UNIQUE,
    file_count              INTEGER NOT NULL,
    row_count               BIGINT NOT NULL,
    storage_bytes           BIGINT NOT NULL,
    ingestion_ms            DOUBLE PRECISION NOT NULL,
    created_at              TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX storage_layouts_dataset_idx ON storage_layouts (dataset_id, created_at);

INSERT INTO storage_layouts (id, dataset_id, name, strategy, partition_duration_s, row_group_size,
    compression, location, file_count, row_count, storage_bytes, ingestion_ms, created_at)
SELECT d.id, d.id, 'Original', 'time', d.partition_duration_s, d.row_group_size, d.compression,
    d.id::text, COALESCE(f.n, 0), COALESCE(f.rows, 0), COALESCE(f.bytes, 0),
    COALESCE((SELECT EXTRACT(EPOCH FROM (r.finished_at - r.started_at)) * 1000
              FROM ingestion_records r WHERE r.dataset_id = d.id AND r.status = 'succeeded' LIMIT 1), 0),
    d.created_at
FROM datasets d
LEFT JOIN LATERAL (
    SELECT count(*) AS n, sum(row_count) AS rows, sum(file_size) AS bytes
    FROM parquet_files p WHERE p.dataset_id = d.id
) f ON TRUE;

ALTER TABLE parquet_files ADD COLUMN layout_id UUID REFERENCES storage_layouts(id) ON DELETE CASCADE;
UPDATE parquet_files SET layout_id = dataset_id;
ALTER TABLE parquet_files ALTER COLUMN layout_id SET NOT NULL;
ALTER TABLE parquet_files DROP CONSTRAINT parquet_files_dataset_id_partition_index_key;
ALTER TABLE parquet_files ADD CONSTRAINT parquet_files_layout_partition_key UNIQUE (layout_id, partition_index);
CREATE INDEX parquet_files_layout_time_idx ON parquet_files (layout_id, start_time, end_time);
CREATE INDEX parquet_files_layout_channel_idx ON parquet_files (layout_id, min_channel, max_channel);

CREATE TABLE benchmark_runs (
    id           UUID PRIMARY KEY,
    dataset_id   UUID NOT NULL REFERENCES datasets(id) ON DELETE CASCADE,
    name         TEXT NOT NULL,
    config       JSONB NOT NULL,
    layouts      JSONB NOT NULL,
    correct      BOOLEAN NOT NULL,
    duration_ms  DOUBLE PRECISION NOT NULL,
    created_at   TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX benchmark_runs_dataset_idx ON benchmark_runs (dataset_id, created_at DESC);

CREATE TABLE benchmark_results (
    id             BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    run_id         UUID NOT NULL REFERENCES benchmark_runs(id) ON DELETE CASCADE,
    layout_id      UUID REFERENCES storage_layouts(id) ON DELETE SET NULL,
    layout_key     TEXT NOT NULL,
    pattern        TEXT NOT NULL,
    metrics        JSONB NOT NULL,
    UNIQUE (run_id, layout_key, pattern)
);
"""

MIGRATIONS = (V1, V2)
CURRENT_VERSION = len(MIGRATIONS)


def migrate(conn: psycopg.Connection) -> None:
    """Bring the schema in the current search path up to date in one transaction."""
    conn.execute("SELECT pg_advisory_xact_lock(hashtext('seismic_explorer_migrations'))")
    conn.execute("CREATE TABLE IF NOT EXISTS schema_migrations (version INTEGER PRIMARY KEY, "
                 "applied_at TIMESTAMPTZ NOT NULL DEFAULT now())")
    row = conn.execute("SELECT COALESCE(max(version), 0) AS v FROM schema_migrations").fetchone()
    applied = row["v"] if isinstance(row, dict) else row[0]
    for version, sql in enumerate(MIGRATIONS, start=1):
        if version > applied:
            # V1 uses IF NOT EXISTS, so catalogs from the initial release are adopted in place.
            conn.execute(sql)
            conn.execute("INSERT INTO schema_migrations (version) VALUES (%s)", (version,))
