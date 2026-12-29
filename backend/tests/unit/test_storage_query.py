import contextlib
from dataclasses import replace
from datetime import timedelta

import numpy as np
import pyarrow as pa
import pyarrow.parquet as pq
import pytest

from seismic_explorer.config import Settings, load_settings
from seismic_explorer.errors import InvalidInputError, QueryLimitError, StorageInconsistencyError
from seismic_explorer.generator import GeneratorParams, generate_raw
from seismic_explorer.query import QueryEngine, plan_query
from seismic_explorer.raw import load_raw
from seismic_explorer.storage import SCHEMA, ParquetStore, ReadStats, StorageOptions
from seismic_explorer.timeaxis import DEFAULT_START, TimeAxis, from_us, to_us


@pytest.fixture
def stored(tmp_path):
    generate_raw(GeneratorParams(duration_s=3.0, sampling_frequency_hz=40.0, n_channels=8, channel_spacing_m=2.5),
                 tmp_path / "raw")
    raw = load_raw(tmp_path / "raw")
    store = ParquetStore(tmp_path / "store")
    options = StorageOptions(partition_duration_s=1.0, row_group_size=100, compression="zstd")
    files = store.write("ds", raw, options)
    return raw, store, files


def test_partitions_and_row_groups(stored):
    raw, store, files = stored
    assert len(files) == 3
    axis = raw.metadata.axis
    for i, f in enumerate(files):
        path = store.resolve(f.path)
        meta = pq.read_metadata(path)
        assert f.row_count == meta.num_rows == 40 * 8
        assert f.file_size == path.stat().st_size
        assert f.start_us == axis.timestamp_us(i * 40)
        assert f.end_us == axis.timestamp_us(i * 40 + 39)
        assert (f.min_channel, f.max_channel, f.compression) == (0, 7, "zstd")
        assert [meta.row_group(g).num_rows for g in range(meta.num_row_groups)] == [100, 100, 100, 20]
        assert meta.row_group(0).column(3).compression == "ZSTD"


def test_values_and_coordinates_are_preserved(stored):
    raw, store, files = stored
    table = pa.concat_tables([pq.read_table(store.resolve(f.path)) for f in files])
    assert table.schema.equals(SCHEMA)
    np.testing.assert_array_equal(table["value"].to_numpy(), np.asarray(raw.measurements).ravel())
    np.testing.assert_array_equal(table["channel"].to_numpy(), np.tile(np.arange(8), 120))
    np.testing.assert_array_equal(table["distance"].to_numpy(), np.tile(np.arange(8) * 2.5, 120))
    expected_ts = np.repeat(raw.metadata.axis.timestamps_us(0, 120), 8)
    np.testing.assert_array_equal(table["timestamp"].cast(pa.int64()).to_numpy(), expected_ts)


@pytest.mark.parametrize("codec", ["snappy", "gzip", "lz4", "none"])
def test_other_codecs(stored, tmp_path, codec):
    raw, store, _ = stored
    (f,) = store.write(codec, raw, StorageOptions(partition_duration_s=10, row_group_size=37, compression=codec))
    values = pq.read_table(store.resolve(f.path))["value"].to_numpy()
    np.testing.assert_array_equal(values, np.asarray(raw.measurements).ravel())


def test_read_skips_irrelevant_row_groups(stored):
    raw, store, files = stored
    axis = raw.metadata.axis
    stats = ReadStats()
    lo, hi = axis.timestamp_us(2), axis.timestamp_us(3)
    chunks = list(store.read(files[:1], lo, hi, 1, 3, stats))
    assert stats.row_groups_total == 4 and stats.row_groups_read == 1
    assert stats.rows_scanned == 100
    (chunk,) = chunks
    np.testing.assert_array_equal(chunk.values.reshape(2, 3), raw.measurements[2:4, 1:4])


def test_failed_write_leaves_no_files(stored):
    raw, store, _ = stored
    broken = np.array(raw.measurements)
    broken[100, 0] = np.inf
    with pytest.raises(Exception, match="Non-finite"):
        store.write("bad", replace(raw, measurements=broken),
                    StorageOptions(partition_duration_s=1, row_group_size=64, compression="snappy"))
    assert sorted(p.name for p in store.root.iterdir()) == ["ds"]


