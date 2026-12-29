import numpy as np
import pyarrow as pa
import pyarrow.parquet as pq
import pytest

from seismic_explorer.benchmark import PATTERNS, build_workload
from seismic_explorer.config import Settings, compression_levels, load_settings
from seismic_explorer.errors import InvalidInputError
from seismic_explorer.generator import GeneratorParams, generate_raw
from seismic_explorer.layouts import compression_ratio
from seismic_explorer.raw import load_raw
from seismic_explorer.storage import ParquetStore, StorageOptions, partition_blocks


def options(**kw):
    return StorageOptions.resolve(Settings(), **kw)


@pytest.mark.parametrize("override, message", [
    ({"strategy": "hash"}, "strategy"),
    ({"channels_per_partition": 0}, "channels_per_partition"),
    ({"partition_duration_s": -1}, "partition_duration_s"),
    ({"row_group_size": 0}, "row_group_size"),
    ({"compression": "rar"}, "compression"),
    ({"compression": "snappy", "compression_level": 3}, "does not support"),
    ({"compression": "none", "compression_level": 1}, "does not support"),
    ({"compression": "zstd", "compression_level": 99}, "compression_level"),
])
def test_invalid_storage_options(override, message):
    with pytest.raises(InvalidInputError, match=message):
        options(**override)


def test_storage_option_defaults_and_aliases():
    default = options()
    assert (default.strategy, default.compression, default.compression_level) == ("time", "zstd", None)
    assert options(compression="uncompressed").compression == "none"
    assert options(compression="zstandard", compression_level=5).compression_level == 5
    configured = load_settings(environ={"SDE_COMPRESSION_LEVEL": "4", "SDE_PARTITION_STRATEGY": "spatial"})
    assert StorageOptions.resolve(configured).compression_level == 4
    assert StorageOptions.resolve(configured, compression="snappy").compression_level is None
    with pytest.raises(InvalidInputError):
        load_settings(environ={"SDE_PARTITION_STRATEGY": "other"})


@pytest.mark.parametrize("strategy, count", [("time", 3), ("spatial", 4), ("time_spatial", 12)])
def test_partition_blocks_tile_the_grid(strategy, count):
    opts = options(strategy=strategy, partition_duration_s=1.0, channels_per_partition=3)
    blocks = partition_blocks(250, 10, 100.0, opts)
    assert len(blocks) == count
    grid = np.zeros((250, 10), dtype=int)
    for t0, t1, c0, c1 in blocks:
        grid[t0:t1, c0:c1] += 1
    assert (grid == 1).all()


def test_too_many_partitions_rejected():
    with pytest.raises(InvalidInputError, match="too small"):
        partition_blocks(100_000, 100, 100.0, options(strategy="time_spatial", partition_duration_s=1,
                                                     channels_per_partition=1))


@pytest.fixture(scope="module")
def raw(tmp_path_factory):
    directory = tmp_path_factory.mktemp("raw") / "d"
    generate_raw(GeneratorParams(duration_s=2.0, sampling_frequency_hz=50.0, n_channels=10, seed=3), directory)
    return load_raw(directory)


@pytest.mark.parametrize("strategy", ["time", "spatial", "time_spatial"])
@pytest.mark.parametrize("codec, level", [("none", None), ("snappy", None), ("zstd", 1), ("zstd", 9)])
def test_layouts_preserve_measurements(raw, tmp_path, strategy, codec, level):
    if level:
        assert compression_levels(codec)
    store = ParquetStore(tmp_path)
    opts = options(strategy=strategy, partition_duration_s=0.5, channels_per_partition=4,
                   row_group_size=64, compression=codec, compression_level=level)
    files = store.write("layout", raw, opts)
    axis = raw.metadata.axis
    timestamps = axis.timestamps_us(0, 100)
    rebuilt = np.full((100, 10), np.nan, dtype=np.float32)
    for f in files:
        path = store.resolve(f.path)
        table = pq.read_table(path)
        ts = table["timestamp"].cast(pa.int64()).to_numpy()
        ch = table["channel"].to_numpy()
        assert (ts.min(), ts.max()) == (f.start_us, f.end_us)
        assert (ch.min(), ch.max()) == (f.min_channel, f.max_channel)
        np.testing.assert_array_equal(table["distance"].to_numpy(), raw.metadata.distances()[ch])
        rebuilt[np.searchsorted(timestamps, ts), ch] = table["value"].to_numpy()
        written = pq.read_metadata(path).row_group(0).column(3).compression.lower()
        assert written == ("uncompressed" if codec == "none" else codec)
    np.testing.assert_array_equal(rebuilt, raw.measurements)
    detail = store.inspect(files[0])
    assert detail["layout"] == f"{strategy}_partitioned_v1"
    assert [c["name"] for c in detail["columns"]] == ["timestamp", "channel", "distance", "value"]


def test_workload_is_reproducible_and_limited():
    a = build_workload(1000, 50, list(PATTERNS), seed=4, limit=1_000_000)
    assert a == build_workload(1000, 50, list(PATTERNS), seed=4, limit=1_000_000)
    by = {i.pattern: i for i in a}
    assert by["full"].size == 50_000
    assert by["narrow_time"].c1 - by["narrow_time"].c0 == 50 and by["narrow_time"].t1 - by["narrow_time"].t0 == 50
    narrow = by["long_time_narrow_space"]
    assert (narrow.t0, narrow.t1) == (0, 1000)
    assert by["small_region"].size < by["large_region"].size < by["full"].size
    for limit in (1, 20, 3000):
        for item in build_workload(1000, 50, list(PATTERNS), seed=4, limit=limit):
            assert 0 < item.size <= limit
    assert all(i.limited for i in build_workload(1000, 50, ["full"], 0, 1000))


def test_compression_ratio_definition():
    assert compression_ratio(400, 200) == 2.0
    assert compression_ratio(400, 800) == 0.5
