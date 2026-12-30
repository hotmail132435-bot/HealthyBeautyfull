import argparse
import contextlib
import json
import sys
from collections.abc import Callable, Sequence
from dataclasses import asdict, dataclass
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Any, Protocol, TextIO

DEFAULT_RAW_PATH = Path("data/raw/openfda_drug_label/records.jsonl")
DEFAULT_DB_PATH = Path("data/warehouse/healthbeauty.duckdb")
DEFAULT_RUN_RESULTS_PATH = Path("dbt/target/run_results.json")
DEFAULT_FIXTURE_RAW_PATH = Path("tests/fixtures/openfda_dbt_sample.jsonl")
DEFAULT_GOLDEN_SET_PATH = Path("evals/golden-set/openfda_drug_labels_expected.json")
DEFAULT_MAX_AGE_DAYS = 30

MART_GOLDEN_COLUMNS = (
    "set_id",
    "latest_record_key",
    "latest_version",
    "latest_version_num",
    "label_version_count",
    "effective_date",
    "brand_name",
    "manufacturer_name",
    "product_type",
    "route",
    "substance_count",
    "active_ingredient_section_count",
    "has_openfda_metadata",
    "has_warnings",
)


@dataclass(frozen=True)
class JsonlSummary:
    raw_nonempty_lines: int
    raw_valid_json_lines: int
    raw_malformed_json_lines: int
    raw_distinct_set_id_count: int


@dataclass(frozen=True)
class WarehouseMetrics:
    stg_row_count: int
    stg_distinct_set_id_count: int
    mart_row_count: int
    missing_openfda_count: int
    missing_warnings_count: int
    unparsed_effective_date_count: int
    latest_ingest_date: date | None


@dataclass(frozen=True)
class DbtRunSummary:
    found: bool
    dbt_version: str | None
    command: str | None
    generated_at: str | None
    vars_raw_records_path: str | None
    total_tests: int
    passed: int
    warned: int
    failed: int
    errored: int
    skipped: int
    warn_tests: tuple[str, ...]
    failed_tests: tuple[str, ...]
    model_errors: tuple[str, ...]
    parse_error: str | None = None
    not_executed: int = 0


@dataclass(frozen=True)
class EvalCheck:
    check_id: str
    category: str
    status: str
    message: str
    details: dict[str, Any]


@dataclass(frozen=True)
class EvalReport:
    dataset_label: str
    overall_status: str
    exit_code: int
    raw_summary: JsonlSummary
    warehouse_metrics: WarehouseMetrics
    dbt_run_summary: DbtRunSummary
    checks: tuple[EvalCheck, ...]


class WarehouseReader(Protocol):
    def fetch_metrics(self) -> WarehouseMetrics: ...

    def fetch_mart_rows(self, set_ids: Sequence[str]) -> dict[str, dict[str, Any]]: ...


def _coerce_date(value: Any) -> date | None:
    if value is None:
        return None
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    if isinstance(value, str) and value.strip():
        return date.fromisoformat(value.strip()[:10])
    raise ValueError(f"Unsupported date value: {value!r}")


