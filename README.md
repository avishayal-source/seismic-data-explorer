# Seismic Data Explorer

A standalone application for generating synthetic seismic data, storing it in partitioned Parquet layouts, cataloging it in PostgreSQL, exploring it in a browser, and comparing how layouts perform.

## Features

- A deterministic synthetic generator with background noise, a sinusoid, and propagating or localized events.
- Validated ingestion of the NumPy-based `seismic-raw` format into Parquet.
- Time, spatial and combined time-spatial partitioning, with configurable row-group size, compression and compression level.
- Several physical storage layouts per dataset, managed and inspected in the Storage Manager.
- The Performance Lab, which benchmarks layouts on repeatable query patterns and checks that results match.
- A PostgreSQL catalog of sources, datasets, layouts, Parquet files, ingestion records and benchmarks.
- Selective queries by time and channel range, with a sample limit and execution statistics.
- A React and Plotly explorer with dataset management, a heatmap and channel waveforms.

## Architecture

The React frontend talks to a FastAPI backend, and the command line uses the same backend services. Measurements live in Parquet files on disk, while PostgreSQL keeps the catalog of datasets, layouts, files and benchmark results.

```mermaid
flowchart TB
  UI["Browser app: React + Plotly.js<br/>Explorer, Storage Manager, Performance Lab"]
  API["FastAPI REST API"]
  CLI["Command line"]

  subgraph SVC["Backend services: Python"]
    GEN["Synthetic data generator"]
    ING["Ingestion service"]
    LAY["Layout service"]
    BEN["Benchmark runner"]
    QRY["Query engine"]
  end

  STO["Parquet store"]
  CAT["Catalog client"]

  RAW[("Raw datasets<br/>metadata.json + measurements.npy")]
  PQ[("Parquet layouts<br/>time, spatial and time-spatial")]
  PG[("PostgreSQL catalog<br/>datasets, layouts, files, benchmarks")]

  UI --> API
  API --> SVC
  CLI --> SVC
  ING --> GEN
  BEN --> QRY
  BEN -. reference data .-> LAY
  GEN --> RAW
  ING --> RAW
  LAY --> RAW
  ING --> STO
  LAY --> STO
  QRY --> STO
  SVC --> CAT
  API --> CAT
  STO --> PQ
  CAT --> PG
```

- **Generation and ingestion:** the generator writes a raw dataset, and the ingestion service validates it and stores a first Parquet layout.
- **Layouts:** the layout service adds or removes further physical layouts of the same dataset, each in its own directory.
- **Queries:** the query engine uses the catalog to find the Parquet files of one layout that overlap the requested time and channel range, and reads only the matching row groups.
- **Benchmarks:** the benchmark runner sends the same queries to several layouts, checks the results, and saves the measurements to PostgreSQL.

[docs/architecture.md](docs/architecture.md) covers the modules, data formats, API and migration in detail.

## Requirements

Linux, Python 3.12, PostgreSQL (13 or later recommended), and Node.js 22 with npm. Network access is needed only during setup.

## Setup

1. Create the databases and allow your OS user to use them over the local socket. Skip `createuser` if a role for your user already exists:

   ```bash
   sudo -u postgres createuser "$USER"
   sudo -u postgres createdb -O "$USER" seismic
   sudo -u postgres createdb -O "$USER" seismic_test   # for integration tests
   ```

2. Install dependencies and build the frontend:

   ```bash
   scripts/setup.sh
   ```

3. Adjust `config/config.toml` if needed. It contains no credentials. Any key can be overridden as `SDE_<KEY>`, such as `SDE_DATABASE_URL`.

## Run

```bash
scripts/generate-demo.sh   # optional: create the demo dataset
scripts/start.sh
```

Open http://127.0.0.1:8000. `scripts/start.sh` creates the catalog schema when it is missing. You can also do this directly with `.venv/bin/seismic-explorer --config config/config.toml init-db`.

Data is written to `data/` by default.

### Upgrading from the initial release

Back up the database (`pg_dump seismic > seismic.sql`) and `data/`, pull the new code, rerun `scripts/setup.sh`, and then run `scripts/start.sh`. The catalog is migrated automatically. Existing Parquet files stay where they are and become each dataset's "Original" layout. See [docs/architecture.md](docs/architecture.md#migration).

For frontend development, keep `scripts/start.sh` running and start `npm run dev` in `frontend`.

## Command line

```bash
.venv/bin/seismic-explorer generate /tmp/survey --duration-s 5 --sampling-frequency-hz 200 --n-channels 32 --seed 9
.venv/bin/seismic-explorer --config config/config.toml ingest /tmp/survey --partition-duration-s 1 --compression snappy
.venv/bin/seismic-explorer generate --help
```

```bash
.venv/bin/seismic-explorer --config config/config.toml add-layout <dataset-id> --strategy spatial --channels-per-partition 8 --compression snappy
.venv/bin/seismic-explorer --config config/config.toml add-layout <dataset-id> --strategy time_spatial --partition-duration-s 2 --channels-per-partition 16 --compression zstd --compression-level 3
.venv/bin/seismic-explorer --config config/config.toml benchmark <dataset-id> --repetitions 10 --seed 7 --pattern small_region --pattern full
```

`generate` needs no database.

## Comparing layouts

1. Import a dataset in the Explorer.
2. In **Storage Manager**, add layouts with the strategies you want to compare and inspect their partition maps and files.
3. In **Performance Lab**, choose the layouts and query patterns, set repetitions, and run the benchmark.

You can also query a specific layout over the API:

```bash
curl "http://127.0.0.1:8000/api/datasets/<dataset-id>/measurements?layout_id=<layout-id>&min_channel=0&max_channel=7"
```

Compression ratio is the raw float32 payload size divided by the layout's total Parquet size. Higher is better.

## Tests

```bash
scripts/test.sh                       # everything; needs seismic_test and a Playwright browser

cd backend
../.venv/bin/python -m pytest tests/unit          # no database
../.venv/bin/python -m pytest -m integration      # PostgreSQL

cd ../frontend
npm test                                          # frontend unit tests
npx playwright install chromium                   # once
npm run test:e2e                                  # browser workflow against a real backend
```

Integration and browser tests use `SDE_TEST_DATABASE_URL` (default `postgresql:///seismic_test`) and isolate themselves in temporary schemas. Without that variable, integration tests are skipped when the default database is unreachable.

## Known limitations

- Datasets must be a complete, uniformly sampled grid. Missing or invalid samples are rejected.
- Generation, ingestion, layout creation and benchmarks run inside the request, so large jobs block that request.
- Large datasets must be viewed in windows that fit `max_query_samples`. There is no downsampling.
- All strategies use the same time-ordered long row format. Only the partitioning and Parquet options differ.
- Benchmarks do not clear the operating system cache, and the first repetition can be slower than the rest. Each query also pays a fixed catalog lookup cost.
- Additional layouts each store a full copy of the dataset. The last layout of a dataset cannot be deleted.
- Layouts can be deleted, but whole datasets and sources cannot.
- Compression level is recorded in the catalog. Parquet footers store only the codec.
- The catalog records absolute raw-source paths, so moving `data/` leaves unimported sources unresolved.
- The application has no authentication and is intended for local use.
- Signal processing, event detection, background jobs and automatic layout selection are not part of this release.
