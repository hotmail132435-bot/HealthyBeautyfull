# Evaluations (`evals/`)

Independent Python data quality checks for the `openFDA` vertical slice (`M02` -> `dbt` `M03–M05`), complementing `dbt test` without duplicating its assertions.

## Check Scope

- **Raw JSONL vs DuckDB reconciliation:** Counts non-empty lines, valid JSON lines, malformed JSON lines, and distinct `set_id` values in JSONL, then compares them against `stg_openfda_drug_labels` and `mart_drug_labels` (`FAIL` on mismatch or empty mart; `WARN` when malformed JSON lines are skipped).
- **Missingness & unparsed date rates:** Reports counts and percentages for records missing `openfda` metadata, missing `warnings`, or with unparsed `effective_time_raw` (`WARN` when `> 0`).
- **Freshness:** Displays `MAX(ingest_date)` from `mart_drug_labels` and raises `WARN` (never `FAIL`) when older than `30` days; disabled automatically with `--fixture`.
- **Offline golden set (`golden-set/`):** [openfda_drug_labels_expected.json](golden-set/openfda_drug_labels_expected.json) specifies `8` edge cases and expected counts (`14` -> `13` -> `11`) derived manually from `tests/fixtures/openfda_dbt_sample.jsonl` (`FAIL` on any mismatch).
- **`dbt test` summary:** Reads `dbt/target/run_results.json` to report `pass` / `warn` / `fail` / `error` / `skipped` / `not_executed` counts in the same report (`FAIL` if any test fails, errors, or is skipped, or any model fails or errors; `WARN` by default if `run_results.json` is missing, comes from `dbt compile`, contains unexecuted tests, or records `0` tests).

## Quick Run via `.venv-dbt`

Run on the offline fixture (after `dbt build --project-dir dbt --profiles-dir dbt`):

```powershell
.venv-dbt\Scripts\python.exe -m evals.data_quality --fixture
```

Add `--strict` for CI or release gates so missing `run_results.json`, `dbt compile` (unexecuted `status="success"` test entries), or `0` recorded dbt tests return `FAIL` (exit code `1`) instead of `WARN` (exit code `0`), while preserving `WARN` on intentional fixture warning tests and data thresholds:

```powershell
.venv-dbt\Scripts\python.exe -m evals.data_quality --fixture --strict
```

Run on live warehouse data in `data/warehouse/healthbeauty.duckdb` and write JSON to `data/evals/` (rebuild first with `--vars` pointing to `data/raw/openfda_drug_label/records.jsonl`; a warehouse built from the fixture fails reconciliation):

```powershell
.venv-dbt\Scripts\python.exe -m evals.data_quality --format json --out data\evals\openfda_eval.json
```

See [ops/openfda-evals.md](../ops/openfda-evals.md) for the full workflow alongside `dbt build` / `dbt test`.