class DuckDBWarehouseReader:
    """Read-only DuckDB metrics and golden-set lookup reader."""

    def __init__(self, db_path: Path) -> None:
        self.db_path = Path(db_path)

    @contextlib.contextmanager
    def _connect(self):
        if not self.db_path.is_file():
            raise FileNotFoundError(f"DuckDB database not found: {self.db_path}")
        import duckdb

        conn = None
        try:
            conn = duckdb.connect(str(self.db_path), read_only=True)
            yield conn
        except duckdb.Error as exc:
            raise RuntimeError(f"DuckDB read error ({self.db_path}): {exc}") from exc
        finally:
            if conn is not None:
                conn.close()

    def fetch_metrics(self) -> WarehouseMetrics:
        with self._connect() as conn:
            stg_row = conn.execute(
                """
                select
                    count(*),
                    count(distinct set_id),
                    coalesce(
                        sum(
                            case
                                when effective_time_raw is not null and effective_date is null
                                then 1
                                else 0
                            end
                        ),
                        0
                    )
                from stg_openfda_drug_labels
                """
            ).fetchone()
            mart_row = conn.execute(
                """
                select
                    count(*),
                    coalesce(sum(case when not has_openfda_metadata then 1 else 0 end), 0),
                    coalesce(sum(case when not has_warnings then 1 else 0 end), 0),
                    max(ingest_date)
                from mart_drug_labels
                """
            ).fetchone()

        return WarehouseMetrics(
            stg_row_count=int(stg_row[0]),
            stg_distinct_set_id_count=int(stg_row[1]),
            mart_row_count=int(mart_row[0]),
            missing_openfda_count=int(mart_row[1]),
            missing_warnings_count=int(mart_row[2]),
            unparsed_effective_date_count=int(stg_row[2]),
            latest_ingest_date=_coerce_date(mart_row[3]),
        )

    def fetch_mart_rows(self, set_ids: Sequence[str]) -> dict[str, dict[str, Any]]:
        unique_ids = list(dict.fromkeys(set_ids))
        if not unique_ids:
            return {}
        placeholders = ", ".join("?" for _ in unique_ids)
        columns_sql = ", ".join(MART_GOLDEN_COLUMNS)
        with self._connect() as conn:
            rows = conn.execute(
                f"select {columns_sql} from mart_drug_labels where set_id in ({placeholders})",
                unique_ids,
            ).fetchall()

        result: dict[str, dict[str, Any]] = {}
        for row in rows:
            mapped = dict(zip(MART_GOLDEN_COLUMNS, row, strict=True))
            mapped["effective_date"] = _coerce_date(mapped.get("effective_date"))
            result[str(mapped["set_id"])] = mapped
        return result


def _extract_set_id(record: dict[str, Any]) -> str | None:
    identity = record.get("identity")
    if isinstance(identity, dict):
        raw = identity.get("set_id")
        if isinstance(raw, str) and raw.strip():
            return raw.strip()
    payload = record.get("payload")
    if isinstance(payload, dict):
        raw = payload.get("set_id")
        if isinstance(raw, str) and raw.strip():
            return raw.strip()
    return None


def summarize_jsonl(raw_path: Path) -> JsonlSummary:
    """Count non-empty, valid, malformed lines and distinct set_ids from raw JSONL."""
    if not raw_path.is_file():
        raise FileNotFoundError(f"Raw JSONL file not found: {raw_path}")

    nonempty = 0
    valid = 0
    malformed = 0
    set_ids: set[str] = set()

    with raw_path.open("r", encoding="utf-8") as handle:
        for line in handle:
            stripped = line.strip()
            if not stripped:
                continue
            nonempty += 1
            try:
                parsed = json.loads(stripped)
            except json.JSONDecodeError:
                malformed += 1
                continue
            if not isinstance(parsed, dict):
                malformed += 1
                continue
            valid += 1
            set_id = _extract_set_id(parsed)
            if set_id is not None:
                set_ids.add(set_id)

    return JsonlSummary(
        raw_nonempty_lines=nonempty,
        raw_valid_json_lines=valid,
        raw_malformed_json_lines=malformed,
        raw_distinct_set_id_count=len(set_ids),
    )


def _short_dbt_node_name(unique_id: str) -> str:
    parts = unique_id.split(".")
    if len(parts) >= 3:
        return parts[2]
    return unique_id


