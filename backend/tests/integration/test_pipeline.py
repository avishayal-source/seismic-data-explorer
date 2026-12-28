from datetime import timedelta

import numpy as np
import pytest

from seismic_explorer.cli import main
from seismic_explorer.errors import ConflictError, RawFormatError, StorageInconsistencyError
from seismic_explorer.generator import GeneratorParams, generate_raw
from seismic_explorer.raw import load_raw
from seismic_explorer.timeaxis import DEFAULT_START, to_us

PARAMS = GeneratorParams(name="pipeline", duration_s=4.0, sampling_frequency_hz=20.0,
                         n_channels=10, channel_spacing_m=4.0, event_frequency_hz=5.0, seed=11)


@pytest.fixture
def dataset(explorer):
    source = explorer.ingestion.generate(PARAMS)
    row = explorer.ingestion.ingest_source(source["id"], explorer.storage_options())
    return row, np.array(load_raw(source["raw_path"]).measurements)


def at(seconds):
    return DEFAULT_START + timedelta(seconds=seconds)


def test_init_is_repeatable(explorer):
    explorer.catalog.initialize()
    explorer.catalog.ping()


def test_end_to_end_generate_ingest_query(explorer, tmp_path):
    generate_raw(PARAMS, tmp_path / "raw")
    row = explorer.ingestion.ingest_path(tmp_path / "raw", explorer.storage_options())
    original = load_raw(tmp_path / "raw").measurements
    result = explorer.query.query(row["id"], at(0.5), at(2.25), 3, 7)
    np.testing.assert_array_equal(result.values, original[10:46, 3:8])
    np.testing.assert_array_equal(result.timestamps_us, to_us(DEFAULT_START) + np.arange(10, 46) * 50_000)


def test_metadata_registration(explorer, dataset):
    row, _ = dataset
    assert row["file_count"] == 4 and row["row_count"] == 800
    assert row["end_time"] == at(3.95)
    files = explorer.catalog.list_files(row["id"])
    assert sum(f.file_size for f in files) == row["storage_bytes"]
    for i, f in enumerate(files):
        path = explorer.store.resolve(f.path)
        assert path.is_file() and path.stat().st_size == f.file_size
        assert (f.start_us, f.end_us) == (to_us(at(i)), to_us(at(i + 0.95)))
        assert (f.min_channel, f.max_channel, f.row_count, f.compression) == (0, 9, 200, "zstd")
    (record,) = explorer.catalog.list_records()
    assert record["status"] == "succeeded" and record["dataset_id"] == row["id"]


def test_time_filter_reads_only_overlapping_files(explorer, dataset):
    row, original = dataset
    result = explorer.query.query(row["id"], at(2.0), at(2.5))
    np.testing.assert_array_equal(result.values, original[40:51])
    assert result.stats["files_read"] == 1
    assert result.stats["row_groups_read"] < result.stats["row_groups_total"]


def test_spatial_filter(explorer, dataset):
    row, original = dataset
    result = explorer.query.query(row["id"], min_channel=4, max_channel=4)
    np.testing.assert_array_equal(result.values, original[:, 4:5])


def test_empty_and_out_of_range(explorer, dataset):
    row, original = dataset
    between_samples = explorer.query.query(row["id"], at(1.01), at(1.04))
    after = explorer.query.query(row["id"], at(100), at(200))
    beyond = explorer.query.query(row["id"], min_channel=50, max_channel=60)
    for result in (between_samples, after, beyond):
        assert result.values.size == 0 and result.stats["files_read"] == 0
    clipped = explorer.query.query(row["id"], at(-10), at(0.1), 8, 99)
    np.testing.assert_array_equal(clipped.values, original[0:3, 8:10])


def test_duplicate_ingestion_is_rejected(explorer, dataset, tmp_path):
    row, _ = dataset
    with pytest.raises(ConflictError):
        explorer.ingestion.ingest_source(row["source_id"], explorer.storage_options())
    with pytest.raises(ConflictError):
        explorer.ingestion.generate(PARAMS)
    generate_raw(PARAMS, tmp_path / "copy")
    with pytest.raises(ConflictError):
        explorer.ingestion.ingest_path(tmp_path / "copy", explorer.storage_options())
    assert len(explorer.catalog.list_datasets()) == 1


def test_failed_ingestion_is_recorded_and_cleaned(explorer, monkeypatch):
    source = explorer.ingestion.generate(PARAMS)

    def boom(*_):
        raise StorageInconsistencyError("catalog write failed")

    monkeypatch.setattr(explorer.catalog, "register_dataset", boom)
    with pytest.raises(StorageInconsistencyError):
        explorer.ingestion.ingest_source(source["id"], explorer.storage_options())
    monkeypatch.undo()
    assert list(explorer.store.root.iterdir()) == []
    assert explorer.catalog.list_datasets() == []
    record = explorer.catalog.list_records()[0]
    assert record["status"] == "failed" and "catalog write failed" in record["error"]

    with pytest.raises(RawFormatError):
        explorer.ingestion.ingest_path(explorer.settings.data_dir / "nope", explorer.storage_options())
    assert explorer.catalog.list_records()[0]["source_id"] is None
    explorer.ingestion.ingest_source(source["id"], explorer.storage_options())


def test_demo_command_is_idempotent(settings, monkeypatch, capsys):
    monkeypatch.setenv("SDE_DATABASE_URL", settings.database_url)
    monkeypatch.setenv("SDE_DATA_DIR", str(settings.data_dir))
    assert main(["demo"]) == 0
    assert main(["demo"]) == 0
    assert "already exists" in capsys.readouterr().out
