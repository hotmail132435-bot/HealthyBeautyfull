import argparse
import contextlib
import json
import sys
from collections.abc import Sequence
from dataclasses import asdict
from pathlib import Path
from typing import TextIO

from src.application.ingest_source import ingest_source
from src.application.orchestrate_pipeline import (
    load_config_from_env,
    run_pipeline_once,
)
from src.domain.ingestion import (
    HttpClientError,
    IngestionError,
    IngestionSpec,
)
from src.domain.source_governance import SourceGovernanceError
from src.infrastructure.connectors.openfda import OpenFDADrugLabelConnector
from src.infrastructure.http_client import HttpJsonClient, RetryPolicy
from src.infrastructure.source_catalog import load_source_catalog
from src.infrastructure.storage.raw_store import JsonlRawRecordStore


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python -m src.interfaces.orchestrator",
        description="HealthBeauty M07 pipeline orchestrator.",
    )
    subparsers = parser.add_subparsers(dest="command", required=True)

    run_once = subparsers.add_parser("run-once", help="Run ingest -> dbt build -> evals once.")
    run_once.add_argument(
        "--fixture",
        action="store_true",
        help="Run offline dbt build and evals on fixture without openFDA API calls.",
    )
    run_once.add_argument("--limit", type=int, default=None, help="Sample limit (1-500).")
    run_once.add_argument("--sort", default=None, help="Sort order for live openFDA ingest.")
    run_once.add_argument("--max-retries", type=int, default=None, help="Max step retries (>= 0).")
    run_once.add_argument(
        "--backoff-seconds",
        type=float,
        default=None,
        help="Initial retry backoff in seconds (>= 0).",
    )
    run_once.add_argument("--raw-root", type=Path, default=None, help="Raw storage root.")
    run_once.add_argument("--db-path", type=Path, default=None, help="DuckDB path.")
    run_once.add_argument("--ops-dir", type=Path, default=None, help="Logs/alerts/evals root.")
    run_once.add_argument("--lock-path", type=Path, default=None, help="Run lock file path.")

    ingest_step = subparsers.add_parser(
        "_ingest-step",
        help="Internal structured ingest step invoked by run-once.",
    )
    ingest_step.add_argument("--source", required=True)
    ingest_step.add_argument("--limit", type=int, default=100)
    ingest_step.add_argument("--sort", default="effective_time:desc")
    ingest_step.add_argument("--http-max-attempts", type=int, default=1)
    ingest_step.add_argument("--output-dir", type=Path, required=True)
    return parser


def _run_ingest_step(args: argparse.Namespace, stdout: TextIO) -> int:
    try:
        profiles = load_source_catalog()
        client = HttpJsonClient(retry_policy=RetryPolicy(max_attempts=args.http_max_attempts))
        connector = OpenFDADrugLabelConnector(http_client=client)
        store = JsonlRawRecordStore(raw_root=args.output_dir)
        spec = IngestionSpec(
            source_id=args.source,
            max_records=args.limit,
            page_size=min(100, args.limit),
            sort=args.sort,
        )
        report = ingest_source(spec, profiles, connector, store)
        stdout.write(json.dumps({"ok": True, "report": asdict(report)}, ensure_ascii=False) + "\n")
        return 0
    except HttpClientError as error:
        retryable = (
            error.status_code is None
            or error.status_code in RetryPolicy().retryable_status_codes
        )
        stdout.write(
            json.dumps(
                {
                    "ok": False,
                    "error_type": type(error).__name__,
                    "status_code": error.status_code,
                    "retry_after_seconds": error.retry_after_seconds,
                    "retryable": retryable,
                    "message": str(error),
                },
                ensure_ascii=False,
            )
            + "\n"
        )
        return 1
    except (SourceGovernanceError, IngestionError, ValueError, OSError) as error:
        stdout.write(
            json.dumps(
                {
                    "ok": False,
                    "error_type": type(error).__name__,
                    "status_code": None,
                    "retry_after_seconds": None,
                    "retryable": False,
                    "message": str(error),
                },
                ensure_ascii=False,
            )
            + "\n"
        )
        return 1


def main(
    argv: Sequence[str] | None = None,
    *,
    stdout: TextIO | None = None,
    stderr: TextIO | None = None,
) -> int:
    """CLI entry point for M07 orchestration commands."""
    out = sys.stdout if stdout is None else stdout
    err = sys.stderr if stderr is None else stderr
    parser = _build_parser()
    try:
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            args = parser.parse_args(list(argv) if argv is not None else None)
    except SystemExit as exc:
        return int(exc.code) if isinstance(exc.code, int) else 2

    if args.command == "_ingest-step":
        return _run_ingest_step(args, out)

    try:
        config = load_config_from_env(
            mode="fixture" if args.fixture else None,
            limit=args.limit,
            sort=args.sort,
            max_retries=args.max_retries,
            backoff_seconds=args.backoff_seconds,
            raw_root=args.raw_root,
            db_path=args.db_path,
            ops_dir=args.ops_dir,
            lock_path=args.lock_path,
        )
    except ValueError as error:
        err.write(f"Configuration error: {error}\n")
        return 2

    summary = run_pipeline_once(config, out_stream=out, err_stream=err)
    return summary.exit_code


if __name__ == "__main__":
    sys.exit(main())