def summarize_dbt_run_results(run_results_path: Path) -> DbtRunSummary:
    """Summarize dbt test and model execution statuses from dbt run_results.json."""
    if not run_results_path.is_file():
        return DbtRunSummary(
            found=False,
            dbt_version=None,
            command=None,
            generated_at=None,
            vars_raw_records_path=None,
            total_tests=0,
            passed=0,
            warned=0,
            failed=0,
            errored=0,
            skipped=0,
            warn_tests=(),
            failed_tests=(),
            model_errors=(),
            parse_error=None,
        )

    try:
        data = json.loads(run_results_path.read_text(encoding="utf-8"))
        if not isinstance(data, dict) or not isinstance(data.get("results"), list):
            raise ValueError("expected JSON object with 'results' list")
    except (OSError, json.JSONDecodeError, ValueError) as exc:
        return DbtRunSummary(
            found=True,
            dbt_version=None,
            command=None,
            generated_at=None,
            vars_raw_records_path=None,
            total_tests=0,
            passed=0,
            warned=0,
            failed=0,
            errored=0,
            skipped=0,
            warn_tests=(),
            failed_tests=(),
            model_errors=(),
            parse_error=str(exc),
        )

    metadata = data.get("metadata") if isinstance(data.get("metadata"), dict) else {}
    args = data.get("args") if isinstance(data.get("args"), dict) else {}
    vars_dict = args.get("vars") if isinstance(args.get("vars"), dict) else {}
    vars_raw = vars_dict.get("raw_records_path")

    passed = warned = failed = errored = skipped = not_executed = total_tests = 0
    warn_tests: list[str] = []
    failed_tests: list[str] = []
    model_errors: list[str] = []

    for item in data["results"]:
        if not isinstance(item, dict):
            continue
        uid = str(item.get("unique_id", ""))
        status = str(item.get("status", "")).lower()
        name = _short_dbt_node_name(uid)
        if uid.startswith("test."):
            total_tests += 1
            if status == "pass":
                passed += 1
            elif status == "warn":
                warned += 1
                warn_tests.append(name)
            elif status == "fail":
                failed += 1
                failed_tests.append(name)
            elif status == "error":
                errored += 1
                failed_tests.append(name)
            elif status == "skipped":
                skipped += 1
            else:
                not_executed += 1
        elif uid.startswith("model.") and status in {"fail", "error"}:
            model_errors.append(name)

    return DbtRunSummary(
        found=True,
        dbt_version=str(metadata["dbt_version"]) if metadata.get("dbt_version") else None,
        command=str(args["which"]) if args.get("which") else None,
        generated_at=str(metadata["generated_at"]) if metadata.get("generated_at") else None,
        vars_raw_records_path=str(vars_raw) if isinstance(vars_raw, str) else None,
        total_tests=total_tests,
        passed=passed,
        warned=warned,
        failed=failed,
        errored=errored,
        skipped=skipped,
        warn_tests=tuple(warn_tests),
        failed_tests=tuple(failed_tests),
        model_errors=tuple(model_errors),
        not_executed=not_executed,
    )


def _rate_check(
    check_id: str,
    label: str,
    count: int,
    denominator: int,
) -> EvalCheck:
    rate = (count / denominator) if denominator > 0 else 0.0
    status = "WARN" if count > 0 else "PASS"
    pct = rate * 100.0
    return EvalCheck(
        check_id=check_id,
        category="completeness",
        status=status,
        message=f"{label}: {count}/{denominator} ({pct:.1f}%)",
        details={"count": count, "denominator": denominator, "rate": round(rate, 6)},
    )


def _check_reconciliation(raw: JsonlSummary, wh: WarehouseMetrics) -> EvalCheck:
    issues: list[str] = []
    if wh.mart_row_count == 0:
        issues.append("mart_drug_labels is empty (0 rows)")
    if wh.stg_row_count != raw.raw_valid_json_lines:
        issues.append(
            f"staging count {wh.stg_row_count} != valid JSON lines {raw.raw_valid_json_lines}"
        )
    if wh.mart_row_count != wh.stg_distinct_set_id_count:
        issues.append(
            f"mart count {wh.mart_row_count} != staging distinct set_ids "
            f"{wh.stg_distinct_set_id_count}"
        )
    if wh.mart_row_count != raw.raw_distinct_set_id_count:
        issues.append(
            f"mart count {wh.mart_row_count} != raw distinct set_ids "
            f"{raw.raw_distinct_set_id_count}"
        )

    if issues:
        status = "FAIL"
        message = "; ".join(issues)
    elif raw.raw_malformed_json_lines > 0:
        status = "WARN"
        message = (
            f"Counts match (stg={wh.stg_row_count}, mart={wh.mart_row_count}); "
            f"{raw.raw_malformed_json_lines} malformed JSON line(s) skipped"
        )
    else:
        status = "PASS"
        message = (
            f"Exact match across JSONL, staging ({wh.stg_row_count}) "
            f"and mart ({wh.mart_row_count})"
        )

    return EvalCheck(
        check_id="jsonl_reconciliation",
        category="reconciliation",
        status=status,
        message=message,
        details={
            "raw_nonempty_lines": raw.raw_nonempty_lines,
            "raw_valid_json_lines": raw.raw_valid_json_lines,
            "raw_malformed_json_lines": raw.raw_malformed_json_lines,
            "raw_distinct_set_id_count": raw.raw_distinct_set_id_count,
            "stg_row_count": wh.stg_row_count,
            "stg_distinct_set_id_count": wh.stg_distinct_set_id_count,
            "mart_row_count": wh.mart_row_count,
        },
    )


