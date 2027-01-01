# Local Operations — Data Quality Evaluations (`evals/`)

Local Windows PowerShell runbook for the `evals/` slice (uses `.venv-dbt` with `duckdb` and `dbt-duckdb` installed).

## 1. Run Against Offline Fixture

Build DuckDB from `tests/fixtures/openfda_dbt_sample.jsonl` and run `evals` with `golden-set/` verification (disables the `30`-day freshness check):

```powershell
.venv-dbt\Scripts\dbt.exe build --project-dir dbt --profiles-dir dbt
.venv-dbt\Scripts\python.exe -m evals.data_quality --fixture
.venv-dbt\Scripts\python.exe -m evals.data_quality --fixture --strict
```

Expected: `overall_status = WARN` (the fixture intentionally includes `1` malformed JSON line and `1` `effective_time="2025"` record, plus `2` `dbt` warnings), `golden_set_cases = PASS`, exit code `0`. Adding `--strict` preserves `WARN` (exit code `0`) for those intentional fixture warnings while failing (`exit 1`) if `dbt` tests did not run (`missing run_results.json`, `dbt compile`, unexecuted test nodes, or `0` tests).

## 2. Run Against Live Data (`data/raw/` & `data/warehouse/`)

Build DuckDB from `data/raw/openfda_drug_label/records.jsonl` and run `evals` (enables the `30`-day freshness check on `MAX(ingest_date)`):

```powershell
.venv-dbt\Scripts\dbt.exe build --project-dir dbt --profiles-dir dbt --vars '{"raw_records_path": "data/raw/openfda_drug_label/records.jsonl"}'
.venv-dbt\Scripts\python.exe -m evals.data_quality
```

Save a JSON report to gitignored `data/evals/`:

```powershell
.venv-dbt\Scripts\python.exe -m evals.data_quality --format json --out data\evals\openfda_eval.json
```

Exit codes: `0` on `PASS` or `WARN`; `1` on `FAIL` (reconciliation mismatch, `golden-set` failure, JSON/DuckDB read errors, failed/errored/skipped `dbt` tests, or unexecuted `dbt` tests under `--strict`: missing `run_results.json`, `dbt compile`, partial unexecuted test entries, or `0` recorded tests).

## 3. Run Automated Tests

- Standard environment and CI `validate` job (`53/57` run without `duckdb`; `test_integration_duckdb_evals.py` and the DuckDB end-to-end test in `test_orchestration.py` are skipped with a reason):

```powershell
py -m unittest discover -s tests -v
```

- `.venv-dbt` / CI `dbt-evals` job (runs all `57` unit, orchestration, and DuckDB integration tests):

```powershell
.venv-dbt\Scripts\python.exe -m unittest discover -s tests -v
.venv\Scripts\ruff.exe check .
```
