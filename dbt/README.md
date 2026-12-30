# dbt — openFDA Data Transformations (M03–M05)

Data flows one way: JSONL (`data/raw/` or fixture) -> `models/staging/` -> `models/marts/`.

## Structure

- `dbt_project.yml`: configures project `healthbeauty` with default `raw_records_path` pointing to `tests/fixtures/openfda_dbt_sample.jsonl`.
- `profiles.yml`: `duckdb` profile reading the database path from `env_var('DBT_DUCKDB_PATH', 'data/warehouse/healthbeauty.duckdb')` (never store credentials directly in this file).
- `requirements.txt`: pins `dbt-core==1.12.8` and `dbt-duckdb==1.12.0`.
- `models/staging/stg_openfda_drug_labels.sql` (`view`): grain is **1 valid SPL record (`record_key`)**; reads JSONL with `ignore_errors=true`, parses `effective_date`, sets `has_openfda_metadata` and `has_warnings` without dropping records that omit `openfda`.
- `models/marts/mart_drug_labels.sql` (`table`): grain is **1 latest drug label per `set_id`** (`SCD Type 1`, with `label_version_count`); normalizes `NULL`/blank slice columns (`manufacturer_name`, `product_type`, `route`) to `'unknown'`.
- `tests/`: checks `set_id` count alignment, latest version selection, non-blank mart slices, zero `api_key` values in `source_url`, and two warning tests for malformed JSON lines and unparsed `effective_time` values.

## Setup `.venv-dbt` (Python 3.13 on Windows)

Because the default `py` launcher on Windows may point to Python 3.15 (unsupported by `dbt`), create an isolated Python 3.13 virtual environment:

```powershell
& "$env:LOCALAPPDATA\Python\pythoncore-3.13-64\python.exe" -m venv .venv-dbt
.venv-dbt\Scripts\python.exe -m pip install --upgrade pip
.venv-dbt\Scripts\python.exe -m pip install -r dbt\requirements.txt
.venv-dbt\Scripts\python.exe --version
.venv-dbt\Scripts\dbt.exe --version
```

## Run & Test Locally

Create the local DuckDB output directory (first time only):

```powershell
New-Item -ItemType Directory -Force -Path data\warehouse | Out-Null
```

1. **Run offline against the fixture (`tests/fixtures/openfda_dbt_sample.jsonl`):**

```powershell
.venv-dbt\Scripts\dbt.exe debug --project-dir dbt --profiles-dir dbt
.venv-dbt\Scripts\dbt.exe build --project-dir dbt --profiles-dir dbt
```

2. **Run against live ingested data from M02 (`data/raw/openfda_drug_label/records.jsonl`):**

```powershell
.venv-dbt\Scripts\dbt.exe build --project-dir dbt --profiles-dir dbt --vars '{"raw_records_path": "data/raw/openfda_drug_label/records.jsonl"}'
```
