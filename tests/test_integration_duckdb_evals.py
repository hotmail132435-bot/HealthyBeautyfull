import importlib.util
import io
import json
import tempfile
import unittest
from datetime import date
from pathlib import Path

from evals.data_quality import main

HAS_DUCKDB = importlib.util.find_spec("duckdb") is not None
REPO_ROOT = Path(__file__).resolve().parents[1]
STG_SQL_PATH = REPO_ROOT / "dbt" / "models" / "staging" / "stg_openfda_drug_labels.sql"
MART_SQL_PATH = REPO_ROOT / "dbt" / "models" / "marts" / "mart_drug_labels.sql"
FIXTURE_RAW = REPO_ROOT / "tests" / "fixtures" / "openfda_dbt_sample.jsonl"


def _build_temp_duckdb(db_path: Path, raw_jsonl_path: Path) -> None:
    import duckdb

    stg_sql = STG_SQL_PATH.read_text(encoding="utf-8").replace(
        '{{ var("raw_records_path") }}',
        raw_jsonl_path.as_posix(),
    )
    mart_sql = MART_SQL_PATH.read_text(encoding="utf-8").replace(
        "{{ ref('stg_openfda_drug_labels') }}",
        "stg_openfda_drug_labels",
    )
    with duckdb.connect(str(db_path)) as conn:
        conn.execute(f"create view stg_openfda_drug_labels as {stg_sql}")
        conn.execute(f"create table mart_drug_labels as {mart_sql}")


def _write_run_results(path: Path, raw_records_var: str | None = None) -> Path:
    vars_dict = {"raw_records_path": raw_records_var} if raw_records_var else {}
    payload = {
        "metadata": {"dbt_version": "1.12.8", "generated_at": "2026-12-23T00:00:00Z"},
        "args": {"which": "build", "vars": vars_dict},
        "results": [
            {
                "unique_id": "test.healthbeauty.unique_mart_drug_labels_set_id.111",
                "status": "pass",
                "failures": 0,
            },
            {
                "unique_id": "test.healthbeauty.warn_malformed_raw_json_lines.222",
                "status": "warn",
                "failures": 1,
            },
        ],
    }
    path.write_text(json.dumps(payload), encoding="utf-8")
    return path


