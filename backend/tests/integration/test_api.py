from dataclasses import replace
from uuid import uuid4

import numpy as np
import pytest
from fastapi.testclient import TestClient

from seismic_explorer.api import create_app
from seismic_explorer.raw import load_raw

PARAMS = {"name": "api", "duration_s": 3.0, "sampling_frequency_hz": 50.0, "n_channels": 10, "seed": 5}


@pytest.fixture
def client(explorer):
    return TestClient(create_app(explorer.settings))


@pytest.fixture
def imported(client):
    source = client.post("/api/sources/generate", json=PARAMS)
    assert source.status_code == 201
    source = source.json()
    response = client.post("/api/datasets/import", json={"source_id": source["id"], "compression": "snappy"})
    assert response.status_code == 201
    return source, response.json()


def test_health_and_config(client, settings):
    assert client.get("/api/health").json()["status"] == "ok"
    assert client.get("/api/config").json()["max_query_samples"] == 2000
    broken = TestClient(create_app(replace(settings, database_url="postgresql:///does_not_exist_sde")))
    response = broken.get("/api/health")
    assert response.status_code == 503 and response.json()["catalog"] == "unavailable"
    assert broken.get("/api/datasets").json()["error"]["code"] == "catalog_unavailable"


def test_workflow(client, imported):
    source, dataset = imported
    base = f"/api/datasets/{dataset['id']}"
    assert [d["id"] for d in client.get("/api/datasets").json()] == [dataset["id"]]
    detail = client.get(base).json()
    assert detail["max_distance_m"] == 90.0 and detail["ground_truth"]["events"]
    files = client.get(base + "/files").json()
    assert len(files) == 3 and {f["compression"] for f in files} == {"snappy"}
    assert client.get("/api/sources").json()[0]["dataset_id"] == dataset["id"]
    assert client.get("/api/ingestion-records").json()[0]["status"] == "succeeded"

    response = client.get(base + "/measurements", params={
        "start": "2026-01-01T00:00:00.5Z", "end": "2026-01-01T00:00:01Z", "min_channel": 2, "max_channel": 5})
    body = response.json()
    original = load_raw(source["raw_path"]).measurements
    np.testing.assert_array_equal(np.array(body["values"], dtype=np.float32), original[25:51, 2:6])
    assert body["channels"] == [2, 3, 4, 5] and body["times_s"][0] == 0.5
    assert body["stats"]["rows_returned"] == 26 * 4

    empty = client.get(base + "/measurements", params={"start": "2030-01-01T00:00:00Z"}).json()
    assert empty["values"] == [] and empty["start_time"] is None


def test_validation_errors(client, imported):
    source, dataset = imported
    url = f"/api/datasets/{dataset['id']}/measurements"

    response = client.post("/api/sources/generate", json={**PARAMS, "n_channels": 0})
    assert response.status_code == 422 and response.json()["error"]["code"] == "validation_error"
    assert client.post("/api/sources/generate", json={**PARAMS, "duration_s": 1e5}).status_code == 422
    assert client.post("/api/sources/generate", json={**PARAMS, "duration_s": 20000}).json()["error"]["code"] \
        == "invalid_input"
    assert client.post("/api/datasets/import", json={"source_id": source["id"], "compression": "zip"}).status_code == 422
    assert client.post("/api/datasets/import", json={"source_id": source["id"]}).status_code == 409
    assert client.post("/api/datasets/import", json={"source_id": str(uuid4())}).status_code == 404
    assert client.get("/api/datasets/not-a-uuid").status_code == 422
    assert client.get(f"/api/datasets/{uuid4()}").status_code == 404
    assert client.get(f"/api/datasets/{uuid4()}/files").status_code == 404
    assert client.get(url, params={"min_channel": -1}).status_code == 422
    assert client.get(url, params={"start": "yesterday"}).status_code == 422
    assert client.get(url, params={"min_channel": 5, "max_channel": 2}).status_code == 422
    assert client.get(url, params={"start": "2026-01-02T00:00:00Z", "end": "2026-01-01T00:00:00Z"}).status_code == 422


def test_query_limit(explorer, imported):
    _, dataset = imported
    limited = TestClient(create_app(replace(explorer.settings, max_query_samples=100)))
    response = limited.get(f"/api/datasets/{dataset['id']}/measurements")
    assert response.status_code == 413
    assert response.json()["error"]["details"] == {"requested": 1500, "limit": 100}
