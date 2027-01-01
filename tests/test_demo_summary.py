import io
import json
import re
import tempfile
import unittest
from collections.abc import Sequence
from datetime import date
from pathlib import Path
from typing import Any

from evals.data_quality import WarehouseMetrics
from evals.demo_summary import (
    KNOWN_FIXTURE_DBT_WARN_TESTS,
    KNOWN_FIXTURE_WARN_CHECKS,
    build_demo_summary,
    main,
)

REPO_ROOT = Path(__file__).resolve().parents[1]
GOLDEN_SET = REPO_ROOT / "evals" / "golden-set" / "openfda_drug_labels_expected.json"


class _FakeWarehouseReader:
    def __init__(self, metrics: WarehouseMetrics, rows: dict[str, dict[str, Any]]) -> None:
        self._metrics = metrics
        self._rows = rows

    def fetch_metrics(self) -> WarehouseMetrics:
        return self._metrics

    def fetch_mart_rows(self, set_ids: Sequence[str]) -> dict[str, dict[str, Any]]:
        return {sid: self._rows[sid] for sid in set_ids if sid in self._rows}


def _sample_eval_report(
    *,
    overall_status: str = "WARN",
    checks: list[dict] | None = None,
    warn_tests: list[str] | None = None,
) -> dict:
    dbt_warn_tests = (
        warn_tests
        if warn_tests is not None
        else ["warn_malformed_raw_json_lines", "warn_unparsed_effective_time"]
    )
    default_checks = [
        {
            "check_id": "jsonl_reconciliation",
            "category": "reconciliation",
            "status": "WARN",
            "message": "Counts match (stg=13, mart=11); 1 malformed JSON line(s) skipped",
            "details": {"host_secret": "/Users/private/openfda.jsonl"},
        },
        {
            "check_id": "missing_openfda_rate",
            "category": "completeness",
            "status": "WARN",
            "message": "Missing openfda metadata (mart): 3/11 (27.3%)",
            "details": {"count": 3, "denominator": 11, "rate": 0.272727},
        },
        {
            "check_id": "missing_warnings_rate",
            "category": "completeness",
            "status": "WARN",
            "message": "Missing warnings section (mart): 3/11 (27.3%)",
            "details": {"count": 3, "denominator": 11, "rate": 0.272727},
        },
        {
            "check_id": "unparsed_effective_date_rate",
            "category": "completeness",
            "status": "WARN",
            "message": "Unparsed effective_time (staging): 1/13 (7.7%)",
            "details": {"count": 1, "denominator": 13, "rate": 0.076923},
        },
        {
            "check_id": "freshness_ingest_date",
            "category": "freshness",
            "status": "SKIP",
            "message": "Freshness check disabled for fixture (latest_ingest_date=2026-12-22)",
            "details": {"latest_ingest_date": "2026-12-22"},
        },
        {
            "check_id": "golden_set_cases",
            "category": "golden_set",
            "status": "PASS",
            "message": "Golden set passed 8/8 case(s)",
            "details": {"total_cases": 8, "passed_cases": 8, "mismatches": []},
        },
        {
            "check_id": "dbt_test_results",
            "category": "dbt_tests",
            "status": "WARN",
            "message": "dbt tests: total=43, pass=41, warn=2",
            "details": {"vars_raw_records_path": "/secret/path"},
        },
    ]
    return {
        "dataset_label": "fixture",
        "overall_status": overall_status,
        "exit_code": 0,
        "secret_api_key": "should-never-appear",
        "raw_summary": {
            "raw_nonempty_lines": 14,
            "raw_valid_json_lines": 13,
            "raw_malformed_json_lines": 1,
            "raw_distinct_set_id_count": 11,
            "internal_raw_path": "/home/runner/private/raw.jsonl",
        },
        "warehouse_metrics": {
            "stg_row_count": 13,
            "stg_distinct_set_id_count": 11,
            "mart_row_count": 11,
            "missing_openfda_count": 3,
            "missing_warnings_count": 3,
            "unparsed_effective_date_count": 1,
            "latest_ingest_date": "2026-12-22",
            "duckdb_file": "data/warehouse/healthbeauty.duckdb",
        },
        "dbt_run_summary": {
            "found": True,
            "dbt_version": "1.12.8",
            "command": "build",
            "generated_at": "2026-12-23T00:00:00Z",
            "vars_raw_records_path": "/tmp/private/openfda.jsonl",
            "total_tests": 43,
            "passed": 41,
            "warned": len(dbt_warn_tests),
            "failed": 0,
            "errored": 0,
            "skipped": 0,
            "not_executed": 0,
            "warn_tests": dbt_warn_tests,
            "failed_tests": [],
            "model_errors": [],
            "parse_error": None,
        },
        "checks": checks if checks is not None else default_checks,
    }


