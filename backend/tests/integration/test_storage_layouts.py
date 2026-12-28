import shutil
from datetime import timedelta
from pathlib import Path
from uuid import uuid4

import numpy as np
import psycopg
import pytest
from fastapi.testclient import TestClient

from seismic_explorer.api import create_app
from seismic_explorer.app import Explorer
from seismic_explorer.benchmark import PATTERNS, BenchmarkRequest
from seismic_explorer.errors import ConflictError, NotFoundError, StorageInconsistencyError
from seismic_explorer.generator import GeneratorParams, generate_raw
from seismic_explorer.ingestion import source_checksum
from seismic_explorer.raw import load_raw
from seismic_explorer.storage import ParquetStore
from seismic_explorer.timeaxis import DEFAULT_START, from_us

PARAMS = GeneratorParams(name="layouts", duration_s=4.0, sampling_frequency_hz=20.0, n_channels=12, seed=21)


def at(s):
    return DEFAULT_START + timedelta(seconds=s)


@pytest.fixture
def multi(explorer):
    source = explorer.ingestion.generate(PARAMS)
    dataset = explorer.ingestion.ingest_source(source["id"], explorer.storage_options())
    base = {"partition_duration_s": 1.0, "channels_per_partition": 5, "row_group_size": 64}
    spatial = explorer.layouts.create(dataset["id"], explorer.storage_options(
        **base, strategy="spatial", compression="snappy"))
    combined = explorer.layouts.create(dataset["id"], explorer.storage_options(
        **base, strategy="time_spatial", compression="zstd", compression_level=3), "Grid")
    original = np.array(load_raw(source["raw_path"]).measurements)
    layouts = explorer.catalog.list_layouts(dataset["id"])
    assert [l["id"] for l in layouts] == [dataset["id"], spatial["id"], combined["id"]]
    return dataset, layouts, original


def test_layout_metadata_matches_files(explorer, multi):
    dataset, layouts, _ = multi
    assert [l["file_count"] for l in layouts] == [4, 3, 12]
    assert layouts[1]["partition_duration_s"] is None and layouts[1]["channels_per_partition"] == 5
    assert layouts[2]["name"] == "Grid" and layouts[2]["compression_level"] == 3
    for layout in layouts:
        files = explorer.catalog.list_files(layout["id"])
        assert len(files) == layout["file_count"]
        assert sum(f.row_count for f in files) == layout["row_count"] == 80 * 12
        assert sum(f.file_size for f in files) == layout["storage_bytes"]
        assert layout["ingestion_ms"] >= 0 and layout["created_at"]
        location = explorer.store.resolve(layout["location"])
        assert location.is_dir()
        for f in files:
            path = explorer.store.resolve(f.path)
            assert path.parent == location and path.stat().st_size == f.file_size
            assert f.compression == layout["compression"]
    summary = explorer.catalog.get_dataset(dataset["id"])
    assert summary["layout_count"] == 3 and summary["row_count"] == 960
    assert summary["total_storage_bytes"] == sum(l["storage_bytes"] for l in layouts)


@pytest.mark.parametrize("window", [
    (0.0, 3.95, 0, 11),
    (0.5, 1.5, 3, 7),     # crosses time and channel boundaries
    (0.95, 1.0, 4, 5),    # the two samples on either side of a boundary
    (2.0, 2.0, 11, 11),
])
def test_queries_agree_across_layouts(explorer, multi, window):
    dataset, layouts, original = multi
    s, e, c0, c1 = window
    expected = original[round(s * 20):round(e * 20) + 1, c0:c1 + 1]
    for layout in layouts:
        result = explorer.query.query(dataset["id"], at(s), at(e), c0, c1, layout["id"])
        assert result.layout_id == layout["id"]
        np.testing.assert_array_equal(result.values, expected)
        stats = result.stats
        assert 0 <= stats["metadata_lookup_ms"] <= stats["elapsed_ms"]
        assert 0 <= stats["parquet_retrieval_ms"] <= stats["elapsed_ms"]
        assert 0 < stats["files_read"] <= stats["files_candidates"] <= stats["files_total"]
        assert 0 < stats["bytes_read"] <= stats["accessed_file_bytes"] <= layout["storage_bytes"]
        assert stats["rows_returned"] == expected.size


