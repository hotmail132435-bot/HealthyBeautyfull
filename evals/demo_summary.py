import argparse
import contextlib
import json
import os
import re
import subprocess
import sys
from collections.abc import Callable, Mapping, Sequence
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, TextIO

from evals.data_quality import (
    DEFAULT_DB_PATH,
    DEFAULT_FIXTURE_RAW_PATH,
    DEFAULT_GOLDEN_SET_PATH,
    DEFAULT_RUN_RESULTS_PATH,
    DuckDBWarehouseReader,
    WarehouseReader,
    evaluate_data_quality,
    report_to_dict,
)

SCHEMA_VERSION = 1

KNOWN_FIXTURE_WARN_CHECKS: frozenset[str] = frozenset(
    {
        "jsonl_reconciliation",
        "missing_openfda_rate",
        "missing_warnings_rate",
        "unparsed_effective_date_rate",
        "dbt_test_results",
    }
)

KNOWN_FIXTURE_DBT_WARN_TESTS: frozenset[str] = frozenset(
    {
        "warn_malformed_raw_json_lines",
        "warn_unparsed_effective_time",
    }
)

VALID_OVERALL_STATUSES: frozenset[str] = frozenset({"PASS", "WARN", "FAIL"})
VALID_CHECK_STATUSES: frozenset[str] = frozenset({"PASS", "WARN", "FAIL", "SKIP"})

_SAFE_TOKEN_RE = re.compile(r"^[A-Za-z0-9._-]+$")
_SHORT_HEX_RE = re.compile(r"^[0-9a-f]{7,40}$")

_RAW_SUMMARY_KEYS = (
    "raw_nonempty_lines",
    "raw_valid_json_lines",
    "raw_malformed_json_lines",
    "raw_distinct_set_id_count",
)
_WAREHOUSE_METRIC_KEYS = (
    "stg_row_count",
    "stg_distinct_set_id_count",
    "mart_row_count",
    "missing_openfda_count",
    "missing_warnings_count",
    "unparsed_effective_date_count",
)
_DBT_INT_KEYS = (
    "total_tests",
    "passed",
    "warned",
    "failed",
    "errored",
    "skipped",
    "not_executed",
)

FIXTURE_INTENTIONAL_WARN_NOTE = (
    "Fixture dataset intentionally includes malformed JSON and missing-field rows "
    "to verify pipeline checks."
)
SAMPLE_DISCLAIMER = (
    "Sample offline fixture derived from openFDA drug labels; "
    "for pipeline demonstration only, not medical advice."
)


def _require_mapping(value: Any, name: str) -> Mapping[str, Any]:
    if not isinstance(value, Mapping):
        raise ValueError(f"Expected object for {name}")
    return value


def _require_nonneg_int(mapping: Mapping[str, Any], key: str, section: str) -> int:
    value = mapping.get(key)
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        raise ValueError(f"Expected non-negative integer for {section}.{key}")
    return value


def _require_nonempty_str(mapping: Mapping[str, Any], key: str, section: str) -> str:
    value = mapping.get(key)
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"Expected non-empty string for {section}.{key}")
    return value.strip()


def _require_safe_token(value: Any, label: str) -> str:
    if not isinstance(value, str) or not _SAFE_TOKEN_RE.fullmatch(value.strip()):
        raise ValueError(f"Expected safe identifier for {label}")
    return value.strip()


def _normalize_commit_sha(commit_sha: str | None) -> str:
    if commit_sha is not None:
        cleaned = commit_sha.strip().lower()
        if cleaned == "unknown":
            return "unknown"
        if not _SHORT_HEX_RE.fullmatch(cleaned):
            raise ValueError(f"Invalid commit SHA: {commit_sha!r}")
        return cleaned[:7]

    env_sha = os.environ.get("GITHUB_SHA", "").strip().lower()
    if _SHORT_HEX_RE.fullmatch(env_sha):
        return env_sha[:7]

    try:
        proc = subprocess.run(
            ["git", "rev-parse", "--short=7", "HEAD"],
            capture_output=True,
            text=True,
            check=True,
            timeout=5,
        )
        candidate = proc.stdout.strip().lower()
        if _SHORT_HEX_RE.fullmatch(candidate):
            return candidate[:7]
    except (OSError, subprocess.SubprocessError):
        pass

    return "unknown"


