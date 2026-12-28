"""Application configuration loaded from TOML and environment variables."""

from __future__ import annotations

import os
import tomllib
from dataclasses import dataclass, fields, replace
from pathlib import Path
from typing import Any

from .errors import InvalidInputError

COMPRESSION_CODECS = ("zstd", "snappy", "gzip", "lz4", "none")


@dataclass(frozen=True)
class Settings:
    database_url: str = "postgresql:///seismic"
    data_dir: Path = Path("data")
    partition_duration_s: float = 2.0
    row_group_size: int = 8_192
    compression: str = "zstd"
    max_query_samples: int = 250_000
    max_generated_samples: int = 5_000_000
    host: str = "127.0.0.1"
    port: int = 8000
    frontend_dir: Path | None = None

    @property
    def raw_dir(self) -> Path:
        return self.data_dir / "raw"

    @property
    def store_dir(self) -> Path:
        return self.data_dir / "store"

    def validate(self) -> "Settings":
        if self.partition_duration_s <= 0:
            raise InvalidInputError("partition_duration_s must be positive")
        if self.row_group_size < 1:
            raise InvalidInputError("row_group_size must be at least 1")
        if self.compression not in COMPRESSION_CODECS:
            raise InvalidInputError(f"compression must be one of {', '.join(COMPRESSION_CODECS)}")
        if self.max_query_samples < 1 or self.max_generated_samples < 1:
            raise InvalidInputError("sample limits must be positive")
        return self


def _coerce(name: str, value: Any, base: Path) -> Any:
    if name in ("data_dir", "frontend_dir"):
        path = Path(value).expanduser()
        return (path if path.is_absolute() else base / path).resolve()
    default = getattr(Settings, name)
    return type(default)(value)


def load_settings(path: str | Path | None = None, environ: dict[str, str] | None = None) -> Settings:
    """Load settings from a TOML file, then apply ``SDE_<NAME>`` environment overrides."""
    env = os.environ if environ is None else environ
    path = path or env.get("SDE_CONFIG")
    known = {f.name for f in fields(Settings)}
    values: dict[str, Any] = {}
    base = Path.cwd()
    if path:
        config_path = Path(path).expanduser().resolve()
        if not config_path.is_file():
            raise InvalidInputError(f"Configuration file not found: {config_path}")
        try:
            raw = tomllib.loads(config_path.read_text())
        except tomllib.TOMLDecodeError as exc:
            raise InvalidInputError(f"Invalid TOML in {config_path}: {exc}") from exc
        base = config_path.parent
        for section in raw.values():
            if not isinstance(section, dict):
                raise InvalidInputError("Configuration values must be grouped into TOML sections")
            for key, value in section.items():
                if key not in known:
                    raise InvalidInputError(f"Unknown configuration key: {key}")
                values[key] = _coerce(key, value, base)
    for key in known:
        env_value = env.get(f"SDE_{key.upper()}")
        if env_value is not None:
            values[key] = _coerce(key, env_value, Path.cwd())
    values.setdefault("data_dir", (base / "data").resolve())
    return replace(Settings(), **values).validate()
