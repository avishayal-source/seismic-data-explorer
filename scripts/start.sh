#!/usr/bin/env bash
# Initialize the catalog and serve the API and web UI.
set -euo pipefail
cd "$(dirname "$0")/.."

CLI=.venv/bin/seismic-explorer
if [ ! -x "$CLI" ]; then
  echo "Run scripts/setup.sh first." >&2
  exit 1
fi
if [ -z "${SDE_CONFIG:-}" ]; then
  SDE_CONFIG=config/config.toml
  [ -f "$SDE_CONFIG" ] || SDE_CONFIG=config/config.example.toml
fi
export SDE_CONFIG

if [ ! -f frontend/dist/index.html ]; then
  (cd frontend && npm run build)
fi

"$CLI" init-db
exec "$CLI" serve