def _normalize_generated_at(generated_at: str | None) -> str:
    if generated_at is None:
        return datetime.now(UTC).replace(microsecond=0).strftime("%Y-%m-%dT%H:%M:%SZ")

    raw = generated_at.strip()
    if not raw:
        raise ValueError("generated_at must be non-empty")
    iso_input = f"{raw[:-1]}+00:00" if raw.endswith("Z") else raw
    try:
        parsed = datetime.fromisoformat(iso_input)
    except ValueError as exc:
        raise ValueError(f"Invalid ISO-8601 generated_at: {generated_at!r}") from exc
    if parsed.tzinfo is None:
        raise ValueError("generated_at must include a timezone offset or Z")
    return parsed.astimezone(UTC).replace(microsecond=0).strftime("%Y-%m-%dT%H:%M:%SZ")


def _build_warning_summary(
    *,
    overall_status: str,
    checks: list[dict[str, str]],
    warn_tests: list[str],
    dbt_warned_count: int,
) -> dict[str, Any]:
    warn_checks = [check for check in checks if check["status"] == "WARN"]
    unexpected: list[str] = []

    for check in warn_checks:
        check_id = check["check_id"]
        if check_id not in KNOWN_FIXTURE_WARN_CHECKS:
            unexpected.append(check_id)
        elif check_id == "dbt_test_results":
            extra_dbt = [name for name in warn_tests if name not in KNOWN_FIXTURE_DBT_WARN_TESTS]
            if extra_dbt:
                unexpected.append(f"dbt_test_results ({', '.join(extra_dbt)})")
            elif dbt_warned_count == 0:
                unexpected.append("dbt_test_results")

    deduped = list(dict.fromkeys(unexpected))
    if deduped:
        joined = ", ".join(deduped)
        return {
            "kind": "unexpected_warning",
            "unexpected_checks": deduped,
            "note": f"Fixture run reported an unexpected warning in check(s): {joined}.",
        }
    if overall_status == "WARN" or warn_checks:
        return {
            "kind": "expected_fixture_warnings",
            "unexpected_checks": [],
            "note": FIXTURE_INTENTIONAL_WARN_NOTE,
        }
    return {
        "kind": "none",
        "unexpected_checks": [],
        "note": "",
    }


def build_demo_summary(
    eval_report: Mapping[str, Any],
    *,
    commit_sha: str | None = None,
    generated_at: str | None = None,
) -> dict[str, Any]:
    """Build an allowlisted public demo summary from an eval report."""
    report = _require_mapping(eval_report, "eval_report")
    dataset_label = _require_safe_token(report.get("dataset_label"), "dataset_label")
    overall_status = _require_nonempty_str(report, "overall_status", "eval_report")
    if overall_status not in VALID_OVERALL_STATUSES:
        raise ValueError(f"Unsupported overall_status: {overall_status!r}")

    raw_src = _require_mapping(report.get("raw_summary"), "raw_summary")
    raw_summary = {
        key: _require_nonneg_int(raw_src, key, "raw_summary") for key in _RAW_SUMMARY_KEYS
    }

    wh_src = _require_mapping(report.get("warehouse_metrics"), "warehouse_metrics")
    warehouse_metrics = {
        key: _require_nonneg_int(wh_src, key, "warehouse_metrics")
        for key in _WAREHOUSE_METRIC_KEYS
    }

    dbt_src = _require_mapping(report.get("dbt_run_summary"), "dbt_run_summary")
    dbt_found = dbt_src.get("found")
    if not isinstance(dbt_found, bool):
        raise ValueError("Expected boolean for dbt_run_summary.found")
    raw_warn_tests = dbt_src.get("warn_tests")
    if not isinstance(raw_warn_tests, (list, tuple)):
        raise ValueError("Expected sequence for dbt_run_summary.warn_tests")
    warn_tests = [
        _require_safe_token(name, f"dbt_run_summary.warn_tests[{idx}]")
        for idx, name in enumerate(raw_warn_tests)
    ]
    dbt_run_summary: dict[str, Any] = {
        "found": dbt_found,
        **{key: _require_nonneg_int(dbt_src, key, "dbt_run_summary") for key in _DBT_INT_KEYS},
        "warn_tests": warn_tests,
    }

    raw_checks = report.get("checks")
    if not isinstance(raw_checks, (list, tuple)):
        raise ValueError("Expected sequence for eval_report.checks")

    checks: list[dict[str, str]] = []
    golden_set = {"passed_cases": 0, "total_cases": 0}
    for idx, entry in enumerate(raw_checks):
        item = _require_mapping(entry, f"checks[{idx}]")
        check_id = _require_safe_token(item.get("check_id"), f"checks[{idx}].check_id")
        category = _require_safe_token(item.get("category"), f"checks[{idx}].category")
        status = _require_nonempty_str(item, "status", f"checks[{idx}]")
        if status not in VALID_CHECK_STATUSES:
            raise ValueError(f"Unsupported check status at checks[{idx}]: {status!r}")
        message = _require_nonempty_str(item, "message", f"checks[{idx}]")
        checks.append(
            {
                "check_id": check_id,
                "category": category,
                "status": status,
                "message": message,
            }
        )
        if check_id == "golden_set_cases" and isinstance(item.get("details"), Mapping):
            details = item["details"]
            golden_set = {
                "passed_cases": _require_nonneg_int(details, "passed_cases", "golden_set.details"),
                "total_cases": _require_nonneg_int(details, "total_cases", "golden_set.details"),
            }

    warning_summary = _build_warning_summary(
        overall_status=overall_status,
        checks=checks,
        warn_tests=warn_tests,
        dbt_warned_count=dbt_run_summary["warned"],
    )

    return {
        "schema_version": SCHEMA_VERSION,
        "dataset_label": dataset_label,
        "overall_status": overall_status,
        "generated_at": _normalize_generated_at(generated_at),
        "commit_sha": _normalize_commit_sha(commit_sha),
        "raw_summary": raw_summary,
        "warehouse_metrics": warehouse_metrics,
        "dbt_run_summary": dbt_run_summary,
        "golden_set": golden_set,
        "checks": checks,
        "warning_summary": warning_summary,
        "disclaimer": SAMPLE_DISCLAIMER,
    }


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python -m evals.demo_summary",
        description="Export allowlisted pipeline summary JSON for the public read-only demo.",
    )
    parser.add_argument(
        "--eval-json",
        type=Path,
        default=None,
        help="Optional existing JSON output from evals.data_quality --format json.",
    )
    parser.add_argument(
        "--db-path",
        type=Path,
        default=DEFAULT_DB_PATH,
        help=f"DuckDB path when running fixture eval directly (default: {DEFAULT_DB_PATH}).",
    )
    parser.add_argument(
        "--run-results",
        type=Path,
        default=DEFAULT_RUN_RESULTS_PATH,
        help=f"dbt run_results.json path (default: {DEFAULT_RUN_RESULTS_PATH}).",
    )
    parser.add_argument(
        "--out",
        type=Path,
        default=None,
        help="Output path for sanitized pipeline-summary.json (stdout when omitted).",
    )
    parser.add_argument(
        "--commit-sha",
        default=None,
        help="Commit SHA to record as 7-char short SHA (defaults to GITHUB_SHA or git HEAD).",
    )
    parser.add_argument(
        "--generated-at",
        default=None,
        help="Optional UTC ISO-8601 timestamp override.",
    )
    return parser