def _check_freshness(
    wh: WarehouseMetrics,
    *,
    check_freshness: bool,
    max_age_days: int,
    reference_date: date,
) -> EvalCheck:
    latest_str = wh.latest_ingest_date.isoformat() if wh.latest_ingest_date else None
    if not check_freshness:
        return EvalCheck(
            check_id="freshness_ingest_date",
            category="freshness",
            status="SKIP",
            message=f"Freshness check disabled for fixture (latest_ingest_date={latest_str})",
            details={"latest_ingest_date": latest_str, "age_days": None, "max_age_days": None},
        )
    if wh.latest_ingest_date is None:
        return EvalCheck(
            check_id="freshness_ingest_date",
            category="freshness",
            status="WARN",
            message="latest_ingest_date is NULL in mart_drug_labels",
            details={"latest_ingest_date": None, "age_days": None, "max_age_days": max_age_days},
        )

    age_days = (reference_date - wh.latest_ingest_date).days
    status = "WARN" if age_days > max_age_days else "PASS"
    message = (
        f"latest_ingest_date={latest_str} (age={age_days}d, warn_after={max_age_days}d)"
    )
    return EvalCheck(
        check_id="freshness_ingest_date",
        category="freshness",
        status=status,
        message=message,
        details={
            "latest_ingest_date": latest_str,
            "age_days": age_days,
            "max_age_days": max_age_days,
        },
    )


def _normalize_expected_value(field: str, value: Any) -> Any:
    if field == "effective_date":
        return _coerce_date(value)
    return value


def _check_golden_set(
    golden_set_path: Path,
    raw: JsonlSummary,
    wh: WarehouseMetrics,
    reader: WarehouseReader,
) -> EvalCheck:
    doc = json.loads(golden_set_path.read_text(encoding="utf-8"))
    dataset_exp = doc.get("dataset_expectations", {})
    cases = doc.get("cases", [])

    mismatches: list[dict[str, Any]] = []
    actual_counts = {
        "raw_nonempty_lines": raw.raw_nonempty_lines,
        "raw_valid_json_lines": raw.raw_valid_json_lines,
        "raw_malformed_json_lines": raw.raw_malformed_json_lines,
        "stg_row_count": wh.stg_row_count,
        "mart_row_count": wh.mart_row_count,
    }
    for key, actual_val in actual_counts.items():
        if key in dataset_exp and dataset_exp[key] != actual_val:
            mismatches.append(
                {
                    "scope": "dataset",
                    "field": key,
                    "expected": dataset_exp[key],
                    "actual": actual_val,
                }
            )

    supported_columns = set(MART_GOLDEN_COLUMNS)
    for case in cases:
        unknown_fields = sorted(set(case["expected"]) - supported_columns)
        if unknown_fields:
            raise ValueError(
                f"Unsupported golden-set field(s) for {case['set_id']}: "
                f"{', '.join(unknown_fields)}"
            )

    set_ids = [case["set_id"] for case in cases]
    mart_rows = reader.fetch_mart_rows(set_ids)
    passed_cases = 0
    for case in cases:
        sid = case["set_id"]
        row = mart_rows.get(sid)
        if row is None:
            mismatches.append(
                {"set_id": sid, "field": "row", "expected": "present", "actual": None}
            )
            continue
        case_ok = True
        for field, expected_raw in case["expected"].items():
            expected_val = _normalize_expected_value(field, expected_raw)
            actual_val = _normalize_expected_value(field, row.get(field))
            if (
                actual_val != expected_val
                or isinstance(actual_val, bool) != isinstance(expected_val, bool)
            ):
                case_ok = False
                mismatches.append(
                    {
                        "set_id": sid,
                        "field": field,
                        "expected": expected_raw,
                        "actual": (
                            actual_val.isoformat() if isinstance(actual_val, date) else actual_val
                        ),
                    }
                )
        if case_ok:
            passed_cases += 1

    status = "FAIL" if mismatches else "PASS"
    message = (
        f"Golden set passed {passed_cases}/{len(cases)} case(s)"
        if not mismatches
        else f"Golden set failed ({len(mismatches)} mismatch(es) across {len(cases)} case(s))"
    )
    return EvalCheck(
        check_id="golden_set_cases",
        category="golden_set",
        status=status,
        message=message,
        details={
            "total_cases": len(cases),
            "passed_cases": passed_cases,
            "mismatches": mismatches,
        },
    )