def test_spatial_layout_prunes_files(explorer, multi):
    dataset, layouts, _ = multi
    spatial = explorer.query.query(dataset["id"], None, None, 6, 7, layouts[1]["id"])
    assert spatial.stats["files_read"] == 1
    grid = explorer.query.query(dataset["id"], at(0), at(0.5), 0, 2, layouts[2]["id"])
    assert grid.stats["files_candidates"] == 3 and grid.stats["files_read"] == 1


def test_delete_layout_is_isolated(explorer, multi):
    dataset, layouts, original = multi
    first, spatial, combined = layouts
    explorer.layouts.delete(spatial["id"])
    assert not explorer.store.resolve(spatial["location"]).exists()
    assert explorer.catalog.list_files(spatial["id"]) == []
    explorer.layouts.delete(first["id"])
    np.testing.assert_array_equal(explorer.query.query(dataset["id"]).values, original)
    summary = explorer.catalog.get_dataset(dataset["id"])
    assert summary["layout_id"] == combined["id"] and summary["partition_strategy"] == "time_spatial"
    with pytest.raises(ConflictError):
        explorer.layouts.delete(combined["id"])
    source = explorer.catalog.get_source(dataset["source_id"])
    assert Path(source["raw_path"]).is_dir()


def test_layout_can_be_built_without_raw_source(explorer, multi):
    dataset, layouts, original = multi
    shutil.rmtree(explorer.catalog.get_source(dataset["source_id"])["raw_path"])
    created = explorer.layouts.create(dataset["id"], explorer.storage_options(strategy="time_spatial",
                                                                                channels_per_partition=7))
    np.testing.assert_array_equal(explorer.query.query(dataset["id"], layout_id=created["id"]).values, original)
    assert not [p for p in explorer.store.root.iterdir() if p.name.startswith(".")]
    run = explorer.benchmarks.run(BenchmarkRequest(dataset_id=dataset["id"], repetitions=2,
                                                   layout_ids=[created["id"], layouts[0]["id"]]))
    assert run["correct"] and run["config"]["reference"] == "first_layout"


def test_benchmark_execution_and_history(explorer, multi):
    dataset, layouts, _ = multi
    ids = [l["id"] for l in layouts]
    request = BenchmarkRequest(dataset_id=dataset["id"], layout_ids=ids, repetitions=3, seed=2)
    run = explorer.benchmarks.run(request)
    assert run["correct"]
    assert len(run["results"]) == len(PATTERNS) * 3
    assert {l["key"] for l in run["layouts"]} == {str(i) for i in ids}
    for layout in run["layouts"]:
        assert layout["compression_ratio"] == pytest.approx(960 * 4 / layout["storage_bytes"], abs=1e-3)
    for r in run["results"]:
        assert r["runs"] == 3 and len(r["latencies_ms"]) == 3
        assert r["min_ms"] <= r["median_ms"] <= r["max_ms"]
        assert r["min_ms"] <= r["mean_ms"] <= r["max_ms"]
        assert r["files_read"] >= 1 and r["correct"]
    again = explorer.benchmarks.run(request)
    assert again["config"]["workload"] == run["config"]["workload"]

    explorer.layouts.delete(ids[1])
    stored = explorer.catalog.get_benchmark(run["id"])
    deleted = [r for r in stored["results"] if r["layout_key"] == str(ids[1])]
    assert len(deleted) == len(PATTERNS) and not any(r["layout_exists"] for r in deleted)
    assert len(explorer.catalog.list_benchmarks(dataset["id"])) == 2


