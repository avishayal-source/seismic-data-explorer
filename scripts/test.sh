#!/usr/bin/env bash
# Run the backend unit and integration tests, frontend unit tests and the browser test.
set -euo pipefail
cd "$(dirname "$0")/.."

export SDE_TEST_DATABASE_URL="${SDE_TEST_DATABASE_URL:-postgresql:///seismic_test}"
(cd backend && ../.venv/bin/python -m pytest -q)
(cd frontend && npm test && npm run test:e2e)