def _check_dbt_run_results(
    dbt_summary: DbtRunSummary,
    raw_path: Path,
    *,
    strict: bool = False,
) -> EvalCheck:
    if not dbt_summary.found:
        return EvalCheck(
            check_id="dbt_test_results",
            category="dbt_tests",
            status="FAIL" if strict else "WARN",
            message="dbt/target/run_results.json not found; run dbt build/test first",
            details={**asdict(dbt_summary), "strict": strict},
        )
    if dbt_summary.parse_error is not None:
        return EvalCheck(
            check_id="dbt_test_results",
            category="dbt_tests",
            status="FAIL",
            message=f"Failed to parse run_results.json: {dbt_summary.parse_error}",
            details={**asdict(dbt_summary), "strict": strict},
        )
    if (
        dbt_summary.model_errors
        or dbt_summary.failed > 0
        or dbt_summary.errored > 0
        or dbt_summary.skipped > 0
    ):
        return EvalCheck(
            check_id="dbt_test_results",
            category="dbt_tests",
            status="FAIL",
            message=(
                f"dbt failures: fail={dbt_summary.failed}, error={dbt_summary.errored}, "
                f"skipped={dbt_summary.skipped}, model_errors={len(dbt_summary.model_errors)}"
            ),
            details={**asdict(dbt_summary), "strict": strict},
        )

    expected_var_path = Path(
        dbt_summary.vars_raw_records_path or DEFAULT_FIXTURE_RAW_PATH
    ).resolve()
    raw_mismatch = expected_var_path != raw_path.resolve()
    executed = (
        dbt_summary.passed
        + dbt_summary.warned
        + dbt_summary.failed
        + dbt_summary.errored
        + dbt_summary.skipped
    )

    if dbt_summary.command == "compile" or dbt_summary.not_executed > 0:
        status = "FAIL" if strict else "WARN"
        if dbt_summary.command == "compile":
            message = (
                "dbt tests not executed: run_results.json is from dbt compile "
                f"(total={dbt_summary.total_tests}, executed={executed}, "
                f"not_executed={dbt_summary.not_executed})"
            )
        else:
            message = (
                f"dbt tests not executed: {dbt_summary.not_executed}/{dbt_summary.total_tests} "
                f"test(s) did not execute (command={dbt_summary.command or 'unknown'}, "
                f"pass={dbt_summary.passed}, warn={dbt_summary.warned})"
            )
    elif dbt_summary.total_tests == 0:
        status = "FAIL" if strict else "WARN"
        message = f"No dbt test results recorded (command={dbt_summary.command})"
    elif raw_mismatch:
        status = "WARN"
        message = (
            f"dbt run_results.json ran for {dbt_summary.vars_raw_records_path or 'default fixture'}"
            f", not {raw_path}; pass={dbt_summary.passed}, warn={dbt_summary.warned}"
        )
    elif dbt_summary.warned > 0:
        status = "WARN"
        message = (
            f"dbt tests: total={dbt_summary.total_tests}, pass={dbt_summary.passed}, "
            f"warn={dbt_summary.warned} ({', '.join(dbt_summary.warn_tests)})"
        )
    else:
        status = "PASS"
        message = (
            f"dbt tests: total={dbt_summary.total_tests}, pass={dbt_summary.passed}, warn=0, fail=0"
        )

    return EvalCheck(
        check_id="dbt_test_results",
        category="dbt_tests",
        status=status,
        message=message,
        details={**asdict(dbt_summary), "raw_path_mismatch": raw_mismatch, "strict": strict},
    )


