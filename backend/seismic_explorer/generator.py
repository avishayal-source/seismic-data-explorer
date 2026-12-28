"""Deterministic synthetic seismic data generation."""

from __future__ import annotations

import shutil
import tempfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Literal

import numpy as np
from pydantic import BaseModel, ConfigDict, Field, model_validator

from .errors import ConflictError, InvalidInputError
from .raw import (
    MAX_CHANNELS,
    MAX_FREQUENCY_HZ,
    MEASUREMENTS_FILE,
    MIN_FREQUENCY_HZ,
    RawMetadata,
    file_sha256,
    write_metadata,
)
from .timeaxis import DEFAULT_START, as_utc

# Fixed chunking keeps the noise stream independent of machine memory.
_CHUNK_VALUES = 1 << 20


class GeneratorParams(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)

    name: str = Field("Synthetic survey", min_length=1, max_length=120)
    duration_s: float = Field(10.0, gt=0, le=86_400)
    sampling_frequency_hz: float = Field(100.0, ge=MIN_FREQUENCY_HZ, le=MAX_FREQUENCY_HZ)
    n_channels: int = Field(48, ge=1, le=MAX_CHANNELS)
    channel_spacing_m: float = Field(10.0, gt=0, le=100_000)
    distance_origin_m: float = Field(0.0, ge=-1e7, le=1e7)
    start_time: datetime = DEFAULT_START
    noise_std: float = Field(0.15, ge=0, le=1e6)
    sine_amplitude: float = Field(0.3, ge=0, le=1e6)
    sine_frequency_hz: float = Field(2.0, gt=0)
    event_type: Literal["propagating", "localized"] = "propagating"
    event_count: int = Field(3, ge=0, le=50)
    event_amplitude: float = Field(3.0, ge=0, le=1e6)
    event_frequency_hz: float = Field(8.0, gt=0)
    propagation_velocity_m_s: float = Field(600.0, gt=0, le=1e7)
    seed: int = Field(42, ge=0, le=2**32 - 1)
    units: str = Field("a.u.", min_length=1, max_length=32)

    @property
    def n_samples(self) -> int:
        return max(1, int(round(self.duration_s * self.sampling_frequency_hz)))

    @property
    def total_values(self) -> int:
        return self.n_samples * self.n_channels

    @model_validator(mode="after")
    def _check(self) -> "GeneratorParams":
        self.name = self.name.strip()
        if not self.name:
            raise ValueError("name must not be blank")
        if self.duration_s * self.sampling_frequency_hz < 1:
            raise ValueError("duration_s is too short for one sample at this sampling frequency")
        nyquist = self.sampling_frequency_hz / 2
        if self.sine_amplitude > 0 and self.sine_frequency_hz >= nyquist:
            raise ValueError(f"sine_frequency_hz must be below the Nyquist frequency ({nyquist:g} Hz)")
        if self.event_count > 0 and self.event_amplitude > 0 and self.event_frequency_hz >= nyquist:
            raise ValueError(f"event_frequency_hz must be below the Nyquist frequency ({nyquist:g} Hz)")
        self.start_time = as_utc(self.start_time)
        if not 1900 <= self.start_time.year <= 2200:
            raise ValueError("start_time must be between the years 1900 and 2200")
        return self


def _plan_events(params: GeneratorParams, rng: np.random.Generator) -> list[dict[str, Any]]:
    duration = params.n_samples / params.sampling_frequency_hz
    length = params.n_channels * params.channel_spacing_m
    events = []
    for i in range(params.event_count):
        slot = duration / params.event_count
        onset = (i + rng.uniform(0.1, 0.6)) * slot
        channel = int(rng.integers(0, params.n_channels))
        event: dict[str, Any] = {
            "type": params.event_type,
            "onset_s": round(float(onset), 6),
            "channel": channel,
            "distance_m": params.distance_origin_m + channel * params.channel_spacing_m,
            "amplitude": round(params.event_amplitude * float(rng.uniform(0.7, 1.2)), 6),
            "frequency_hz": params.event_frequency_hz,
            "duration_s": round(max(4.0 / params.event_frequency_hz, 2.0 / params.sampling_frequency_hz), 6),
        }
        if params.event_type == "propagating":
            event["velocity_m_s"] = params.propagation_velocity_m_s
            event["decay_distance_m"] = max(length, params.channel_spacing_m)
        else:
            event["spatial_radius_m"] = max(length / 8, params.channel_spacing_m)
        events.append(event)
    return events


