"""The ``seismic-raw`` format: a directory with ``metadata.json`` and ``measurements.npy``."""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any, Literal

import numpy as np
from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator

from .errors import RawFormatError
from .timeaxis import TimeAxis, as_utc, to_us

RAW_FORMAT = "seismic-raw"
RAW_FORMAT_VERSION = 1
METADATA_FILE = "metadata.json"
MEASUREMENTS_FILE = "measurements.npy"

MIN_FREQUENCY_HZ = 0.1
MAX_FREQUENCY_HZ = 10_000.0
MAX_CHANNELS = 2_048


class RawMetadata(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)

    format: Literal["seismic-raw"] = RAW_FORMAT
    format_version: Literal[1] = RAW_FORMAT_VERSION
    name: str = Field(min_length=1, max_length=120)
    created_at: datetime
    start_time: datetime
    sampling_frequency_hz: float = Field(ge=MIN_FREQUENCY_HZ, le=MAX_FREQUENCY_HZ)
    n_samples: int = Field(ge=1, le=100_000_000)
    n_channels: int = Field(ge=1, le=MAX_CHANNELS)
    channel_spacing_m: float = Field(gt=0, le=100_000)
    distance_origin_m: float = 0.0
    units: str = Field(min_length=1, max_length=32)
    dtype: Literal["float32"] = "float32"
    axes: tuple[Literal["time"], Literal["channel"]] = ("time", "channel")
    measurements_file: Literal["measurements.npy"] = MEASUREMENTS_FILE
    measurements_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    generator: dict[str, Any] = Field(default_factory=dict)
    ground_truth: dict[str, Any] = Field(default_factory=dict)

    @field_validator("created_at", "start_time")
    @classmethod
    def _utc(cls, value: datetime) -> datetime:
        return as_utc(value)

    @property
    def axis(self) -> TimeAxis:
        return TimeAxis(to_us(self.start_time), self.sampling_frequency_hz, self.n_samples)

    def distances(self) -> np.ndarray:
        return self.distance_origin_m + np.arange(self.n_channels, dtype=np.float64) * self.channel_spacing_m


@dataclass(frozen=True)
class RawDataset:
    path: Path
    metadata: RawMetadata
    measurements: np.ndarray  # read-only memory map, shape (n_samples, n_channels)


def file_sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for block in iter(lambda: handle.read(1 << 20), b""):
            digest.update(block)
    return digest.hexdigest()


def write_metadata(directory: Path, metadata: RawMetadata) -> None:
    (directory / METADATA_FILE).write_text(metadata.model_dump_json(indent=2) + "\n")


def load_raw(directory: str | Path, *, chunk_samples: int = 1 << 20) -> RawDataset:
    """Open and fully validate a raw dataset without loading it into memory."""
    directory = Path(directory).resolve()
    if not directory.is_dir():
        raise RawFormatError(f"Raw dataset directory not found: {directory}")
    meta_path = directory / METADATA_FILE
    data_path = directory / MEASUREMENTS_FILE
    for path in (meta_path, data_path):
        if not path.is_file():
            raise RawFormatError(f"Missing {path.name} in {directory}")

    try:
        metadata = RawMetadata.model_validate(json.loads(meta_path.read_text()))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise RawFormatError(f"Cannot read {METADATA_FILE}: {exc}") from exc
    except ValidationError as exc:
        problems = [f"{'.'.join(map(str, e['loc']))}: {e['msg']}" for e in exc.errors()]
        raise RawFormatError(f"Invalid {METADATA_FILE}: {'; '.join(problems)}", problems) from exc

    try:
        measurements = np.load(data_path, mmap_mode="r", allow_pickle=False)
    except (OSError, ValueError, EOFError) as exc:
        raise RawFormatError(f"Cannot read {MEASUREMENTS_FILE}: {exc}") from exc
    if not isinstance(measurements, np.ndarray):
        raise RawFormatError(f"{MEASUREMENTS_FILE} is not a NumPy .npy array")
    if measurements.dtype != np.float32:
        raise RawFormatError(f"{MEASUREMENTS_FILE} has dtype {measurements.dtype}, expected float32")
    expected = (metadata.n_samples, metadata.n_channels)
    if measurements.shape != expected:
        raise RawFormatError(f"{MEASUREMENTS_FILE} has shape {measurements.shape}, expected {expected}")
    if file_sha256(data_path) != metadata.measurements_sha256:
        raise RawFormatError(f"{MEASUREMENTS_FILE} checksum does not match {METADATA_FILE}")

    step = max(1, chunk_samples // metadata.n_channels)
    for start in range(0, metadata.n_samples, step):
        if not np.isfinite(measurements[start:start + step]).all():
            raise RawFormatError(f"{MEASUREMENTS_FILE} contains NaN or infinite values near sample {start}")

    return RawDataset(directory, metadata, measurements)


def source_checksum(meta: RawMetadata) -> str:
    """Identify a measurement series by its values and coordinates."""
    identity = "|".join(map(str, (
        meta.measurements_sha256, to_us(meta.start_time), meta.sampling_frequency_hz,
        meta.channel_spacing_m, meta.distance_origin_m,
    )))
    return hashlib.sha256(identity.encode()).hexdigest()
