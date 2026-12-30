import io
import json
import tempfile
import unittest
from collections.abc import Sequence
from datetime import date
from pathlib import Path
from typing import Any

from evals.data_quality import (
    WarehouseMetrics,
    evaluate_data_quality,
    main,
    summarize_dbt_run_results,
    summarize_jsonl,
)

REPO_ROOT = Path(__file__).resolve().parents[1]
FIXTURE_RAW = REPO_ROOT / "tests" / "fixtures" / "openfda_dbt_sample.jsonl"
GOLDEN_SET = REPO_ROOT / "evals" / "golden-set" / "openfda_drug_labels_expected.json"


class _FakeWarehouseReader:
    def __init__(
        self,
        metrics: WarehouseMetrics,
        rows: dict[str, dict[str, Any]] | None = None,
    ) -> None:
        self.metrics = metrics
        self.rows = rows or {}

    def fetch_metrics(self) -> WarehouseMetrics:
        return self.metrics

    def fetch_mart_rows(self, set_ids: Sequence[str]) -> dict[str, dict[str, Any]]:
        return {sid: self.rows[sid] for sid in set_ids if sid in self.rows}


def _write_run_results(
    path: Path,
    *,
    statuses: list[tuple[str, str, int]] | None = None,
    vars_dict: dict[str, Any] | None = None,
    which: str = "build",
) -> Path:
    entries = statuses or [
        ("model.healthbeauty.stg_openfda_drug_labels", "success", 0),
        ("test.healthbeauty.unique_mart_drug_labels_set_id.abc", "pass", 0),
        ("test.healthbeauty.assert_no_api_key_in_source_url.def", "pass", 0),
    ]
    payload = {
        "metadata": {
            "dbt_version": "1.12.8",
            "generated_at": "2026-12-23T00:00:00Z",
        },
        "args": {
            "which": which,
            "vars": {} if vars_dict is None else vars_dict,
        },
        "results": [
            {
                "unique_id": uid,
                "status": status,
                "failures": failures,
                "message": None,
                "execution_time": 0.1,
            }
            for uid, status, failures in entries
        ],
    }
    path.write_text(json.dumps(payload), encoding="utf-8")
    return path


