"""Uniform sampling grid expressed in integer UTC microseconds."""

from __future__ import annotations

import math
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone

import numpy as np

US_PER_SECOND = 1_000_000
EPOCH = datetime(1970, 1, 1, tzinfo=timezone.utc)
DEFAULT_START = datetime(2026, 1, 1, tzinfo=timezone.utc)


def as_utc(value: datetime) -> datetime:
    if value.tzinfo is None:
        return value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc)


def to_us(value: datetime) -> int:
    delta = as_utc(value) - EPOCH
    return (delta.days * 86_400 + delta.seconds) * US_PER_SECOND + delta.microseconds


def from_us(value: int) -> datetime:
    return EPOCH + timedelta(microseconds=int(value))


@dataclass(frozen=True)
class TimeAxis:
    start_us: int
    frequency_hz: float
    n_samples: int

    def offset_us(self, index: int) -> int:
        return int(round(index * US_PER_SECOND / self.frequency_hz))

    def timestamp_us(self, index: int) -> int:
        return self.start_us + self.offset_us(index)

    def timestamps_us(self, start: int, stop: int) -> np.ndarray:
        idx = np.arange(start, stop, dtype=np.float64)
        offsets = np.rint(idx * US_PER_SECOND / self.frequency_hz).astype(np.int64)
        return self.start_us + offsets

    @property
    def end_us(self) -> int:
        return self.timestamp_us(self.n_samples - 1)

    def index_range(self, lower_us: int, upper_us: int) -> tuple[int, int]:
        """Return the half-open index interval of samples inside [lower_us, upper_us]."""
        if upper_us < self.start_us or lower_us > self.end_us or upper_us < lower_us:
            return 0, 0
        lower_us = max(lower_us, self.start_us)
        upper_us = min(upper_us, self.end_us)

        first = math.floor((lower_us - self.start_us) * self.frequency_hz / US_PER_SECOND)
        first = min(max(first, 0), self.n_samples)
        while first > 0 and self.timestamp_us(first - 1) >= lower_us:
            first -= 1
        while first < self.n_samples and self.timestamp_us(first) < lower_us:
            first += 1

        last = math.ceil((upper_us - self.start_us) * self.frequency_hz / US_PER_SECOND)
        last = min(max(last, 0), self.n_samples - 1)
        while last + 1 < self.n_samples and self.timestamp_us(last + 1) <= upper_us:
            last += 1
        while last >= 0 and self.timestamp_us(last) > upper_us:
            last -= 1

        if last < first:
            return 0, 0
        return first, last + 1
