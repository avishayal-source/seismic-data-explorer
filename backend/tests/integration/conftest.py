"""Fixtures for tests that need PostgreSQL. Each test runs in its own throwaway schema."""

import os
from dataclasses import replace
from uuid import uuid4

import psycopg
import pytest
from psycopg.conninfo import make_conninfo

from seismic_explorer.app import Explorer
from seismic_explorer.config import Settings


def pytest_collection_modifyitems(items):
    for item in items:
        if "integration" in item.path.parts:
            item.add_marker(pytest.mark.integration)


@pytest.fixture(scope="session")
def database_url():
    configured = os.environ.get("SDE_TEST_DATABASE_URL")
    url = configured or "postgresql:///seismic_test"
    try:
        psycopg.connect(url, connect_timeout=3).close()
    except psycopg.OperationalError as exc:
        message = f"PostgreSQL test database unavailable ({url}): {str(exc).strip()}"
        if configured:
            pytest.fail(message)
        pytest.skip(message + ". Set SDE_TEST_DATABASE_URL to run integration tests.")
    return url


@pytest.fixture
def settings(database_url, tmp_path):
    schema = f"test_{uuid4().hex}"
    with psycopg.connect(database_url, autocommit=True) as conn:
        conn.execute(f'CREATE SCHEMA "{schema}"')
    scoped = make_conninfo(database_url, options=f"-c search_path={schema}")
    yield replace(Settings(), database_url=scoped, data_dir=tmp_path / "data",
                  partition_duration_s=1.0, row_group_size=128, max_query_samples=2000)
    with psycopg.connect(database_url, autocommit=True) as conn:
        conn.execute(f'DROP SCHEMA "{schema}" CASCADE')


@pytest.fixture
def explorer(settings):
    explorer = Explorer.create(settings)
    explorer.catalog.initialize()
    return explorer