class DataQualityEvalsTests(unittest.TestCase):
    def test_summarize_jsonl_counts_valid_malformed_and_distinct_set_ids(self):
        summary = summarize_jsonl(FIXTURE_RAW)
        self.assertEqual(summary.raw_nonempty_lines, 14)
        self.assertEqual(summary.raw_valid_json_lines, 13)
        self.assertEqual(summary.raw_malformed_json_lines, 1)
        self.assertEqual(summary.raw_distinct_set_id_count, 11)

    def test_summarize_dbt_run_results_reads_test_and_model_statuses(self):
        with tempfile.TemporaryDirectory() as tmp_dir:
            rr_path = _write_run_results(
                Path(tmp_dir) / "run_results.json",
                statuses=[
                    ("model.healthbeauty.mart_drug_labels", "success", 0),
                    ("test.healthbeauty.unique_mart_drug_labels_set_id.111", "pass", 0),
                    ("test.healthbeauty.warn_malformed_raw_json_lines.222", "warn", 1),
                    ("test.healthbeauty.assert_mart_slices_not_blank.333", "fail", 2),
                ],
                vars_dict={"raw_records_path": "data/raw/openfda_drug_label/records.jsonl"},
            )
            summary = summarize_dbt_run_results(rr_path)
            self.assertTrue(summary.found)
            self.assertEqual(summary.dbt_version, "1.12.8")
            self.assertEqual(summary.command, "build")
            self.assertEqual(
                summary.vars_raw_records_path,
                "data/raw/openfda_drug_label/records.jsonl",
            )
            self.assertEqual(summary.total_tests, 3)
            self.assertEqual(summary.passed, 1)
            self.assertEqual(summary.warned, 1)
            self.assertEqual(summary.failed, 1)
            self.assertEqual(summary.errored, 0)
            self.assertEqual(summary.warn_tests, ("warn_malformed_raw_json_lines",))
            self.assertEqual(summary.failed_tests, ("assert_mart_slices_not_blank",))

    def test_reconciliation_and_freshness_warn_vs_fail_rules(self):
        with tempfile.TemporaryDirectory() as tmp_dir:
            tmp = Path(tmp_dir)
            raw_path = tmp / "records.jsonl"
            raw_path.write_text(
                "\n".join(
                    [
                        json.dumps({"identity": {"set_id": "s-1", "version": "1"}}),
                        json.dumps({"identity": {"set_id": "s-2", "version": "1"}}),
                    ]
                )
                + "\n",
                encoding="utf-8",
            )
            rr_path = _write_run_results(
                tmp / "run_results.json",
                vars_dict={"raw_records_path": str(raw_path)},
            )

            stale_reader = _FakeWarehouseReader(
                WarehouseMetrics(
                    stg_row_count=2,
                    stg_distinct_set_id_count=2,
                    mart_row_count=2,
                    missing_openfda_count=1,
                    missing_warnings_count=0,
                    unparsed_effective_date_count=0,
                    latest_ingest_date=date(2026, 11, 1),
                )
            )
            report_stale = evaluate_data_quality(
                raw_path=raw_path,
                reader=stale_reader,
                run_results_path=rr_path,
                check_freshness=True,
                max_age_days=30,
                reference_date=date(2026, 12, 23),
            )
            self.assertEqual(report_stale.overall_status, "WARN")
            self.assertEqual(report_stale.exit_code, 0)
            checks = {c.check_id: c for c in report_stale.checks}
            self.assertEqual(checks["freshness_ingest_date"].status, "WARN")
            self.assertEqual(checks["freshness_ingest_date"].details["age_days"], 52)
            self.assertEqual(checks["missing_openfda_rate"].status, "WARN")
            self.assertAlmostEqual(checks["missing_openfda_rate"].details["rate"], 0.5)

            fixture_skip_freshness = evaluate_data_quality(
                raw_path=raw_path,
                reader=stale_reader,
                run_results_path=rr_path,
                check_freshness=False,
                reference_date=date(2026, 12, 23),
            )
            checks_skip = {c.check_id: c for c in fixture_skip_freshness.checks}
            self.assertEqual(checks_skip["freshness_ingest_date"].status, "SKIP")
            self.assertEqual(
                checks_skip["freshness_ingest_date"].details["latest_ingest_date"],
                "2026-11-01",
            )

            mismatch_reader = _FakeWarehouseReader(
                WarehouseMetrics(
                    stg_row_count=1,
                    stg_distinct_set_id_count=1,
                    mart_row_count=1,
                    missing_openfda_count=0,
                    missing_warnings_count=0,
                    unparsed_effective_date_count=0,
                    latest_ingest_date=date(2026, 12, 22),
                )
            )
            report_mismatch = evaluate_data_quality(
                raw_path=raw_path,
                reader=mismatch_reader,
                run_results_path=rr_path,
                check_freshness=True,
                reference_date=date(2026, 12, 23),
            )
            self.assertEqual(report_mismatch.overall_status, "FAIL")
            self.assertEqual(report_mismatch.exit_code, 1)

    def test_golden_set_check_detects_value_mismatch_and_dbt_test_failure(self):
        expected_doc = json.loads(GOLDEN_SET.read_text(encoding="utf-8"))
        rows_ok = {
            case["set_id"]: {
                **case["expected"],
                "effective_date": (
                    date.fromisoformat(case["expected"]["effective_date"])
                    if case["expected"]["effective_date"]
                    else None
                ),
            }
            for case in expected_doc["cases"]
        }
        rows_bad = {**rows_ok, "set-dbt-009": {**rows_ok["set-dbt-009"], "latest_version": "2"}}

        with tempfile.TemporaryDirectory() as tmp_dir:
            tmp = Path(tmp_dir)
            rr_ok = _write_run_results(
                tmp / "rr_ok.json",
                statuses=[("test.healthbeauty.warn_malformed_raw_json_lines.1", "warn", 1)],
                vars_dict={"raw_records_path": "tests/fixtures/openfda_dbt_sample.jsonl"},
            )
            metrics_fixture = WarehouseMetrics(
                stg_row_count=13,
                stg_distinct_set_id_count=11,
                mart_row_count=11,
                missing_openfda_count=3,
                missing_warnings_count=3,
                unparsed_effective_date_count=1,
                latest_ingest_date=date(2026, 12, 22),
            )
            ok_report = evaluate_data_quality(
                raw_path=FIXTURE_RAW,
                reader=_FakeWarehouseReader(metrics_fixture, rows_ok),
                run_results_path=rr_ok,
                golden_set_path=GOLDEN_SET,
                check_freshness=False,
            )
            self.assertEqual(ok_report.overall_status, "WARN")
            self.assertEqual(ok_report.exit_code, 0)
            checks_ok = {c.check_id: c for c in ok_report.checks}
            self.assertEqual(checks_ok["golden_set_cases"].status, "PASS")

            bad_report = evaluate_data_quality(
                raw_path=FIXTURE_RAW,
                reader=_FakeWarehouseReader(metrics_fixture, rows_bad),
                run_results_path=rr_ok,
                golden_set_path=GOLDEN_SET,
                check_freshness=False,
            )
            self.assertEqual(bad_report.overall_status, "FAIL")
            self.assertEqual(bad_report.exit_code, 1)
            checks_bad = {c.check_id: c for c in bad_report.checks}
            self.assertEqual(checks_bad["golden_set_cases"].status, "FAIL")

            rr_fail = _write_run_results(
                tmp / "rr_fail.json",
                statuses=[("test.healthbeauty.assert_mart_picks_latest_version.9", "fail", 1)],
                vars_dict={"raw_records_path": "tests/fixtures/openfda_dbt_sample.jsonl"},
            )
            dbt_fail_report = evaluate_data_quality(
                raw_path=FIXTURE_RAW,
                reader=_FakeWarehouseReader(metrics_fixture, rows_ok),
                run_results_path=rr_fail,
                golden_set_path=GOLDEN_SET,
                check_freshness=False,
            )
            self.assertEqual(dbt_fail_report.overall_status, "FAIL")
            self.assertEqual(dbt_fail_report.exit_code, 1)

    def test_cli_json_output_out_file_and_exit_code(self):
        with tempfile.TemporaryDirectory() as tmp_dir:
            tmp = Path(tmp_dir)
            raw_path = tmp / "records.jsonl"
            raw_path.write_text(
                json.dumps({"identity": {"set_id": "s-1", "version": "1"}}) + "\n",
                encoding="utf-8",
            )
            rr_path = _write_run_results(
                tmp / "run_results.json",
                vars_dict={"raw_records_path": str(raw_path)},
            )
            out_json = tmp / "nested" / "eval_report.json"

            reader = _FakeWarehouseReader(
                WarehouseMetrics(
                    stg_row_count=1,
                    stg_distinct_set_id_count=1,
                    mart_row_count=1,
                    missing_openfda_count=0,
                    missing_warnings_count=0,
                    unparsed_effective_date_count=0,
                    latest_ingest_date=date(2026, 12, 22),
                )
            )
            stdout = io.StringIO()
            stderr = io.StringIO()
            code = main(
                [
                    "--raw-path",
                    str(raw_path),
                    "--db-path",
                    str(tmp / "unused.duckdb"),
                    "--run-results",
                    str(rr_path),
                    "--format",
                    "json",
                    "--out",
                    str(out_json),
                ],
                stdout=stdout,
                stderr=stderr,
                reader_factory=lambda _: reader,
                today_fn=lambda: date(2026, 12, 23),
            )
            self.assertEqual(code, 0)
            self.assertEqual(stderr.getvalue(), "")
            parsed = json.loads(stdout.getvalue())
            self.assertEqual(parsed["overall_status"], "PASS")
            self.assertTrue(out_json.is_file())
            self.assertEqual(json.loads(out_json.read_text(encoding="utf-8")), parsed)

    def test_cli_fixture_text_report_missing_or_corrupt_run_results_and_bad_args(self):
        expected_doc = json.loads(GOLDEN_SET.read_text(encoding="utf-8"))
        rows_ok = {
            case["set_id"]: {
                **case["expected"],
                "effective_date": (
                    date.fromisoformat(case["expected"]["effective_date"])
                    if case["expected"]["effective_date"]
                    else None
                ),
            }
            for case in expected_doc["cases"]
        }
        metrics_fixture = WarehouseMetrics(
            stg_row_count=13,
            stg_distinct_set_id_count=11,
            mart_row_count=11,
            missing_openfda_count=3,
            missing_warnings_count=3,
            unparsed_effective_date_count=1,
            latest_ingest_date=date(2026, 12, 22),
        )
        reader = _FakeWarehouseReader(metrics_fixture, rows_ok)

        with tempfile.TemporaryDirectory() as tmp_dir:
            tmp = Path(tmp_dir)
            rr_default_vars = _write_run_results(
                tmp / "rr_default.json",
                statuses=[
                    ("test.healthbeauty.warn_malformed_raw_json_lines.1", "warn", 1),
                    ("test.healthbeauty.warn_unparsed_effective_time.2", "warn", 1),
                ],
                vars_dict={},
            )
            stdout = io.StringIO()
            stderr = io.StringIO()
            code = main(
                [
                    "--fixture",
                    "--db-path",
                    str(tmp / "unused.duckdb"),
                    "--run-results",
                    str(rr_default_vars),
                ],
                stdout=stdout,
                stderr=stderr,
                reader_factory=lambda _: reader,
                today_fn=lambda: date(2026, 12, 23),
            )
            self.assertEqual(code, 0)
            self.assertEqual(stderr.getvalue(), "")
            text = stdout.getvalue()
            self.assertIn("HealthBeauty Data Quality Eval [fixture] -> WARN", text)
            self.assertIn("[SKIP] freshness_ingest_date", text)
            self.assertIn("latest_ingest_date=2026-12-22", text)
            self.assertIn("[PASS] golden_set_cases", text)
            self.assertNotIn("not ", text.split("dbt_test_results:", 1)[1].splitlines()[0])

            missing_rr_out = io.StringIO()
            code_missing_rr = main(
                [
                    "--fixture",
                    "--db-path",
                    str(tmp / "unused.duckdb"),
                    "--run-results",
                    str(tmp / "does_not_exist.json"),
                ],
                stdout=missing_rr_out,
                stderr=io.StringIO(),
                reader_factory=lambda _: reader,
            )
            self.assertEqual(code_missing_rr, 0)
            self.assertIn("[WARN] dbt_test_results", missing_rr_out.getvalue())

            corrupt_rr = tmp / "corrupt.json"
            corrupt_rr.write_text("{broken", encoding="utf-8")
            code_corrupt = main(
                [
                    "--fixture",
                    "--db-path",
                    str(tmp / "unused.duckdb"),
                    "--run-results",
                    str(corrupt_rr),
                ],
                stdout=io.StringIO(),
                stderr=io.StringIO(),
                reader_factory=lambda _: reader,
            )
            self.assertEqual(code_corrupt, 1)

            err_bad_age = io.StringIO()
            code_bad_age = main(
                ["--max-age-days", "-1"],
                stdout=io.StringIO(),
                stderr=err_bad_age,
                reader_factory=lambda _: reader,
            )
            self.assertEqual(code_bad_age, 2)
            self.assertIn("non-negative", err_bad_age.getvalue())

    def test_dbt_skipped_test_fails_and_golden_set_rejects_unknown_column_or_bool_int_mismatch(
        self,
    ):
        with tempfile.TemporaryDirectory() as tmp_dir:
            tmp = Path(tmp_dir)
            raw_path = tmp / "records.jsonl"
            raw_path.write_text(
                json.dumps({"identity": {"set_id": "s-1", "version": "1"}}) + "\n",
                encoding="utf-8",
            )
            rr_skipped = _write_run_results(
                tmp / "rr_skipped.json",
                statuses=[
                    ("test.healthbeauty.pass_one.1", "pass", 0),
                    ("test.healthbeauty.skipped_one.2", "skipped", 0),
                ],
                vars_dict={"raw_records_path": str(raw_path)},
            )
            reader = _FakeWarehouseReader(
                WarehouseMetrics(
                    stg_row_count=1,
                    stg_distinct_set_id_count=1,
                    mart_row_count=1,
                    missing_openfda_count=0,
                    missing_warnings_count=0,
                    unparsed_effective_date_count=0,
                    latest_ingest_date=date(2026, 12, 22),
                ),
                rows={
                    "s-1": {
                        "set_id": "s-1",
                        "latest_record_key": "s-1:1",
                        "latest_version": "1",
                        "latest_version_num": 1,
                        "label_version_count": 1,
                        "effective_date": date(2025, 1, 1),
                        "brand_name": "Sample",
                        "manufacturer_name": "Acme",
                        "product_type": "HUMAN OTC DRUG",
                        "route": "TOPICAL",
                        "substance_count": 1,
                        "active_ingredient_section_count": 1,
                        "has_openfda_metadata": True,
                        "has_warnings": True,
                    }
                },
            )
            skipped_report = evaluate_data_quality(
                raw_path=raw_path,
                reader=reader,
                run_results_path=rr_skipped,
                check_freshness=True,
                reference_date=date(2026, 12, 23),
            )
            self.assertEqual(skipped_report.overall_status, "FAIL")
            self.assertEqual(skipped_report.exit_code, 1)
            dbt_check = {c.check_id: c for c in skipped_report.checks}["dbt_test_results"]
            self.assertEqual(dbt_check.status, "FAIL")
            self.assertIn("skipped=1", dbt_check.message)

            rr_pass = _write_run_results(
                tmp / "rr_pass.json",
                vars_dict={"raw_records_path": str(raw_path)},
            )
            golden_bool = tmp / "golden_bool.json"
            golden_bool.write_text(
                json.dumps(
                    {"cases": [{"set_id": "s-1", "expected": {"substance_count": True}}]}
                ),
                encoding="utf-8",
            )
            bool_report = evaluate_data_quality(
                raw_path=raw_path,
                reader=reader,
                run_results_path=rr_pass,
                golden_set_path=golden_bool,
                check_freshness=False,
            )
            self.assertEqual(bool_report.overall_status, "FAIL")
            self.assertEqual(bool_report.exit_code, 1)
            golden_check = {c.check_id: c for c in bool_report.checks}["golden_set_cases"]
            self.assertEqual(golden_check.status, "FAIL")

            golden_unknown = tmp / "golden_unknown.json"
            golden_unknown.write_text(
                json.dumps(
                    {"cases": [{"set_id": "s-1", "expected": {"generic_name": "aspirin"}}]}
                ),
                encoding="utf-8",
            )
            with self.assertRaisesRegex(ValueError, "generic_name"):
                evaluate_data_quality(
                    raw_path=raw_path,
                    reader=reader,
                    run_results_path=rr_pass,
                    golden_set_path=golden_unknown,
                    check_freshness=False,
                )

            err_unknown = io.StringIO()
            code_unknown = main(
                [
                    "--raw-path",
                    str(raw_path),
                    "--db-path",
                    str(tmp / "unused.duckdb"),
                    "--run-results",
                    str(rr_pass),
                    "--golden-set",
                    str(golden_unknown),
                ],
                stdout=io.StringIO(),
                stderr=err_unknown,
                reader_factory=lambda _: reader,
                today_fn=lambda: date(2026, 12, 23),
            )
            self.assertEqual(code_unknown, 1)
            self.assertIn("generic_name", err_unknown.getvalue())

    def test_cli_json_stdout_handles_non_ascii_paths_on_cp1252_stream(self):
        with tempfile.TemporaryDirectory() as tmp_dir:
            tmp = Path(tmp_dir)
            vn_raw = tmp / "thử_nghiệm.jsonl"
            vn_raw.write_text(
                json.dumps({"identity": {"set_id": "s-1", "version": "1"}}) + "\n",
                encoding="utf-8",
            )
            rr_path = _write_run_results(
                tmp / "run_results.json",
                vars_dict={"raw_records_path": str(vn_raw)},
            )
            reader = _FakeWarehouseReader(
                WarehouseMetrics(
                    stg_row_count=1,
                    stg_distinct_set_id_count=1,
                    mart_row_count=1,
                    missing_openfda_count=0,
                    missing_warnings_count=0,
                    unparsed_effective_date_count=0,
                    latest_ingest_date=date(2026, 12, 22),
                )
            )
            raw_bytes = io.BytesIO()
            cp1252_out = io.TextIOWrapper(raw_bytes, encoding="cp1252")
            err = io.StringIO()
            code = main(
                [
                    "--raw-path",
                    str(vn_raw),
                    "--db-path",
                    str(tmp / "unused.duckdb"),
                    "--run-results",
                    str(rr_path),
                    "--format",
                    "json",
                ],
                stdout=cp1252_out,
                stderr=err,
                reader_factory=lambda _: reader,
                today_fn=lambda: date(2026, 12, 23),
            )
            cp1252_out.flush()
            self.assertEqual(code, 0)
            self.assertEqual(err.getvalue(), "")
            parsed = json.loads(raw_bytes.getvalue().decode("cp1252"))
            self.assertEqual(parsed["overall_status"], "PASS")
            self.assertEqual(parsed["dataset_label"], str(vn_raw))

    def test_dbt_compile_and_unexecuted_tests_warn_by_default_and_fail_under_strict(self):
        with tempfile.TemporaryDirectory() as tmp_dir:
            tmp = Path(tmp_dir)
            raw_path = tmp / "records.jsonl"
            raw_path.write_text(
                json.dumps({"identity": {"set_id": "s-1", "version": "1"}}) + "\n",
                encoding="utf-8",
            )
            reader = _FakeWarehouseReader(
                WarehouseMetrics(
                    stg_row_count=1,
                    stg_distinct_set_id_count=1,
                    mart_row_count=1,
                    missing_openfda_count=0,
                    missing_warnings_count=0,
                    unparsed_effective_date_count=0,
                    latest_ingest_date=date(2026, 12, 22),
                )
            )
            vars_dict = {"raw_records_path": str(raw_path)}

            rr_compile = _write_run_results(
                tmp / "rr_compile.json",
                statuses=[
                    ("model.healthbeauty.stg_openfda_drug_labels", "success", 0),
                    ("test.healthbeauty.unique_mart_drug_labels_set_id.1", "success", 0),
                    ("test.healthbeauty.not_null_mart_drug_labels_set_id.2", "success", 0),
                ],
                vars_dict=vars_dict,
                which="compile",
            )
            compile_summary = summarize_dbt_run_results(rr_compile)
            self.assertEqual(compile_summary.total_tests, 2)
            self.assertEqual(compile_summary.passed, 0)
            self.assertEqual(compile_summary.not_executed, 2)

            out_default = io.StringIO()
            code_default = main(
                [
                    "--raw-path",
                    str(raw_path),
                    "--db-path",
                    str(tmp / "unused.duckdb"),
                    "--run-results",
                    str(rr_compile),
                    "--format",
                    "json",
                ],
                stdout=out_default,
                stderr=io.StringIO(),
                reader_factory=lambda _: reader,
                today_fn=lambda: date(2026, 12, 23),
            )
            self.assertEqual(code_default, 0)
            report_default = json.loads(out_default.getvalue())
            self.assertEqual(report_default["overall_status"], "WARN")
            check_default = {c["check_id"]: c for c in report_default["checks"]}[
                "dbt_test_results"
            ]
            self.assertEqual(check_default["status"], "WARN")
            self.assertIn("dbt compile", check_default["message"])
            self.assertIn("not executed", check_default["message"].lower())

            out_strict = io.StringIO()
            code_strict = main(
                [
                    "--raw-path",
                    str(raw_path),
                    "--db-path",
                    str(tmp / "unused.duckdb"),
                    "--run-results",
                    str(rr_compile),
                    "--strict",
                    "--format",
                    "json",
                ],
                stdout=out_strict,
                stderr=io.StringIO(),
                reader_factory=lambda _: reader,
                today_fn=lambda: date(2026, 12, 23),
            )
            self.assertEqual(code_strict, 1)
            report_strict = json.loads(out_strict.getvalue())
            self.assertEqual(report_strict["overall_status"], "FAIL")
            check_strict = {c["check_id"]: c for c in report_strict["checks"]}[
                "dbt_test_results"
            ]
            self.assertEqual(check_strict["status"], "FAIL")

            missing_rr = tmp / "missing_run_results.json"
            self.assertEqual(
                main(
                    [
                        "--raw-path",
                        str(raw_path),
                        "--db-path",
                        str(tmp / "unused.duckdb"),
                        "--run-results",
                        str(missing_rr),
                    ],
                    stdout=io.StringIO(),
                    stderr=io.StringIO(),
                    reader_factory=lambda _: reader,
                    today_fn=lambda: date(2026, 12, 23),
                ),
                0,
            )
            out_missing_strict = io.StringIO()
            self.assertEqual(
                main(
                    [
                        "--raw-path",
                        str(raw_path),
                        "--db-path",
                        str(tmp / "unused.duckdb"),
                        "--run-results",
                        str(missing_rr),
                        "--strict",
                        "--format",
                        "json",
                    ],
                    stdout=out_missing_strict,
                    stderr=io.StringIO(),
                    reader_factory=lambda _: reader,
                    today_fn=lambda: date(2026, 12, 23),
                ),
                1,
            )
            missing_check = {
                c["check_id"]: c for c in json.loads(out_missing_strict.getvalue())["checks"]
            }["dbt_test_results"]
            self.assertEqual(missing_check["status"], "FAIL")

            rr_zero = _write_run_results(
                tmp / "rr_zero.json",
                statuses=[("model.healthbeauty.mart_drug_labels", "success", 0)],
                vars_dict=vars_dict,
                which="run",
            )
            self.assertEqual(
                main(
                    [
                        "--raw-path",
                        str(raw_path),
                        "--db-path",
                        str(tmp / "unused.duckdb"),
                        "--run-results",
                        str(rr_zero),
                    ],
                    stdout=io.StringIO(),
                    stderr=io.StringIO(),
                    reader_factory=lambda _: reader,
                    today_fn=lambda: date(2026, 12, 23),
                ),
                0,
            )
            out_zero_strict = io.StringIO()
            self.assertEqual(
                main(
                    [
                        "--raw-path",
                        str(raw_path),
                        "--db-path",
                        str(tmp / "unused.duckdb"),
                        "--run-results",
                        str(rr_zero),
                        "--strict",
                        "--format",
                        "json",
                    ],
                    stdout=out_zero_strict,
                    stderr=io.StringIO(),
                    reader_factory=lambda _: reader,
                    today_fn=lambda: date(2026, 12, 23),
                ),
                1,
            )
            zero_check = {
                c["check_id"]: c for c in json.loads(out_zero_strict.getvalue())["checks"]
            }["dbt_test_results"]
            self.assertEqual(zero_check["status"], "FAIL")

            rr_partial = _write_run_results(
                tmp / "rr_partial.json",
                statuses=[
                    ("test.healthbeauty.pass_one.1", "pass", 0),
                    ("test.healthbeauty.not_run.2", "success", 0),
                ],
                vars_dict=vars_dict,
                which="build",
            )
            partial_summary = summarize_dbt_run_results(rr_partial)
            self.assertEqual(partial_summary.passed, 1)
            self.assertEqual(partial_summary.not_executed, 1)
            self.assertEqual(
                main(
                    [
                        "--raw-path",
                        str(raw_path),
                        "--db-path",
                        str(tmp / "unused.duckdb"),
                        "--run-results",
                        str(rr_partial),
                    ],
                    stdout=io.StringIO(),
                    stderr=io.StringIO(),
                    reader_factory=lambda _: reader,
                    today_fn=lambda: date(2026, 12, 23),
                ),
                0,
            )
            self.assertEqual(
                main(
                    [
                        "--raw-path",
                        str(raw_path),
                        "--db-path",
                        str(tmp / "unused.duckdb"),
                        "--run-results",
                        str(rr_partial),
                        "--strict",
                    ],
                    stdout=io.StringIO(),
                    stderr=io.StringIO(),
                    reader_factory=lambda _: reader,
                    today_fn=lambda: date(2026, 12, 23),
                ),
                1,
            )

            rr_warn = _write_run_results(
                tmp / "rr_warn.json",
                statuses=[
                    ("test.healthbeauty.pass_one.1", "pass", 0),
                    ("test.healthbeauty.warn_malformed_raw_json_lines.2", "warn", 1),
                ],
                vars_dict=vars_dict,
                which="build",
            )
            out_warn_strict = io.StringIO()
            self.assertEqual(
                main(
                    [
                        "--raw-path",
                        str(raw_path),
                        "--db-path",
                        str(tmp / "unused.duckdb"),
                        "--run-results",
                        str(rr_warn),
                        "--strict",
                        "--format",
                        "json",
                    ],
                    stdout=out_warn_strict,
                    stderr=io.StringIO(),
                    reader_factory=lambda _: reader,
                    today_fn=lambda: date(2026, 12, 23),
                ),
                0,
            )
            warn_report = json.loads(out_warn_strict.getvalue())
            self.assertEqual(warn_report["overall_status"], "WARN")
            self.assertEqual(
                {c["check_id"]: c for c in warn_report["checks"]}["dbt_test_results"]["status"],
                "WARN",
            )


if __name__ == "__main__":
    unittest.main()