def evaluate_data_quality(
    *,
    raw_path: Path,
    reader: WarehouseReader,
    run_results_path: Path,
    golden_set_path: Path | None = None,
    check_freshness: bool = True,
    max_age_days: int = DEFAULT_MAX_AGE_DAYS,
    reference_date: date | None = None,
    dataset_label: str | None = None,
    strict: bool = False,
) -> EvalReport:
    """Evaluate JSONL reconciliation, missingness, freshness, golden-set, and dbt results."""
    raw_summary = summarize_jsonl(raw_path)
    warehouse_metrics = reader.fetch_metrics()
    dbt_summary = summarize_dbt_run_results(run_results_path)
    ref_date = reference_date or datetime.now(UTC).date()

    checks: list[EvalCheck] = [
        _check_reconciliation(raw_summary, warehouse_metrics),
        _rate_check(
            "missing_openfda_rate",
            "Missing openfda metadata (mart)",
            warehouse_metrics.missing_openfda_count,
            warehouse_metrics.mart_row_count,
        ),
        _rate_check(
            "missing_warnings_rate",
            "Missing warnings section (mart)",
            warehouse_metrics.missing_warnings_count,
            warehouse_metrics.mart_row_count,
        ),
        _rate_check(
            "unparsed_effective_date_rate",
            "Unparsed effective_time (staging)",
            warehouse_metrics.unparsed_effective_date_count,
            warehouse_metrics.stg_row_count,
        ),
        _check_freshness(
            warehouse_metrics,
            check_freshness=check_freshness,
            max_age_days=max_age_days,
            reference_date=ref_date,
        ),
    ]
    if golden_set_path is not None:
        checks.append(_check_golden_set(golden_set_path, raw_summary, warehouse_metrics, reader))
    checks.append(_check_dbt_run_results(dbt_summary, raw_path, strict=strict))

    statuses = {c.status for c in checks}
    if "FAIL" in statuses:
        overall = "FAIL"
        exit_code = 1
    elif "WARN" in statuses:
        overall = "WARN"
        exit_code = 0
    else:
        overall = "PASS"
        exit_code = 0

    return EvalReport(
        dataset_label=dataset_label or str(raw_path),
        overall_status=overall,
        exit_code=exit_code,
        raw_summary=raw_summary,
        warehouse_metrics=warehouse_metrics,
        dbt_run_summary=dbt_summary,
        checks=tuple(checks),
    )


def report_to_dict(report: EvalReport) -> dict[str, Any]:
    """Convert an EvalReport dataclass into a JSON-serializable dictionary."""
    data = asdict(report)
    latest_date = report.warehouse_metrics.latest_ingest_date
    data["warehouse_metrics"]["latest_ingest_date"] = (
        latest_date.isoformat() if latest_date else None
    )
    return data


