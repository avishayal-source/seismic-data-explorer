"""Run the explorer against a throwaway PostgreSQL schema and data directory."""

import os
import signal
import sys
import tempfile
import uuid
from pathlib import Path

import psycopg
import uvicorn
from psycopg.conninfo import make_conninfo

from seismic_explorer.api import create_app
from seismic_explorer.config import Settings

root = Path(__file__).resolve().parent.parent
url = os.environ.get("SDE_TEST_DATABASE_URL", "postgresql:///seismic_test")
port = int(sys.argv[1]) if len(sys.argv) > 1 else 8765
schema = f"e2e_{uuid.uuid4().hex}"
# Uvicorn restores this handler and re-raises SIGTERM, which lets cleanup run.
signal.signal(signal.SIGTERM, lambda *_: sys.exit(0))

with psycopg.connect(url, autocommit=True) as admin, tempfile.TemporaryDirectory(prefix="sde-e2e-") as tmp:
    admin.execute(f'CREATE SCHEMA "{schema}"')
    try:
        settings = Settings(
            database_url=make_conninfo(url, options=f"-c search_path={schema}"),
            data_dir=Path(tmp),
            max_query_samples=60_000,
            frontend_dir=root / "frontend" / "dist",
        )
        app = create_app(settings)
        app.state.explorer.catalog.initialize()
        uvicorn.run(app, host="127.0.0.1", port=port, log_level="warning")
    finally:
        admin.execute(f'DROP SCHEMA "{schema}" CASCADE')
