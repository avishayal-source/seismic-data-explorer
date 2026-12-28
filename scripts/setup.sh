#!/usr/bin/env bash
# Install Python and Node.js dependencies and build the frontend. Needs network access.
set -euo pipefail
cd "$(dirname "$0")/.."

python3.12 -m venv .venv
.venv/bin/pip install --upgrade pip
.venv/bin/pip install -e "backend[dev]"

(cd frontend && npm ci && npm run build)

if [ ! -f config/config.toml ]; then
  cp config/config.example.toml config/config.toml
  echo "Created config/config.toml"
fi
echo "Setup complete."
