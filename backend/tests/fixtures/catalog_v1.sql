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