@unittest.skipUnless(
    HAS_DUCKDB,
    "duckdb is installed in .venv-dbt, skipped when running outside .venv-dbt",
)
class DuckDBIntegrationEvalsTests(unittest.TestCase):
    def test_fixture_duckdb_end_to_end_golden_set_and_json_report(self):
        with tempfile.TemporaryDirectory() as tmp_dir:
            tmp = Path(tmp_dir)
            db_path = tmp / "fixture_eval.duckdb"
            _build_temp_duckdb(db_path, FIXTURE_RAW)
            rr_path = _write_run_results(tmp / "run_results.json")
            out_json = tmp / "evals" / "fixture_report.json"

            stdout = io.StringIO()
            stderr = io.StringIO()
            code = main(
                [
                    "--fixture",
                    "--db-path",
                    str(db_path),
                    "--run-results",
                    str(rr_path),
                    "--format",
                    "json",
                    "--out",
                    str(out_json),
                ],
                stdout=stdout,
                stderr=stderr,
                today_fn=lambda: date(2026, 12, 23),
            )
            self.assertEqual(code, 0)
            self.assertEqual(stderr.getvalue(), "")

            report = json.loads(stdout.getvalue())
            self.assertEqual(report["overall_status"], "WARN")
            self.assertEqual(report["raw_summary"]["raw_nonempty_lines"], 14)
            self.assertEqual(report["raw_summary"]["raw_valid_json_lines"], 13)
            self.assertEqual(report["raw_summary"]["raw_malformed_json_lines"], 1)
            self.assertEqual(report["warehouse_metrics"]["stg_row_count"], 13)
            self.assertEqual(report["warehouse_metrics"]["mart_row_count"], 11)
            self.assertEqual(report["warehouse_metrics"]["missing_openfda_count"], 3)
            self.assertEqual(report["warehouse_metrics"]["missing_warnings_count"], 3)
            self.assertEqual(report["warehouse_metrics"]["unparsed_effective_date_count"], 1)
            self.assertEqual(report["warehouse_metrics"]["latest_ingest_date"], "2026-12-22")

            checks = {c["check_id"]: c for c in report["checks"]}
            self.assertEqual(checks["golden_set_cases"]["status"], "PASS")
            self.assertEqual(checks["golden_set_cases"]["details"]["passed_cases"], 8)
            self.assertEqual(checks["freshness_ingest_date"]["status"], "SKIP")
            self.assertEqual(checks["dbt_test_results"]["status"], "WARN")
            self.assertTrue(out_json.is_file())

    def test_freshness_warns_over_30_days_and_missing_duckdb_returns_1(self):
        with tempfile.TemporaryDirectory() as tmp_dir:
            tmp = Path(tmp_dir)
            raw_path = tmp / "old_records.jsonl"
            raw_path.write_text(
                json.dumps(
                    {
                        "source_id": "openfda_drug_label",
                        "record_key": "set-old-1:1",
                        "identity": {"set_id": "set-old-1", "version": "1"},
                        "source_url": "https://api.fda.gov/drug/label.json?limit=1&skip=0",
                        "fetched_at": "2026-10-01T10:00:00Z",
                        "ingest_date": "2026-10-01",
                        "payload_sha256": "a" * 64,
                        "payload": {
                            "id": "spl-old-1",
                            "set_id": "set-old-1",
                            "version": "1",
                            "effective_time": "20260915",
                            "openfda": {
                                "brand_name": ["FreshTest"],
                                "manufacturer_name": ["Old Labs"],
                                "product_type": ["HUMAN OTC DRUG"],
                                "route": ["TOPICAL"],
                            },
                            "warnings": ["External use only."],
                        },
                    }
                )
                + "\n",
                encoding="utf-8",
            )
            db_path = tmp / "old_eval.duckdb"
            _build_temp_duckdb(db_path, raw_path)
            rr_path = _write_run_results(tmp / "run_results.json", raw_records_var=str(raw_path))
            (rr_path).write_text(
                json.dumps(
                    {
                        "metadata": {
                            "dbt_version": "1.12.8",
                            "generated_at": "2026-10-01T10:05:00Z",
                        },
                        "args": {"which": "test", "vars": {"raw_records_path": str(raw_path)}},
                        "results": [
                            {
                                "unique_id": "test.healthbeauty.unique_mart_drug_labels_set_id.1",
                                "status": "pass",
                                "failures": 0,
                            }
                        ],
                    }
                ),
                encoding="utf-8",
            )

            stdout = io.StringIO()
            stderr = io.StringIO()
            code = main(
                [
                    "--raw-path",
                    str(raw_path),
                    "--db-path",
                    str(db_path),
                    "--run-results",
                    str(rr_path),
                    "--format",
                    "json",
                ],
                stdout=stdout,
                stderr=stderr,
                today_fn=lambda: date(2026, 12, 23),
            )
            self.assertEqual(code, 0)
            self.assertEqual(stderr.getvalue(), "")
            report = json.loads(stdout.getvalue())
            self.assertEqual(report["overall_status"], "WARN")
            checks = {c["check_id"]: c for c in report["checks"]}
            self.assertEqual(checks["jsonl_reconciliation"]["status"], "PASS")
            self.assertEqual(checks["missing_openfda_rate"]["status"], "PASS")
            self.assertEqual(checks["missing_warnings_rate"]["status"], "PASS")
            self.assertEqual(checks["freshness_ingest_date"]["status"], "WARN")
            self.assertEqual(checks["freshness_ingest_date"]["details"]["age_days"], 83)
            self.assertEqual(checks["dbt_test_results"]["status"], "PASS")

            missing_db = tmp / "missing.duckdb"
            err_missing = io.StringIO()
            code_missing = main(
                ["--raw-path", str(raw_path), "--db-path", str(missing_db)],
                stdout=io.StringIO(),
                stderr=err_missing,
            )
            self.assertEqual(code_missing, 1)
            self.assertIn("DuckDB database not found", err_missing.getvalue())
            self.assertFalse(missing_db.exists())

    def test_empty_and_corrupt_duckdb_return_exit_1_without_traceback(self):
        import duckdb

        with tempfile.TemporaryDirectory() as tmp_dir:
            tmp = Path(tmp_dir)
            raw_path = tmp / "records.jsonl"
            raw_path.write_text(
                json.dumps({"identity": {"set_id": "s-1", "version": "1"}}) + "\n",
                encoding="utf-8",
            )

            empty_db = tmp / "empty.duckdb"
            conn = duckdb.connect(str(empty_db))
            conn.close()

            err_empty = io.StringIO()
            code_empty = main(
                ["--raw-path", str(raw_path), "--db-path", str(empty_db)],
                stdout=io.StringIO(),
                stderr=err_empty,
            )
            self.assertEqual(code_empty, 1)
            self.assertIn("DuckDB read error", err_empty.getvalue())

            corrupt_db = tmp / "corrupt.duckdb"
            corrupt_db.write_text("not a duckdb file", encoding="utf-8")

            err_corrupt = io.StringIO()
            code_corrupt = main(
                ["--raw-path", str(raw_path), "--db-path", str(corrupt_db)],
                stdout=io.StringIO(),
                stderr=err_corrupt,
            )
            self.assertEqual(code_corrupt, 1)
            self.assertIn("DuckDB read error", err_corrupt.getvalue())


if __name__ == "__main__":
    unittest.main()
