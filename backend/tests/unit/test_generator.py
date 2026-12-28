import json

import numpy as np
import pytest
from pydantic import ValidationError

from seismic_explorer.cli import main
from seismic_explorer.errors import ConflictError, InvalidInputError, RawFormatError
from seismic_explorer.generator import GeneratorParams, generate_raw
from seismic_explorer.raw import file_sha256, load_raw

SMALL = dict(duration_s=2.0, sampling_frequency_hz=50.0, n_channels=12, channel_spacing_m=5.0, seed=7)


def test_generation_is_deterministic(tmp_path):
    params = GeneratorParams(**SMALL)
    generate_raw(params, tmp_path / "a")
    generate_raw(params, tmp_path / "b")
    a, b = load_raw(tmp_path / "a"), load_raw(tmp_path / "b")
    np.testing.assert_array_equal(a.measurements, b.measurements)
    assert a.metadata.ground_truth == b.metadata.ground_truth

    generate_raw(GeneratorParams(**{**SMALL, "seed": 8}), tmp_path / "c")
    assert not np.array_equal(a.measurements, load_raw(tmp_path / "c").measurements)


def test_shape_and_coordinates_follow_parameters(tmp_path):
    meta = generate_raw(GeneratorParams(**SMALL), tmp_path / "d")
    raw = load_raw(tmp_path / "d")
    assert raw.measurements.shape == (100, 12)
    assert raw.measurements.dtype == np.float32
    np.testing.assert_allclose(meta.distances(), np.arange(12) * 5.0)
    assert meta.axis.timestamp_us(1) - meta.axis.timestamp_us(0) == 20_000


def test_sinusoid_component(tmp_path):
    params = GeneratorParams(**SMALL, noise_std=0, event_count=0, sine_amplitude=2.0, sine_frequency_hz=5.0)
    generate_raw(params, tmp_path / "d")
    t = np.arange(100) / 50.0
    column = load_raw(tmp_path / "d").measurements[:, 0]
    np.testing.assert_allclose(column, 2.0 * np.sin(2 * np.pi * 5.0 * t), atol=1e-5)


def test_noise_level(tmp_path):
    params = GeneratorParams(**SMALL, noise_std=0.5, sine_amplitude=0, event_count=0)
    generate_raw(params, tmp_path / "d")
    assert load_raw(tmp_path / "d").measurements.std() == pytest.approx(0.5, rel=0.1)


@pytest.mark.parametrize("event_type", ["propagating", "localized"])
def test_events_match_ground_truth(tmp_path, event_type):
    params = GeneratorParams(
        duration_s=4.0, sampling_frequency_hz=100.0, n_channels=40, channel_spacing_m=10.0,
        noise_std=0, sine_amplitude=0, event_type=event_type, event_count=1,
        event_amplitude=5.0, event_frequency_hz=10.0, propagation_velocity_m_s=400.0,
    )
    meta = generate_raw(params, tmp_path / "d")
    data = load_raw(tmp_path / "d").measurements
    (event,) = meta.ground_truth["events"]
    onset = int(np.ceil(event["onset_s"] * 100))
    assert not data[: onset - 1].any()
    center = np.abs(data[:, event["channel"]]).max()
    far = 0 if event["channel"] > 20 else 39
    assert center > 0
    assert np.abs(data[:, far]).max() < center
    if event_type == "propagating":
        delay = abs(far - event["channel"]) * 10.0 / 400.0
        arrival = int((event["onset_s"] + delay) * 100)
        assert not data[: arrival - 1, far].any()
        assert arrival >= 400 or data[arrival + 1:, far].any()


@pytest.mark.parametrize("override", [
    {"duration_s": 0},
    {"sampling_frequency_hz": 0},
    {"sampling_frequency_hz": 1e9},
    {"n_channels": 0},
    {"channel_spacing_m": -1},
    {"noise_std": -0.1},
    {"seed": -1},
    {"name": "   "},
    {"sine_frequency_hz": 30.0},
    {"duration_s": 0.001},
    {"noise_std": float("nan")},
    {"unknown": 1},
])
def test_invalid_parameters_are_rejected(override):
    with pytest.raises(ValidationError):
        GeneratorParams(**{**SMALL, **override})


def test_generation_limit_and_existing_output(tmp_path):
    params = GeneratorParams(**SMALL)
    with pytest.raises(InvalidInputError, match="generation limit"):
        generate_raw(params, tmp_path / "big", max_values=10)
    generate_raw(params, tmp_path / "d")
    with pytest.raises(ConflictError):
        generate_raw(params, tmp_path / "d")


def _corrupt(directory, mutate):
    path = directory / "metadata.json"
    meta = json.loads(path.read_text())
    mutate(meta)
    path.write_text(json.dumps(meta))


def test_raw_validation(tmp_path):
    params = GeneratorParams(**SMALL)
    generate_raw(params, tmp_path / "shape")
    _corrupt(tmp_path / "shape", lambda m: m.update(n_channels=3))
    with pytest.raises(RawFormatError, match="shape"):
        load_raw(tmp_path / "shape")

    generate_raw(params, tmp_path / "trav")
    _corrupt(tmp_path / "trav", lambda m: m.update(measurements_file="../x.npy"))
    with pytest.raises(RawFormatError, match="measurements_file"):
        load_raw(tmp_path / "trav")

    directory = tmp_path / "nan"
    generate_raw(params, directory)
    data = np.load(directory / "measurements.npy")
    data[5, 2] = np.nan
    np.save(directory / "measurements.npy", data)
    with pytest.raises(RawFormatError, match="checksum"):
        load_raw(directory)
    _corrupt(directory, lambda m: m.update(measurements_sha256=file_sha256(directory / "measurements.npy")))
    with pytest.raises(RawFormatError, match="NaN"):
        load_raw(directory)

    with pytest.raises(RawFormatError, match="not found"):
        load_raw(tmp_path / "missing")


def test_cli_generate(tmp_path, capsys):
    out = tmp_path / "cli"
    assert main(["generate", str(out), "--duration-s", "1", "--n-channels", "4", "--seed", "3"]) == 0
    assert load_raw(out).measurements.shape == (100, 4)
    assert main(["generate", str(tmp_path / "bad"), "--n-channels", "0"]) == 2
    assert "n_channels" in capsys.readouterr().err