def main(
    argv: Sequence[str] | None = None,
    *,
    stdout: TextIO | None = None,
    stderr: TextIO | None = None,
    reader_factory: Callable[[Path], WarehouseReader] | None = None,
) -> int:
    """CLI entry point for exporting sanitized demo pipeline summary JSON."""
    out = stdout or sys.stdout
    err = stderr or sys.stderr
    make_reader = reader_factory or DuckDBWarehouseReader

    parser = _build_parser()
    try:
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            args = parser.parse_args(list(argv) if argv is not None else None)
    except SystemExit as exc:
        return int(exc.code) if isinstance(exc.code, int) else 2

    direct_exit_code = 0
    try:
        if args.eval_json is not None:
            raw_text = args.eval_json.read_text(encoding="utf-8")
            eval_report = json.loads(raw_text)
        else:
            report = evaluate_data_quality(
                raw_path=DEFAULT_FIXTURE_RAW_PATH,
                reader=make_reader(args.db_path),
                run_results_path=args.run_results,
                golden_set_path=DEFAULT_GOLDEN_SET_PATH,
                check_freshness=False,
                dataset_label="fixture",
                strict=True,
            )
            direct_exit_code = report.exit_code
            eval_report = report_to_dict(report)

        summary = build_demo_summary(
            eval_report,
            commit_sha=args.commit_sha,
            generated_at=args.generated_at,
        )
    except (OSError, json.JSONDecodeError, ValueError, RuntimeError) as exc:
        err.write(f"{exc}\n")
        return 1

    rendered = json.dumps(summary, ensure_ascii=True, indent=2) + "\n"
    if args.out is not None:
        args.out.parent.mkdir(parents=True, exist_ok=True)
        args.out.write_text(rendered, encoding="utf-8")
    else:
        out.write(rendered)
    if direct_exit_code != 0:
        err.write(
            f"Data quality evaluation returned overall_status={summary['overall_status']} "
            f"(exit {direct_exit_code})\n"
        )
        return direct_exit_code
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