def test_missing_or_tampered_file_is_detected(stored):
    _, store, files = stored
    f = files[0]
    with pytest.raises(StorageInconsistencyError, match="does not match"):
        list(store.read([replace(f, row_count=1)], f.start_us, f.end_us, 0, 7, ReadStats()))
    store.resolve(f.path).unlink()
    with pytest.raises(StorageInconsistencyError, match="missing"):
        list(store.read([f], f.start_us, f.end_us, 0, 7, ReadStats()))


class FakeCatalog:
    def __init__(self, dataset, files):
        self.dataset, self.files = dataset, files

    def session(self):
        return contextlib.nullcontext()

    def get_dataset(self, _):
        return self.dataset

    def get_layout(self, *_):
        return {"id": "ds", "file_count": len(self.files)}

    def find_files(self, _, lo, hi, c0, c1):
        found = [f for f in self.files if f.start_us <= hi and f.end_us >= lo]
        return len(found), found


def _dataset(raw, files):
    meta = raw.metadata
    return {"id": "ds", "layout_id": "ds", "start_time": meta.start_time, "sampling_frequency_hz": meta.sampling_frequency_hz,
            "n_samples": meta.n_samples, "n_channels": meta.n_channels, "file_count": len(files)}


def test_query_engine_with_in_memory_catalog(stored):
    raw, store, files = stored
    engine = QueryEngine(FakeCatalog(_dataset(raw, files), files), store, max_samples=1000)
    result = engine.query("ds", DEFAULT_START + timedelta(seconds=0.5),
                          DEFAULT_START + timedelta(seconds=1.5), 2, 5)
    np.testing.assert_array_equal(result.values, raw.measurements[20:61, 2:6])
    assert result.stats["files_read"] == 2
    assert result.stats["rows_returned"] == 41 * 4


def test_plan_validation_and_limit(stored):
    raw, _, files = stored
    ds = _dataset(raw, files)
    later = DEFAULT_START + timedelta(seconds=1)
    with pytest.raises(InvalidInputError):
        plan_query(ds, later, DEFAULT_START, None, None, 1000)
    with pytest.raises(InvalidInputError):
        plan_query(ds, None, None, 5, 2, 1000)
    with pytest.raises(QueryLimitError):
        plan_query(ds, None, None, None, None, 100)
    assert plan_query(ds, DEFAULT_START + timedelta(hours=1), None, None, None, 1000).size == 0
    assert plan_query(ds, None, None, 8, None, 1000).size == 0
    assert plan_query(ds, None, None, 6, 100, 1000).n_channels == 2


def test_time_axis_index_range_with_rounding():
    axis = TimeAxis(to_us(DEFAULT_START), 333.0, 5000)
    ts = axis.timestamps_us(0, 5000)
    assert [axis.timestamp_us(i) for i in range(0, 5000, 97)] == ts[::97].tolist()
    rng = np.random.default_rng(0)
    for _ in range(200):
        lo, hi = sorted(rng.integers(axis.start_us, axis.end_us + 1, 2).tolist())
        expected = np.nonzero((ts >= lo) & (ts <= hi))[0]
        first, stop = axis.index_range(lo, hi)
        assert (first, stop) == ((expected[0], expected[-1] + 1) if len(expected) else (0, 0))
    assert to_us(from_us(axis.end_us)) == axis.end_us


def test_config_loading(tmp_path):
    path = tmp_path / "c.toml"
    path.write_text('[storage]\ndata_dir = "store"\ncompression = "snappy"\n')
    settings = load_settings(path, environ={"SDE_MAX_QUERY_SAMPLES": "10"})
    assert settings.data_dir == (tmp_path / "store").resolve()
    assert settings.compression == "snappy" and settings.max_query_samples == 10
    with pytest.raises(InvalidInputError):
        load_settings(environ={"SDE_COMPRESSION": "brotli"})
    with pytest.raises(InvalidInputError):
        StorageOptions.resolve(Settings(), compression="brotli")
