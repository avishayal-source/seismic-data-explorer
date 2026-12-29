# Architecture

## Components

The backend is one Python package, `backend/seismic_explorer`. Each module has one job:

| Module | Responsibility |
| --- | --- |
| `config.py` | TOML configuration and `SDE_*` environment overrides |
| `timeaxis.py` | Maps sample indices to UTC microsecond timestamps |
| `raw.py` | Reads and validates the `seismic-raw` input format |
| `generator.py` | Deterministic synthetic data generation |
| `storage.py` | Partitioned Parquet writing, selective reading and footer inspection |
| `layouts.py` | Creating and deleting physical storage layouts |
| `benchmark.py` | Repeatable layout comparisons |
| `catalog.py` | PostgreSQL metadata catalog |
| `migrations.py` | Ordered catalog schema migrations |
| `ingestion.py` | Source registration and ingestion workflow |
| `query.py` | Query validation, planning and result assembly |
| `api.py`, `api_models.py` | FastAPI routes and typed models |
| `app.py` | Assembles the components |
| `cli.py` | Command-line interface |

The React frontend lives in `frontend/src`. `App.tsx` holds the dataset list, `CreatePanel.tsx` generation and import, `Explorer.tsx` the metadata, range selection and charts, `StorageManager.tsx` layout management, and `PerformanceLab.tsx` benchmarking. Plotly.js is bundled into the built assets.

## Raw input format (`seismic-raw` v1)

A raw dataset is a directory with two files.

- `measurements.npy`: a little-endian `float32` NumPy array with shape `(n_samples, n_channels)`. Row `i` is time sample `i`, column `c` is channel `c`.
- `metadata.json`: the description of that array.

| Field | Meaning |
| --- | --- |
| `format`, `format_version` | `"seismic-raw"`, `1` |
| `name`, `created_at` | Label and creation time |
| `start_time` | UTC time of sample 0 |
| `sampling_frequency_hz` | 0.1 to 10,000 Hz |
| `n_samples`, `n_channels` | Array shape |
| `channel_spacing_m`, `distance_origin_m` | Distance of channel `c` is `distance_origin_m + c * channel_spacing_m` |
| `units` | Measurement unit |
| `dtype`, `axes`, `measurements_file` | `"float32"`, `["time", "channel"]`, `"measurements.npy"` |
| `measurements_sha256` | SHA-256 of `measurements.npy` |
| `generator`, `ground_truth` | Generator parameters and the known noise, sinusoid and events |

Sample `i` lies at `start_time + round(i * 1,000,000 / sampling_frequency_hz)` microseconds. Ingestion checks the metadata, shape, dtype, checksum and that every value is finite.

## Storage layouts

A logical dataset can have several physical storage layouts. All layouts store the same long-format rows:

| Column | Type |
| --- | --- |
| `timestamp` | `timestamp[us, UTC]` |
| `channel` | `int32` |
| `distance` | `float64` (meters) |
| `value` | `float32` |

`StorageOptions` selects one of three strategies:

- `time`: consecutive time windows of `partition_duration_s`, each holding every channel.
- `spatial`: blocks of `channels_per_partition` channels, each covering the whole duration.
- `time_spatial`: a grid of both.

Each layout also sets `row_group_size`, `compression` (`none` or `uncompressed`, `snappy`, `zstd`, `gzip`, `lz4`, when PyArrow provides them) and `compression_level` for codecs that support one. Inside a file, rows are ordered by time and then channel. Writes are streamed so only about one row group is held in memory. A layout may contain at most 5,000 files.

Each layout lives in `<data_dir>/store/<layout_id>/partition-NNNNN.parquet`. The first layout reuses the dataset identifier, which keeps files from the initial release in place. A new layout is written from the raw input, or from a copy rebuilt on disk out of the primary layout if the raw input is gone. The primary layout is the oldest one. Any layout can be deleted except the last.

`ingestion_ms` measures the time taken to write the layout's Parquet files. Migrated layouts use the duration of their original ingestion record.

Compression ratio is the raw measurement payload in bytes (`n_samples × n_channels × 4` for float32) divided by the total Parquet file size of the layout. A ratio of 2 means storage takes half the payload's size, and a ratio below 1 means storage is larger than the payload.

Generated raw datasets are kept in `<data_dir>/raw/<source_id>/`. The API only imports sources it knows about. Arbitrary local paths are imported with the CLI.

## Catalog