def test_benchmark_reports_broken_layout(explorer, multi):
    dataset, layouts, _ = multi
    broken = explorer.catalog.list_files(layouts[1]["id"])[0]
    explorer.store.resolve(broken.path).unlink()
    run = explorer.benchmarks.run(BenchmarkRequest(dataset_id=dataset["id"], repetitions=1, patterns=["full"],
                                                   layout_ids=[l["id"] for l in layouts]))
    assert not run["correct"]
    results = {r["layout_key"]: r for r in run["results"]}
    assert "missing" in results[str(layouts[1]["id"])]["error"]
    assert results[str(layouts[2]["id"])]["correct"]
    with pytest.raises(StorageInconsistencyError):
        explorer.query.query(dataset["id"], layout_id=layouts[1]["id"])


def test_benchmark_detects_changed_values(explorer, multi, monkeypatch):
    dataset, layouts, _ = multi
    real = explorer.store.read

    def tamper(files, *args):
        for chunk in real(files, *args):
            if files[0].path.startswith(str(layouts[2]["id"])):
                chunk.values[:] = 0
            yield chunk

    monkeypatch.setattr(explorer.benchmarks.query.store, "read", tamper)
    run = explorer.benchmarks.run(BenchmarkRequest(dataset_id=dataset["id"], repetitions=1, patterns=["full"],
                                                   layout_ids=[layouts[0]["id"], layouts[2]["id"]]))
    assert [r["correct"] for r in run["results"]] == [True, False]


def test_layout_endpoints(explorer, multi):
    dataset, layouts, _ = multi
    client = TestClient(create_app(explorer.settings))
    base = f"/api/datasets/{dataset['id']}"
    config = client.get("/api/config").json()
    assert "zstd" in config["compression_levels"] and "snappy" not in config["compression_levels"]
    assert set(config["benchmark_patterns"]) == set(PATTERNS)

    created = client.post(base + "/layouts", json={"name": "Raw", "strategy": "spatial",
                                                   "channels_per_partition": 6, "compression": "uncompressed"})
    assert created.status_code == 201
    layout = created.json()
    assert layout["file_count"] == 2 and layout["compression"] == "none" and not layout["primary"]
    assert len(client.get(base + "/layouts").json()) == 4
    assert client.get(f"/api/layouts/{layout['id']}").json()["name"] == "Raw"

    files = client.get(f"/api/layouts/{layout['id']}/files").json()
    assert [(f["min_channel"], f["max_channel"]) for f in files] == [(0, 5), (6, 11)]
    detail = client.get(f"/api/layouts/{layout['id']}/files/1").json()
    assert detail["num_rows"] == 480 and detail["num_row_groups"] >= 1 and len(detail["columns"]) == 4
    assert client.get(f"/api/layouts/{layout['id']}/files/9").status_code == 404

    params = {"start": "2026-01-01T00:00:00.5Z", "end": "2026-01-01T00:00:02Z", "min_channel": 2, "max_channel": 8}
    default = client.get(base + "/measurements", params=params).json()
    chosen = client.get(base + "/measurements", params={**params, "layout_id": layout["id"]}).json()
    assert default["layout_id"] == str(dataset["id"]) and chosen["layout_id"] == layout["id"]
    assert chosen["values"] == default["values"]
    assert client.get(base + "/measurements", params={"layout_id": str(uuid4())}).status_code == 404

    assert client.post(base + "/layouts", json={"compression": "snappy", "compression_level": 2}).status_code == 422
    assert client.post(base + "/layouts", json={"strategy": "nope"}).status_code == 422
    assert client.post(f"/api/datasets/{uuid4()}/layouts", json={}).status_code == 404

    body = {"dataset_id": str(dataset["id"]), "layout_ids": [str(dataset["id"]), layout["id"]],
            "patterns": ["small_region", "full"], "repetitions": 2}
    run = client.post("/api/benchmarks", json=body)
    assert run.status_code == 201 and len(run.json()["results"]) == 4
    run_id = run.json()["id"]
    assert client.get(f"/api/benchmarks/{run_id}").json() == run.json()
    assert [b["id"] for b in client.get("/api/benchmarks", params={"dataset_id": body["dataset_id"]}).json()] == [run_id]
    assert client.post("/api/benchmarks", json={**body, "repetitions": 0}).status_code == 422
    assert client.post("/api/benchmarks", json={**body, "layout_ids": []}).status_code == 422
    assert client.post("/api/benchmarks", json={**body, "max_samples": 10**9}).status_code == 422
    assert client.get(f"/api/benchmarks/{uuid4()}").status_code == 404

    assert client.delete(f"/api/layouts/{layout['id']}").status_code == 204
    assert client.get(f"/api/layouts/{layout['id']}").status_code == 404
    for l in layouts[:2]:
        client.delete(f"/api/layouts/{l['id']}")
    assert client.delete(f"/api/layouts/{layouts[2]['id']}").status_code == 409


