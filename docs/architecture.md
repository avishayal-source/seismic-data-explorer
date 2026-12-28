# Architecture

## Components

The backend is one Python package, `backend/seismic_explorer`. Each module has one job:

| Module | Responsibility |
| --- | --- |
| `config.py` | TOML configuration and `SDE_*` environment overrides |
| `timeaxis.py` | Maps sample indices to UTC microsecond timestamps |
| `raw.py` | Reads and validates the `seismic-raw` input format |
| `generator.py` | Deterministic synthetic data generation |
| `storage.py` | Time-partitioned Parquet writing and selective reading |
| `catalog.py` | PostgreSQL metadata catalog |
| `ingestion.py` | Source registration and ingestion workflow |
| `query.py` | Query validation, planning and result assembly |
| `api.py`, `api_models.py` | FastAPI routes and typed models |
| `app.py` | Assembles the components |
| `cli.py` | Command-line interface |

The React frontend lives in `frontend/src`. `App.tsx` holds the dataset list, `CreatePanel.tsx` generation and import, and `Explorer.tsx` the metadata, range selection and charts. Plotly.js is bundled into the built assets.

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

## Storage layout

Measurements are stored in long format with one row per value:

| Column | Type |
| --- | --- |
| `timestamp` | `timestamp[us, UTC]` |
| `channel` | `int32` |
| `distance` | `float64` (meters) |
| `value` | `float32` |

`<data_dir>/store/<dataset_id>/partition-NNNNN.parquet` each holds a fixed time window for all channels, ordered by time and then channel. Partition length, row-group size and compression (`zstd`, `snappy`, `gzip`, `lz4`, `none`) are configurable. Writes are streamed so only about one row group is held in memory. Ingestion and query use the `MeasurementStore` interface, which is where another layout would plug in later.

Generated raw datasets are kept in `<data_dir>/raw/<source_id>/`. The API only imports sources it knows about. Arbitrary local paths are imported with the CLI.

## Catalog

| Table | Contents |
| --- | --- |
| `sources` | Registered raw inputs, their location, identity checksum and metadata |
| `datasets` | Coverage, sampling, layout and storage options; one per source |
| `parquet_files` | Path (relative to `<data_dir>/store`), time and channel bounds, rows, size, compression |
| `ingestion_records` | Outcome of each ingestion attempt |

Indexes cover dataset creation time and coverage, and file discovery by `(dataset_id, start_time, end_time)` and `(dataset_id, min_channel, max_channel)`.

## Ingestion

Ingestion runs synchronously. A PostgreSQL advisory lock prevents two imports of one source. Files are written to a staging directory and renamed into place, then the dataset, its files and the ingestion record are committed in one transaction. On failure the written files are removed and a failed record is stored. Raw data with the same values and coordinates as an existing source is rejected as a duplicate.

## Query

`GET /api/datasets/{id}/measurements?start=&end=&min_channel=&max_channel=` uses inclusive bounds. Omitted bounds default to the dataset extent. The engine clips the request to the sampling grid, rejects requests over `max_query_samples`, asks PostgreSQL for overlapping files, and reads only row groups whose Parquet statistics overlap the request. Only the `timestamp`, `channel` and `value` columns are read. Ranges with no overlap return an empty result. The response is a `times × channels` matrix with execution statistics.

Missing files, files that disagree with their catalog entry, and unexpected sample counts are reported as `storage_inconsistency`.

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
| `GET /api/datasets/{id}/files` | Registered Parquet files |
| `GET /api/datasets/{id}/measurements` | Query a measurement range |
| `GET /api/ingestion-records` | Recent ingestion attempts |

Errors return `{"error": {"code": ..., "message": ..., "details": ...}}`.

## Extending

Background execution can reuse `IngestionService.ingest_source` from a worker. Filtering and spectral analysis can operate on `QueryResult`. New layouts implement `MeasurementStore`. Event detection would add its own catalog table beside `datasets`.