| Table | Contents |
| --- | --- |
| `sources` | Registered raw inputs, their location, identity checksum and metadata |
| `datasets` | Logical dataset coverage, sampling and original import options |
| `storage_layouts` | One physical layout: configuration, location, file and record counts, size, ingestion duration |
| `parquet_files` | Path (relative to `<data_dir>/store`), layout, time and channel bounds, rows, size, compression |
| `ingestion_records` | Outcome of each ingestion attempt |
| `benchmark_runs`, `benchmark_results` | Benchmark configuration, a snapshot of each layout, and metrics per layout and pattern |
| `schema_migrations` | Applied schema versions |

Indexes cover dataset creation time and coverage, layouts per dataset, and file discovery by `(layout_id, start_time, end_time)` and `(layout_id, min_channel, max_channel)`.

### Migration

Run `seismic-explorer init-db` (or `scripts/start.sh`) after upgrading. It records applied versions in `schema_migrations` and runs every pending migration in one transaction. An initial-release catalog is upgraded in place: each dataset gets one time-partitioned layout that takes over its existing Parquet files, and no data files move. Until then `/api/health` reports that the schema is out of date. Downgrading is not supported, so back up the database and `data/` first.

## Ingestion

Ingestion runs synchronously. A PostgreSQL advisory lock prevents two imports of one source. Files are written to a staging directory and renamed into place, then the dataset, its files and the ingestion record are committed in one transaction. On failure the written files are removed and a failed record is stored. Raw data with the same values and coordinates as an existing source is rejected as a duplicate.

## Query

`GET /api/datasets/{id}/measurements?start=&end=&min_channel=&max_channel=&layout_id=` uses inclusive bounds. Omitted bounds default to the dataset extent and an omitted `layout_id` to the primary layout. The engine clips the request to the sampling grid and rejects requests over `max_query_samples`. It asks PostgreSQL for files matching the primary partition axis (space for spatial layouts, time otherwise), keeps those that overlap both ranges, and reads only row groups whose Parquet statistics overlap the request. Only the `timestamp`, `channel` and `value` columns are read. Ranges with no overlap return an empty result.

Execution statistics:

| Field | Meaning |
| --- | --- |
| `elapsed_ms` | Whole query |
| `metadata_lookup_ms` | Catalog lookups |
| `parquet_retrieval_ms` | Opening, decoding and filtering Parquet data |
| `files_candidates` | Files matching along the primary partition axis |
| `files_read` | Files opened |
| `accessed_file_bytes` | Total on-disk size of the opened files |
| `bytes_read` | Compressed size of the decoded column chunks, taken from Parquet metadata |
| `rows_returned` | Measurements returned |

Neither byte figure measures physical disk reads, which also depend on the operating system's page cache.

Missing files, files that disagree with their catalog entry, and unexpected sample counts are reported as `storage_inconsistency`.

## Benchmarking

`BenchmarkRunner` builds a workload from five patterns: a narrow time range across all channels (5% of time), the full duration across a narrow spatial region (5% of channels), a small region (10% × 10%), a large region (60% × 60%) and the full dataset. Window positions come from the seed, so the same dataset, patterns and seed always produce the same queries. A pattern larger than `max_samples` (at most `max_benchmark_samples`) is reduced to fit and marked `limited`.

Every layout runs each pattern for the configured number of repetitions, with the layout order rotated each round. Latency is the query engine's `elapsed_ms`. Each result is compared exactly with the raw input, or with the first layout when the raw input is missing. Results and a snapshot of each layout are stored, so history survives deleting a layout.

## API

| Endpoint | Purpose |
| --- | --- |
| `GET /api/health` | Catalog health |
| `GET /api/config` | Limits and defaults used by the UI |
| `GET /api/sources` | Registered raw sources |
| `POST /api/sources/generate` | Generate a raw source |
| `POST /api/datasets/import` | Import a source into Parquet |
| `GET /api/datasets` | List datasets |
| `GET /api/datasets/{id}` | Dataset metadata and ground truth |
| `GET /api/datasets/{id}/files` | Parquet files of a layout (default: primary) |
| `GET /api/datasets/{id}/measurements` | Query a measurement range |
| `GET`, `POST /api/datasets/{id}/layouts` | List or create storage layouts |
| `GET`, `DELETE /api/layouts/{id}` | Read or delete a storage layout |
| `GET /api/layouts/{id}/files` | Parquet files of a layout |
| `GET /api/layouts/{id}/files/{index}` | Parquet footer details of one file |
| `GET`, `POST /api/benchmarks` | List or run benchmarks |
| `GET /api/benchmarks/{id}` | One benchmark with its results |
| `GET /api/ingestion-records` | Recent ingestion attempts |

Errors return `{"error": {"code": ..., "message": ..., "details": ...}}`.

## Extending

Background execution can reuse `IngestionService.ingest_source` from a worker. Filtering and spectral analysis can operate on `QueryResult`. Other physical formats can implement `MeasurementStore`. Event detection would add its own catalog table beside `datasets`.