def format_text_report(report: EvalReport) -> str:
    """Format an EvalReport as a concise terminal table."""
    lines = [
        f"HealthBeauty Data Quality Eval [{report.dataset_label}] -> {report.overall_status}",
        (
            "Counts: "
            f"raw_nonempty={report.raw_summary.raw_nonempty_lines}, "
            f"raw_valid={report.raw_summary.raw_valid_json_lines}, "
            f"malformed={report.raw_summary.raw_malformed_json_lines}, "
            f"stg={report.warehouse_metrics.stg_row_count}, "
            f"mart={report.warehouse_metrics.mart_row_count}"
        ),
        "Checks:",
    ]
    for check in report.checks:
        lines.append(f"  [{check.status:<4}] {check.check_id}: {check.message}")
    return "\n".join(lines) + "\n"


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python -m evals.data_quality",
        description="Run HealthBeauty M06/M11 data quality and golden-set checks.",
    )
    parser.add_argument(
        "--fixture",
        action="store_true",
        help="Use offline dbt fixture defaults, enable golden-set, and disable freshness check.",
    )
    parser.add_argument(
        "--raw-path",
        type=Path,
        default=None,
        help=f"Source JSONL path (default: {DEFAULT_RAW_PATH}).",
    )
    parser.add_argument(
        "--db-path",
        type=Path,
        default=DEFAULT_DB_PATH,
        help=f"DuckDB database path (default: {DEFAULT_DB_PATH}).",
    )
    parser.add_argument(
        "--run-results",
        type=Path,
        default=DEFAULT_RUN_RESULTS_PATH,
        help=f"dbt run_results.json path (default: {DEFAULT_RUN_RESULTS_PATH}).",
    )
    parser.add_argument(
        "--golden-set",
        type=Path,
        default=None,
        help="Optional golden-set expected JSON path.",
    )
    parser.add_argument(
        "--no-golden-set",
        action="store_true",
        help="Disable golden-set verification even in --fixture mode.",
    )
    parser.add_argument(
        "--max-age-days",
        type=int,
        default=DEFAULT_MAX_AGE_DAYS,
        help=f"Warn if MAX(ingest_date) is older than N days (default: {DEFAULT_MAX_AGE_DAYS}).",
    )
    parser.add_argument(
        "--no-freshness",
        action="store_true",
        help="Disable freshness age check while still displaying MAX(ingest_date).",
    )
    parser.add_argument(
        "--format",
        choices=("text", "json"),
        default="text",
        help="Stdout report format (default: text).",
    )
    parser.add_argument(
        "--out",
        type=Path,
        default=None,
        help="Optional path to save the JSON report.",
    )
    parser.add_argument(
        "--strict",
        action="store_true",
        help=(
            "Fail (exit 1) when dbt tests did not execute "
            "(missing run_results.json, dbt compile, or 0 recorded tests)."
        ),
    )
    return parser


def main(
    argv: Sequence[str] | None = None,
    *,
    stdout: TextIO | None = None,
    stderr: TextIO | None = None,
    reader_factory: Callable[[Path], WarehouseReader] | None = None,
    today_fn: Callable[[], date] | None = None,
) -> int:
    """CLI entry point for HealthBeauty data quality evaluations."""
    out = stdout or sys.stdout
    err = stderr or sys.stderr
    make_reader = reader_factory or DuckDBWarehouseReader
    get_today = today_fn or (lambda: datetime.now(UTC).date())

    parser = _build_parser()
    try:
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            args = parser.parse_args(list(argv) if argv is not None else None)
    except SystemExit as exc:
        return int(exc.code) if isinstance(exc.code, int) else 2

    if args.max_age_days < 0:
        err.write(f"--max-age-days must be non-negative, got {args.max_age_days}\n")
        return 2

    raw_path = args.raw_path or (
        DEFAULT_FIXTURE_RAW_PATH if args.fixture else DEFAULT_RAW_PATH
    )
    golden_set_path = (
        None
        if args.no_golden_set
        else (
            args.golden_set
            if args.golden_set is not None
            else (DEFAULT_GOLDEN_SET_PATH if args.fixture else None)
        )
    )
    check_freshness = False if (args.fixture or args.no_freshness) else True
    dataset_label = "fixture" if args.fixture else str(raw_path)

    try:
        report = evaluate_data_quality(
            raw_path=raw_path,
            reader=make_reader(args.db_path),
            run_results_path=args.run_results,
            golden_set_path=golden_set_path,
            check_freshness=check_freshness,
            max_age_days=args.max_age_days,
            reference_date=get_today(),
            dataset_label=dataset_label,
            strict=args.strict,
        )
    except (OSError, ValueError, RuntimeError) as exc:
        err.write(f"{exc}\n")
        return 1

    payload = report_to_dict(report)
    if args.out is not None:
        args.out.parent.mkdir(parents=True, exist_ok=True)
        args.out.write_text(
            json.dumps(payload, ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8",
        )

    if args.format == "json":
        out.write(json.dumps(payload, ensure_ascii=True, indent=2) + "\n")
    else:
        out.write(format_text_report(report))

    return report.exit_code


if __name__ == "__main__":
    sys.exit(main())