def test_layout_from_another_dataset_is_rejected(explorer, multi):
    dataset, _, _ = multi
    source = explorer.ingestion.generate(PARAMS.model_copy(update={"seed": 99}))
    other = explorer.ingestion.ingest_source(source["id"], explorer.storage_options())
    with pytest.raises(NotFoundError):
        explorer.query.query(dataset["id"], layout_id=other["layout_id"])


def test_migration_from_initial_release(settings):
    raw_dir = settings.raw_dir / "legacy"
    meta = generate_raw(PARAMS, raw_dir)
    explorer = Explorer.create(settings)
    dataset_id, source_id = uuid4(), uuid4()
    store = ParquetStore(settings.store_dir)
    files = store.write(str(dataset_id), load_raw(raw_dir), explorer.storage_options())
    schema = (Path(__file__).parent.parent / "fixtures" / "catalog_v1.sql").read_text()
    with psycopg.connect(settings.database_url) as conn:
        conn.execute(schema)
        conn.execute("INSERT INTO sources (id, name, kind, raw_path, checksum, metadata) VALUES (%s,%s,%s,%s,%s,%s)",
                     (source_id, meta.name, "synthetic", str(raw_dir.resolve()), source_checksum(meta),
                      meta.model_dump_json()))
        conn.execute(
            """INSERT INTO datasets VALUES (%s,%s,%s,%s,%s,20,80,12,10,0,'a.u.','float32',1,
                 'time_partitioned_v1',1.0,128,'zstd','[]',now())""",
            (dataset_id, meta.name, source_id, from_us(meta.axis.start_us), from_us(meta.axis.end_us)))
        for f in files:
            conn.execute(
                """INSERT INTO parquet_files (dataset_id, partition_index, path, start_time, end_time, min_channel,
                     max_channel, row_count, file_size, compression) VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)""",
                (dataset_id, f.partition_index, f.path, from_us(f.start_us), from_us(f.end_us), f.min_channel,
                 f.max_channel, f.row_count, f.file_size, f.compression))
        conn.execute(
            """INSERT INTO ingestion_records VALUES (%s,%s,%s,%s,'succeeded','{}',4,960,NULL,
                 now() - interval '250 milliseconds', now())""", (uuid4(), source_id, dataset_id, str(raw_dir)))

    client = TestClient(create_app(settings))
    assert client.get("/api/health").status_code == 503
    explorer.catalog.initialize()
    explorer.catalog.initialize()
    explorer.catalog.ping()

    (layout,) = explorer.catalog.list_layouts(dataset_id)
    assert layout["id"] == dataset_id and layout["strategy"] == "time"
    assert layout["file_count"] == 4 and layout["row_count"] == 960
    assert layout["storage_bytes"] == sum(f.file_size for f in files)
    assert layout["ingestion_ms"] == pytest.approx(250)
    assert explorer.catalog.list_files(dataset_id) == files
    np.testing.assert_array_equal(explorer.query.query(dataset_id).values, load_raw(raw_dir).measurements)
    explorer.layouts.create(dataset_id, explorer.storage_options(strategy="spatial"))
