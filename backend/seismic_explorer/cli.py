"""Command-line interface for generation, ingestion, setup and serving."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from uuid import UUID

from pydantic import ValidationError

from .app import Explorer
from .benchmark import PATTERNS, BenchmarkRequest
from .config import COMPRESSION_CODECS, STRATEGIES, load_settings
from .errors import ConflictError, ExplorerError
from .generator import GeneratorParams, generate_raw

DEMO_PARAMS = GeneratorParams(
    name="Demo propagating waves",
    duration_s=12.0,
    sampling_frequency_hz=100.0,
    n_channels=64,
    channel_spacing_m=8.0,
    noise_std=0.12,
    sine_amplitude=0.25,
    sine_frequency_hz=1.5,
    event_count=4,
    event_amplitude=3.5,
    event_frequency_hz=7.0,
    propagation_velocity_m_s=500.0,
    seed=2026,
)

_GENERATOR_FLAGS = {
    "name": str,
    "duration_s": float,
    "sampling_frequency_hz": float,
    "n_channels": int,
    "channel_spacing_m": float,
    "noise_std": float,
    "sine_amplitude": float,
    "sine_frequency_hz": float,
    "event_type": str,
    "event_count": int,
    "event_amplitude": float,
    "event_frequency_hz": float,
    "propagation_velocity_m_s": float,
    "seed": int,
}


_STORAGE_FLAGS = ("strategy", "partition_duration_s", "channels_per_partition", "row_group_size",
                  "compression", "compression_level")


def _storage_flags(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--strategy", choices=STRATEGIES)
    parser.add_argument("--partition-duration-s", type=float)
    parser.add_argument("--channels-per-partition", type=int)
    parser.add_argument("--row-group-size", type=int)
    parser.add_argument("--compression", choices=(*COMPRESSION_CODECS, "uncompressed"))
    parser.add_argument("--compression-level", type=int)


def _options(explorer: Explorer, args: argparse.Namespace):
    return explorer.storage_options(**{k: getattr(args, k) for k in _STORAGE_FLAGS})


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="seismic-explorer", description="Seismic Data Explorer")
    parser.add_argument("--config", help="Path to a TOML configuration file (or set SDE_CONFIG)")
    commands = parser.add_subparsers(dest="command", required=True)

    commands.add_parser("init-db", help="Create or migrate the catalog schema")

    gen = commands.add_parser("generate", help="Write a synthetic raw dataset to a directory")
    gen.add_argument("output", type=Path, help="Directory to create")
    defaults = GeneratorParams()
    for name, kind in _GENERATOR_FLAGS.items():
        extra = {"choices": ("propagating", "localized")} if name == "event_type" else {"type": kind}
        gen.add_argument(f"--{name.replace('_', '-')}", default=getattr(defaults, name),
                         help=f"default: {getattr(defaults, name)}", **extra)

    ingest = commands.add_parser("ingest", help="Ingest a raw dataset directory into Parquet and the catalog")
    ingest.add_argument("directory", type=Path)
    _storage_flags(ingest)

    layout = commands.add_parser("add-layout", help="Create another storage layout for a dataset")
    layout.add_argument("dataset_id", type=UUID)
    layout.add_argument("--name")
    _storage_flags(layout)

    bench = commands.add_parser("benchmark", help="Compare the storage layouts of a dataset")
    bench.add_argument("dataset_id", type=UUID)
    bench.add_argument("--layout", type=UUID, action="append", help="Layout to include (repeatable; default all)")
    bench.add_argument("--pattern", choices=PATTERNS, action="append", help="Pattern to run (repeatable; default all)")
    bench.add_argument("--repetitions", type=int, default=5)
    bench.add_argument("--seed", type=int, default=0)
    bench.add_argument("--name")

    commands.add_parser("demo", help="Generate and ingest the reproducible demonstration dataset")
    commands.add_parser("serve", help="Run the API server")
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        settings = load_settings(args.config)
        if args.command == "generate":
            params = GeneratorParams(**{k: getattr(args, k) for k in _GENERATOR_FLAGS})
            meta = generate_raw(params, args.output, max_values=settings.max_generated_samples)
            print(f"Wrote {meta.n_samples} samples x {meta.n_channels} channels to {args.output.resolve()}")
            return 0

        explorer = Explorer.create(settings)
        if args.command == "init-db":
            explorer.catalog.initialize()
            print("Catalog schema is ready")
        elif args.command == "ingest":
            options = _options(explorer, args)
            dataset = explorer.ingestion.ingest_path(args.directory, options)
            print(f"Ingested dataset {dataset['id']} ({dataset['row_count']:,} rows in {dataset['file_count']} files)")
        elif args.command == "add-layout":
            created = explorer.layouts.create(args.dataset_id, _options(explorer, args), args.name)
            print(f"Created layout {created['id']} ({created['file_count']} files, {created['storage_bytes']:,} bytes)")
        elif args.command == "benchmark":
            ids = args.layout or [l["id"] for l in explorer.catalog.list_layouts(args.dataset_id)]
            run = explorer.benchmarks.run(BenchmarkRequest(
                dataset_id=args.dataset_id, layout_ids=ids, patterns=args.pattern or list(PATTERNS),
                repetitions=args.repetitions, seed=args.seed, name=args.name))
            print(json.dumps(run, indent=2, default=str))
        elif args.command == "demo":
            explorer.catalog.initialize()
            _demo(explorer)
        elif args.command == "serve":
            import uvicorn
            from .api import create_app

            uvicorn.run(create_app(settings), host=settings.host, port=settings.port)
    except ExplorerError as exc:
        print(f"error: {exc.message}", file=sys.stderr)
        return 1
    except ValidationError as exc:
        for err in exc.errors():
            field = ".".join(map(str, err["loc"])) or "input"
            print(f"error: {field}: {err['msg']}", file=sys.stderr)
        return 2
    return 0


def _demo(explorer: Explorer) -> None:
    try:
        source = explorer.ingestion.generate(DEMO_PARAMS)
    except ConflictError as exc:
        if not exc.details:
            raise
        source = explorer.catalog.get_source(exc.details["source_id"])
    if source["dataset_id"]:
        print(f"Demo dataset already exists: {source['dataset_id']}")
        return
    dataset = explorer.ingestion.ingest_source(source["id"], explorer.storage_options())
    print(f"Demo dataset ready: {dataset['id']}")


if __name__ == "__main__":
    raise SystemExit(main())
