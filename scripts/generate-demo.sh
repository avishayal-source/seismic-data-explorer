#!/usr/bin/env bash
# Generate and import the reproducible demonstration dataset (safe to rerun).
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

exec "$CLI" demo
