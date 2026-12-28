# Seismic Data Explorer

A standalone application for generating synthetic seismic data, storing it in time-partitioned Parquet files, cataloging it in PostgreSQL, and exploring it in a browser.

## Features

- A deterministic synthetic generator with background noise, a sinusoid, and propagating or localized events.
- Validated ingestion of the NumPy-based `seismic-raw` format into Parquet, with configurable partition length, row-group size and compression.
- A PostgreSQL catalog of sources, datasets, Parquet files and ingestion records.
- Selective queries by time and channel range, with a sample limit and execution statistics.
- A React and Plotly explorer with dataset management, a heatmap and channel waveforms.

See [docs/architecture.md](docs/architecture.md) for the design and data formats.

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

For frontend development, keep `scripts/start.sh` running and start `npm run dev` in `frontend`.

## Command line

```bash
.venv/bin/seismic-explorer generate /tmp/survey --duration-s 5 --sampling-frequency-hz 200 --n-channels 32 --seed 9
.venv/bin/seismic-explorer --config config/config.toml ingest /tmp/survey --partition-duration-s 1 --compression snappy
.venv/bin/seismic-explorer generate --help
```

`generate` needs no database.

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
- Generation and ingestion run inside the request, so very large datasets block that request.
- Large datasets must be viewed in windows that fit `max_query_samples`. There is no downsampling.
- Sources and datasets cannot be deleted from the UI or API.
- The catalog records absolute raw-source paths, so moving `data/` leaves unimported sources unresolved.
- The application has no authentication and is intended for local use.
- Signal processing, event detection, benchmarking and alternative storage layouts are not part of this release.
