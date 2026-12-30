import argparse
import contextlib
import json
import sys
from collections.abc import Callable, Mapping, Sequence
from dataclasses import asdict
from pathlib import Path
from typing import TextIO

from src.application.ingest_source import ingest_source
from src.domain.ingestion import (
    DEFAULT_SAMPLE_LIMIT,
    MAX_SAMPLE_LIMIT,
    IngestionError,
    IngestionSpec,
    RawRecordStore,
    SourceConnector,
)
from src.domain.source_governance import SourceGovernanceError, require_approved_source
from src.infrastructure.connectors.openfda import (
    ALLOWED_OPENFDA_SORTS,
    OpenFDADrugLabelConnector,
)
from src.infrastructure.http_client import HttpJsonClient, RetryPolicy
from src.infrastructure.source_catalog import (
    get_source_profile,
    list_source_profiles,
    load_source_catalog,
)
from src.infrastructure.storage.raw_store import JsonlRawRecordStore

ConnectorFactory = Callable[[], SourceConnector]
StoreFactory = Callable[[Path | None], RawRecordStore]
MAX_HTTP_ATTEMPTS_LIMIT = 5
ALLOWED_SORT_VALUES = tuple(sorted(ALLOWED_OPENFDA_SORTS))

DEFAULT_CONNECTORS: dict[str, ConnectorFactory] = {
    "openfda_drug_label": OpenFDADrugLabelConnector,
}


def _build_default_connector(
    source_id: str,
    http_max_attempts: int | None,
) -> SourceConnector:
    if source_id == "openfda_drug_label" and http_max_attempts is not None:
        return OpenFDADrugLabelConnector(
            http_client=HttpJsonClient(retry_policy=RetryPolicy(max_attempts=http_max_attempts))
        )
    return DEFAULT_CONNECTORS[source_id]()


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python -m src.interfaces.cli",
        description="HealthBeauty M01-M02 source governance and sample ingestion CLI.",
    )
    subparsers = parser.add_subparsers(dest="command", required=True)

    sources_parser = subparsers.add_parser("sources", help="Inspect M01 source catalog.")
    sources_sub = sources_parser.add_subparsers(dest="sources_command", required=True)

    list_parser = sources_sub.add_parser("list", help="List configured data sources.")
    list_parser.add_argument("--catalog", type=Path, default=None, help="Path to catalog JSON.")

    show_parser = sources_sub.add_parser("show", help="Show one source profile.")
    show_parser.add_argument("source_id", help="Source identifier in M01 catalog.")
    show_parser.add_argument("--catalog", type=Path, default=None, help="Path to catalog JSON.")

    ingest_parser = subparsers.add_parser("ingest", help="Run sample raw ingestion.")
    ingest_parser.add_argument("--source", required=True, help="Approved source_id to ingest.")
    ingest_parser.add_argument(
        "--limit",
        type=int,
        default=DEFAULT_SAMPLE_LIMIT,
        help=f"Maximum records to fetch (1-{MAX_SAMPLE_LIMIT}, default {DEFAULT_SAMPLE_LIMIT}).",
    )
    ingest_parser.add_argument(
        "--page-size",
        type=int,
        default=DEFAULT_SAMPLE_LIMIT,
        help="Records requested per API page.",
    )
    ingest_parser.add_argument("--search", default=None, help="Optional source search filter.")
    ingest_parser.add_argument(
        "--sort",
        default=None,
        help=f"Optional sort field ({', '.join(ALLOWED_SORT_VALUES)}).",
    )
    ingest_parser.add_argument(
        "--http-max-attempts",
        type=int,
        default=None,
        help=f"Override HTTP client max attempts (1-{MAX_HTTP_ATTEMPTS_LIMIT}, default 3).",
    )
    ingest_parser.add_argument("--skip", type=int, default=0, help="Initial record offset.")
    ingest_parser.add_argument(
        "--output-dir",
        type=Path,
        default=None,
        help="Override raw storage root directory (default: data/raw).",
    )
    ingest_parser.add_argument("--catalog", type=Path, default=None, help="Path to catalog JSON.")
    return parser


def _write_json(stream: TextIO, payload: object) -> None:
    stream.write(json.dumps(payload, ensure_ascii=False, indent=2) + "\n")


def main(
    argv: Sequence[str] | None = None,
    *,
    stdout: TextIO | None = None,
    stderr: TextIO | None = None,
    connector_factories: Mapping[str, ConnectorFactory] | None = None,
    store_factory: StoreFactory | None = None,
) -> int:
    """Run CLI command for M01 source inspection or M02 sample ingestion."""
    out = stdout or sys.stdout
    err = stderr or sys.stderr
    factories = DEFAULT_CONNECTORS if connector_factories is None else connector_factories
    make_store = store_factory or (lambda root: JsonlRawRecordStore(raw_root=root))

    parser = _build_parser()
    try:
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            args = parser.parse_args(list(argv) if argv is not None else None)
    except SystemExit as exc:
        return int(exc.code) if isinstance(exc.code, int) else 2

    try:
        if args.command == "sources":
            if args.sources_command == "list":
                profiles_list = [asdict(p) for p in list_source_profiles(args.catalog)]
                _write_json(out, profiles_list)
                return 0
            profile = get_source_profile(args.source_id, args.catalog)
            _write_json(out, asdict(profile))
            return 0

        if args.limit < 1 or args.limit > MAX_SAMPLE_LIMIT:
            err.write(f"--limit must be between 1 and {MAX_SAMPLE_LIMIT}, got {args.limit}\n")
            return 2
        if args.http_max_attempts is not None and not (
            1 <= args.http_max_attempts <= MAX_HTTP_ATTEMPTS_LIMIT
        ):
            err.write(
                f"--http-max-attempts must be between 1 and {MAX_HTTP_ATTEMPTS_LIMIT}, "
                f"got {args.http_max_attempts}\n"
            )
            return 2
        if args.sort is not None and args.sort not in ALLOWED_SORT_VALUES:
            err.write(
                f"--sort must be one of: {', '.join(ALLOWED_SORT_VALUES)}; got {args.sort!r}\n"
            )
            return 2

        profiles = load_source_catalog(args.catalog)
        require_approved_source(profiles, args.source)
        if args.source not in factories:
            err.write(f"No connector registered for source '{args.source}'\n")
            return 1

        spec = IngestionSpec(
            source_id=args.source,
            max_records=args.limit,
            page_size=min(args.page_size, args.limit),
            search_query=args.search,
            skip_start=args.skip,
            sort=args.sort,
        )
        connector = (
            _build_default_connector(args.source, args.http_max_attempts)
            if connector_factories is None
            else factories[args.source]()
        )
        report = ingest_source(
            spec,
            profiles,
            connector,
            make_store(args.output_dir),
        )
        _write_json(out, asdict(report))
        return 0
    except (SourceGovernanceError, IngestionError, ValueError) as exc:
        err.write(f"{exc}\n")
        return 1


if __name__ == "__main__":
    sys.exit(main())