def _event_signal(event: dict[str, Any], t: np.ndarray, offsets: np.ndarray) -> np.ndarray:
    distance = np.abs(offsets - offsets[event["channel"]])
    if event["type"] == "propagating":
        arrival = event["onset_s"] + distance / event["velocity_m_s"]
        gain = np.exp(-distance / event["decay_distance_m"])
    else:
        arrival = np.full_like(distance, event["onset_s"])
        gain = np.exp(-0.5 * (distance / (event["spatial_radius_m"] / 2)) ** 2)
    dt = t[:, None] - arrival[None, :]
    width = event["duration_s"]
    envelope = np.where(dt >= 0, np.exp(-dt / (width / 3)), 0.0)
    carrier = np.sin(2 * np.pi * event["frequency_hz"] * dt)
    return event["amplitude"] * gain[None, :] * envelope * carrier


def generate_raw(params: GeneratorParams, directory: str | Path, *, max_values: int = 5_000_000) -> RawMetadata:
    """Write a raw dataset to ``directory``, which must not already exist."""
    if params.total_values > max_values:
        raise InvalidInputError(
            f"Requested {params.total_values:,} values, above the generation limit of {max_values:,}",
            {"requested": params.total_values, "limit": max_values},
        )
    target = Path(directory).resolve()
    if target.exists():
        raise ConflictError(f"Output directory already exists: {target}")
    target.parent.mkdir(parents=True, exist_ok=True)

    seed_seq = np.random.SeedSequence(params.seed)
    event_rng, noise_rng = (np.random.default_rng(s) for s in seed_seq.spawn(2))
    events = _plan_events(params, event_rng) if params.event_amplitude > 0 else []

    offsets = np.arange(params.n_channels, dtype=np.float64) * params.channel_spacing_m
    # A slow channel phase drift makes the sinusoid visible across space.
    phase = 2 * np.pi * offsets / max(1.0, params.n_channels * params.channel_spacing_m)

    staging = Path(tempfile.mkdtemp(prefix=".gen-", dir=target.parent))
    try:
        data_path = staging / MEASUREMENTS_FILE
        shape = (params.n_samples, params.n_channels)
        array = np.lib.format.open_memmap(data_path, mode="w+", dtype=np.float32, shape=shape)
        step = max(1, _CHUNK_VALUES // params.n_channels)
        for start in range(0, params.n_samples, step):
            stop = min(start + step, params.n_samples)
            t = np.arange(start, stop, dtype=np.float64) / params.sampling_frequency_hz
            block = noise_rng.standard_normal((stop - start, params.n_channels)) * params.noise_std
            if params.sine_amplitude:
                block += params.sine_amplitude * np.sin(
                    2 * np.pi * params.sine_frequency_hz * t[:, None] - phase[None, :]
                )
            for event in events:
                block += _event_signal(event, t, offsets)
            array[start:stop] = block
        array.flush()
        del array

        metadata = RawMetadata(
            name=params.name,
            created_at=datetime.now(timezone.utc),
            start_time=params.start_time,
            sampling_frequency_hz=params.sampling_frequency_hz,
            n_samples=params.n_samples,
            n_channels=params.n_channels,
            channel_spacing_m=params.channel_spacing_m,
            distance_origin_m=params.distance_origin_m,
            units=params.units,
            measurements_sha256=file_sha256(data_path),
            generator={"version": 1, "params": params.model_dump(mode="json")},
            ground_truth={
                "noise_std": params.noise_std,
                "sinusoid": {"frequency_hz": params.sine_frequency_hz, "amplitude": params.sine_amplitude},
                "events": events,
            },
        )
        write_metadata(staging, metadata)
        staging.rename(target)
    except BaseException:
        shutil.rmtree(staging, ignore_errors=True)
        raise
    return metadata