class DemoSummaryTests(unittest.TestCase):
    def test_allowlist_drops_unknown_fields_at_all_nesting_levels(self):
        report = _sample_eval_report()
        summary = build_demo_summary(
            report,
            commit_sha="a810fd1",
            generated_at="2027-01-01T15:55:00Z",
        )

        self.assertEqual(
            set(summary.keys()),
            {
                "schema_version",
                "dataset_label",
                "overall_status",
                "generated_at",
                "commit_sha",
                "raw_summary",
                "warehouse_metrics",
                "dbt_run_summary",
                "golden_set",
                "checks",
                "warning_summary",
                "disclaimer",
            },
        )
        self.assertEqual(
            set(summary["raw_summary"].keys()),
            {
                "raw_nonempty_lines",
                "raw_valid_json_lines",
                "raw_malformed_json_lines",
                "raw_distinct_set_id_count",
            },
        )
        self.assertEqual(
            set(summary["warehouse_metrics"].keys()),
            {
                "stg_row_count",
                "stg_distinct_set_id_count",
                "mart_row_count",
                "missing_openfda_count",
                "missing_warnings_count",
                "unparsed_effective_date_count",
            },
        )
        self.assertEqual(
            set(summary["dbt_run_summary"].keys()),
            {
                "found",
                "total_tests",
                "passed",
                "warned",
                "failed",
                "errored",
                "skipped",
                "not_executed",
                "warn_tests",
            },
        )
        self.assertEqual(summary["golden_set"], {"passed_cases": 8, "total_cases": 8})
        for check in summary["checks"]:
            self.assertEqual(set(check.keys()), {"check_id", "category", "status", "message"})

        serialized = json.dumps(summary)
        for forbidden in (
            "should-never-appear",
            "/home/runner/private/raw.jsonl",
            "healthbeauty.duckdb",
            "/tmp/private/openfda.jsonl",
            "/Users/private/openfda.jsonl",
            "dbt_version",
            "vars_raw_records_path",
            "secret_api_key",
        ):
            self.assertNotIn(forbidden, serialized)

    def test_known_fixture_warn_checks_emit_intentional_fixture_note(self):
        self.assertEqual(
            KNOWN_FIXTURE_WARN_CHECKS,
            {
                "jsonl_reconciliation",
                "missing_openfda_rate",
                "missing_warnings_rate",
                "unparsed_effective_date_rate",
                "dbt_test_results",
            },
        )
        self.assertEqual(
            KNOWN_FIXTURE_DBT_WARN_TESTS,
            {"warn_malformed_raw_json_lines", "warn_unparsed_effective_time"},
        )

        summary = build_demo_summary(
            _sample_eval_report(),
            commit_sha="a810fd1",
            generated_at="2027-01-01T15:55:00Z",
        )
        self.assertEqual(summary["overall_status"], "WARN")
        self.assertEqual(summary["generated_at"], "2027-01-01T15:55:00Z")
        self.assertEqual(summary["commit_sha"], "a810fd1")
        self.assertEqual(summary["warning_summary"]["kind"], "expected_fixture_warnings")
        self.assertEqual(summary["warning_summary"]["unexpected_checks"], [])
        note = summary["warning_summary"]["note"].lower()
        self.assertIn("fixture", note)
        self.assertIn("malformed", note)
        self.assertNotIn("unexpected warning", note)
        self.assertIn("openFDA", summary["disclaimer"])
        self.assertIn("not medical advice", summary["disclaimer"].lower())

    def test_unexpected_warn_check_emits_unexpected_warning_with_check_names(self):
        report_extra_check = _sample_eval_report()
        report_extra_check["checks"] = [
            *report_extra_check["checks"],
            {
                "check_id": "unexpected_schema_drift",
                "category": "schema",
                "status": "WARN",
                "message": "Column variance observed",
                "details": {},
            },
        ]
        summary_extra = build_demo_summary(
            report_extra_check,
            commit_sha="a810fd1",
            generated_at="2027-01-01T15:55:00Z",
        )
        self.assertEqual(summary_extra["warning_summary"]["kind"], "unexpected_warning")
        self.assertEqual(
            summary_extra["warning_summary"]["unexpected_checks"],
            ["unexpected_schema_drift"],
        )
        self.assertIn("unexpected warning", summary_extra["warning_summary"]["note"].lower())
        self.assertIn("unexpected_schema_drift", summary_extra["warning_summary"]["note"])
        self.assertNotIn("intentionally", summary_extra["warning_summary"]["note"].lower())

        report_extra_dbt_warn = _sample_eval_report(
            warn_tests=["warn_malformed_raw_json_lines", "warn_unexpected_brand_nulls"]
        )
        summary_dbt = build_demo_summary(
            report_extra_dbt_warn,
            commit_sha="a810fd1",
            generated_at="2027-01-01T15:55:00Z",
        )
        self.assertEqual(summary_dbt["warning_summary"]["kind"], "unexpected_warning")
        self.assertIn("unexpected warning", summary_dbt["warning_summary"]["note"].lower())
        self.assertIn("dbt_test_results", summary_dbt["warning_summary"]["note"])
        self.assertIn("warn_unexpected_brand_nulls", summary_dbt["warning_summary"]["note"])

    def test_cli_writes_utc_and_short_sha_and_rejects_bad_inputs(self):
        with tempfile.TemporaryDirectory() as tmp_dir:
            tmp = Path(tmp_dir)
            eval_json = tmp / "eval.json"
            out_json = tmp / "nested" / "pipeline-summary.json"
            eval_json.write_text(json.dumps(_sample_eval_report()), encoding="utf-8")

            stdout = io.StringIO()
            stderr = io.StringIO()
            code = main(
                [
                    "--eval-json",
                    str(eval_json),
                    "--out",
                    str(out_json),
                    "--commit-sha",
                    "a810fd117559",
                ],
                stdout=stdout,
                stderr=stderr,
            )
            self.assertEqual(code, 0, stderr.getvalue())
            written = json.loads(out_json.read_text(encoding="utf-8"))
            self.assertEqual(written["commit_sha"], "a810fd1")
            self.assertRegex(written["generated_at"], r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z$")

            bad_sha_err = io.StringIO()
            bad_sha_code = main(
                ["--eval-json", str(eval_json), "--commit-sha", "not_hex!"],
                stdout=io.StringIO(),
                stderr=bad_sha_err,
            )
            self.assertNotEqual(bad_sha_code, 0)

            missing_code = main(
                ["--eval-json", str(tmp / "missing.json")],
                stdout=io.StringIO(),
                stderr=io.StringIO(),
            )
            self.assertNotEqual(missing_code, 0)


    def test_direct_fixture_mode_converts_real_fixture_with_reader_factory(self):
        golden_doc = json.loads(GOLDEN_SET.read_text(encoding="utf-8"))
        rows = {
            case["set_id"]: {"set_id": case["set_id"], **case["expected"]}
            for case in golden_doc["cases"]
        }
        metrics = WarehouseMetrics(
            stg_row_count=13,
            stg_distinct_set_id_count=11,
            mart_row_count=11,
            missing_openfda_count=3,
            missing_warnings_count=3,
            unparsed_effective_date_count=1,
            latest_ingest_date=date(2026, 12, 22),
        )

        with tempfile.TemporaryDirectory() as tmp_dir:
            tmp = Path(tmp_dir)
            rr_path = tmp / "run_results.json"
            rr_path.write_text(
                json.dumps(
                    {
                        "metadata": {
                            "dbt_version": "1.12.8",
                            "generated_at": "2026-12-23T00:00:00Z",
                        },
                        "args": {"which": "build", "vars": {}},
                        "results": [
                            {
                                "unique_id": "test.healthbeauty.unique_mart_drug_labels_set_id.1",
                                "status": "pass",
                                "failures": 0,
                            },
                            {
                                "unique_id": "test.healthbeauty.warn_malformed_raw_json_lines.2",
                                "status": "warn",
                                "failures": 1,
                            },
                            {
                                "unique_id": "test.healthbeauty.warn_unparsed_effective_time.3",
                                "status": "warn",
                                "failures": 1,
                            },
                        ],
                    }
                ),
                encoding="utf-8",
            )
            out_path = tmp / "pipeline-summary.json"
            stderr = io.StringIO()
            code = main(
                [
                    "--run-results",
                    str(rr_path),
                    "--out",
                    str(out_path),
                    "--commit-sha",
                    "a810fd1",
                    "--generated-at",
                    "2027-01-01T15:55:00Z",
                ],
                stdout=io.StringIO(),
                stderr=stderr,
                reader_factory=lambda _db: _FakeWarehouseReader(metrics, rows),
            )
            self.assertEqual(code, 0, stderr.getvalue())
            summary = json.loads(out_path.read_text(encoding="utf-8"))
            self.assertTrue(re.fullmatch(r"[0-9a-f]{7,12}", summary["commit_sha"]))
            self.assertEqual(summary["overall_status"], "WARN")
            self.assertEqual(summary["warning_summary"]["kind"], "expected_fixture_warnings")
            self.assertEqual(summary["golden_set"], {"passed_cases": 8, "total_cases": 8})
            self.assertEqual(summary["warehouse_metrics"]["mart_row_count"], 11)
            self.assertNotIn("vars_raw_records_path", json.dumps(summary))

    def test_direct_mode_returns_exit_1_when_overall_status_fails(self):
        golden_doc = json.loads(GOLDEN_SET.read_text(encoding="utf-8"))
        rows = {
            case["set_id"]: {"set_id": case["set_id"], **case["expected"]}
            for case in golden_doc["cases"]
        }
        metrics = WarehouseMetrics(
            stg_row_count=13,
            stg_distinct_set_id_count=11,
            mart_row_count=11,
            missing_openfda_count=3,
            missing_warnings_count=3,
            unparsed_effective_date_count=1,
            latest_ingest_date=date(2026, 12, 22),
        )

        with tempfile.TemporaryDirectory() as tmp_dir:
            tmp = Path(tmp_dir)
            missing_rr = tmp / "missing_run_results.json"
            out_path = tmp / "fail-summary.json"
            err = io.StringIO()
            code = main(
                [
                    "--run-results",
                    str(missing_rr),
                    "--out",
                    str(out_path),
                    "--commit-sha",
                    "8cda3ab",
                    "--generated-at",
                    "2027-01-01T15:55:00Z",
                ],
                stdout=io.StringIO(),
                stderr=err,
                reader_factory=lambda _db: _FakeWarehouseReader(metrics, rows),
            )
            self.assertEqual(code, 1)
            self.assertIn("FAIL", err.getvalue())
            summary = json.loads(out_path.read_text(encoding="utf-8"))
            self.assertEqual(summary["overall_status"], "FAIL")

            eval_fail_json = tmp / "eval_fail.json"
            eval_fail_json.write_text(
                json.dumps(_sample_eval_report(overall_status="FAIL")),
                encoding="utf-8",
            )
            convert_out = tmp / "converted-fail.json"
            convert_code = main(
                [
                    "--eval-json",
                    str(eval_fail_json),
                    "--out",
                    str(convert_out),
                    "--commit-sha",
                    "8cda3ab",
                    "--generated-at",
                    "2027-01-01T15:55:00Z",
                ],
                stdout=io.StringIO(),
                stderr=io.StringIO(),
            )
            self.assertEqual(convert_code, 0)


if __name__ == "__main__":
    unittest.main()
