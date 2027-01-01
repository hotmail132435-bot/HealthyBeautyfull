# HealthBeauty

[![HealthBeauty CI/CD](https://github.com/hotmail132435-bot/HealthyBeautyfull/actions/workflows/ci-cd.yml/badge.svg?branch=main)](https://github.com/hotmail132435-bot/HealthyBeautyfull/actions/workflows/ci-cd.yml) · **Live demo:** [https://healthbeauty-demo.vuthanhlong.workers.dev](https://healthbeauty-demo.vuthanhlong.workers.dev) ([setup runbook](ops/openfda-demo.md))

HealthBeauty is a medical and skincare data engineering project built around two working components: an end-to-end `openFDA` drug product labeling vertical slice (`src/` ingestion -> `dbt-duckdb` transformations -> `evals/` data quality checks, automated via `M07` Docker orchestration with `supercronic` + `run-once`) and a 16-module roadmap tracker (`backend/` + `frontend/`). The data slice ingests public labeling records from the [openFDA Drug Product Labeling API](https://api.fda.gov/drug/label.json) under [openFDA Terms](https://open.fda.gov/terms/) (U.S. FDA open data for research and data pipelines; not for clinical or medical care decisions), stores immutable raw JSONL records with SHA-256 checksums, models them in DuckDB, and verifies reconciliation, completeness, freshness, and golden-set outputs.

## Architecture

```mermaid
flowchart LR
    CRON["supercronic v0.2.52<br/>0 20 * * 1 (Asia/Ho_Chi_Minh)"] --> ORCH["orchestrator run-once<br/>OS lock, retries, alerts"]
    API["openFDA Drug Label API<br/>(api.fda.gov/drug/label.json)"] --> SRC["src/ M01-M02 Ingestion<br/>governance gate, rate limiter, retry"]
    ORCH --> SRC
    SRC --> RAW["data/raw/openfda_drug_label/<br/>records.jsonl + index.json + manifests"]
    FIX["tests/fixtures/<br/>openfda_dbt_sample.jsonl"] -. "default dbt var" .-> STG
    ORCH --> STG
    RAW -- "--vars raw_records_path" --> STG["dbt staging (DuckDB view)<br/>stg_openfda_drug_labels"]
    STG --> MART["dbt mart (DuckDB table)<br/>mart_drug_labels"]
    MART --> DBTTEST["dbt test<br/>schema + 6 singular tests"]
    RAW --> EVAL["evals.data_quality --strict<br/>reconciliation, rates, freshness, golden set"]
    MART --> EVAL
    ORCH --> EVAL
    DBTTEST -- "dbt/target/run_results.json" --> EVAL
    ORCH --> OPS["data/ops/<br/>logs, alerts, eval JSON"]
    EVAL --> OPS
```

Alongside the `openFDA` data slice, `backend/server.py` serves a Python + SQLite roadmap API (`/api/modules`, `/api/health`) and static frontend assets from `frontend/dist/`.

## Data Model (`dbt/` + DuckDB)

- **`stg_openfda_drug_labels`** (`view` in [stg_openfda_drug_labels.sql](dbt/models/staging/stg_openfda_drug_labels.sql)): Grain is `1 row = 1 valid ingested SPL label version` (`record_key`). Reads newline-delimited JSON with `ignore_errors=true` and `payload JSON`, extracts `set_id`, numeric `version_num`, parsed `effective_date` (`YYYYMMDD`), `openfda` fields, and sets `has_openfda_metadata` and `has_warnings` without dropping sparse labels.
- **`mart_drug_labels`** (`table` in [mart_drug_labels.sql](dbt/models/marts/mart_drug_labels.sql)): Grain is `1 row = 1 distinct set_id` (latest ingested version, SCD Type 1), ordered by `version_num DESC NULLS LAST, effective_date DESC NULLS LAST, fetched_at DESC, record_key DESC`. Computes `label_version_count` and normalizes missing or blank `manufacturer_name`, `product_type`, and `route` values to `'unknown'`.

```mermaid
erDiagram
    RAW_JSONL_RECORDS ||--o| STG_OPENFDA_DRUG_LABELS : "parsed (ignore_errors=true)"
    STG_OPENFDA_DRUG_LABELS }|--|| MART_DRUG_LABELS : "deduped to latest set_id"

    RAW_JSONL_RECORDS {
        string record_key PK
        string source_id
        struct identity "set_id, version"
        string source_url
        string fetched_at
        string ingest_date
        string payload_sha256
        json payload
    }

    STG_OPENFDA_DRUG_LABELS {
        varchar record_key PK
        varchar set_id
        varchar version
        integer version_num
        date effective_date
        boolean has_openfda_metadata
        boolean has_warnings
        timestamp fetched_at
        date ingest_date
    }

    MART_DRUG_LABELS {
        varchar drug_label_sk PK
        varchar set_id UK
        varchar latest_record_key FK
        varchar latest_version
        integer latest_version_num
        bigint label_version_count
        varchar manufacturer_name
        varchar product_type
        varchar route
        bigint substance_count
        boolean has_openfda_metadata
        boolean has_warnings
        date ingest_date
    }
```

## How to Run From a Fresh Clone

### Prerequisites

- `Python 3.13+` (tested locally on `3.15.3` for app/ingestion and `3.13.17` for `.venv-dbt` because `dbt-duckdb` targets Python `<= 3.13`)
- `Node.js 22+` (for frontend build, dev proxy, and Biome lint)
- `Docker` (optional, for containerized Project Map execution and `M07` scheduled `orchestrator` service under `--profile pipeline`)
- Optional `OPENFDA_API_KEY` environment variable (raises daily openFDA limit from `1,000` to `120,000` requests/day; never committed or logged)
- Optional `ALERT_WEBHOOK_URL` environment variable (`https://` URL for `FAILED` pipeline alerts in `M07`; disabled by default and never written to logs or alert files)

### 1. Install Dev Linters & Frontend Tools

```powershell
py -m venv .venv
.venv\Scripts\python.exe -m pip install --upgrade pip
.venv\Scripts\python.exe -m pip install --group dev
npm ci
```

*Note: `--group dev` requires `pip >= 25.1` (`pyproject.toml` pins `ruff==0.17.8`; `package.json` pins `@biomejs/biome` `2.6.11`).*

### 2. Ingest `openFDA` Drug Labels (`src/`)

```powershell
py -m src.interfaces.cli sources list
py -m src.interfaces.cli sources show openfda_drug_label
py -m src.interfaces.cli ingest --source openfda_drug_label --limit 100
```

Outputs are written to gitignored `data/raw/openfda_drug_label/` (`records.jsonl`, `index.json`, `manifests/*.json`). Optional flags `--sort` (`effective_time:desc`, `effective_time:asc`) and `--http-max-attempts` (`1`–`5`, default `3`) control sorting and HTTP retries. Re-running skips existing `(set_id, version)` pairs (`records_written = 0`) and raises an error if content hashes conflict. See [ops/openfda-ingestion.md](ops/openfda-ingestion.md).

### 3. Build & Test `dbt` Models in DuckDB (`dbt/`)

Create the Python 3.13 `dbt` virtual environment once (`DBT_DUCKDB_PATH` defaults to `data/warehouse/healthbeauty.duckdb`):

```powershell
& "$env:LOCALAPPDATA\Python\pythoncore-3.13-64\python.exe" -m venv .venv-dbt
.venv-dbt\Scripts\python.exe -m pip install --upgrade pip
.venv-dbt\Scripts\python.exe -m pip install -r dbt\requirements.txt
New-Item -ItemType Directory -Force -Path data\warehouse | Out-Null
```

Build from the offline fixture (`tests/fixtures/openfda_dbt_sample.jsonl`):

```powershell
.venv-dbt\Scripts\dbt.exe build --project-dir dbt --profiles-dir dbt
```

See [dbt/README.md](dbt/README.md) for schema and test details.

### 4. Run Data Quality & Golden-Set Evals (`evals/`)

Each `dbt build` overwrites the same DuckDB file and `dbt/target/run_results.json`, so run the eval that matches the latest build. Check the fixture build from step 3:

```powershell
.venv-dbt\Scripts\python.exe -m evals.data_quality --fixture
.venv-dbt\Scripts\python.exe -m evals.data_quality --fixture --strict
```

Then rebuild from the `records.jsonl` ingested in step 2 and check it:

```powershell
.venv-dbt\Scripts\dbt.exe build --project-dir dbt --profiles-dir dbt --vars '{"raw_records_path": "data/raw/openfda_drug_label/records.jsonl"}'
.venv-dbt\Scripts\python.exe -m evals.data_quality --format json --out data\evals\openfda_eval.json
```

Expected exit code is `0` for `PASS` or `WARN` (e.g. non-zero missing metadata rates or the intentional malformed fixture line) and `1` for `FAIL` (count mismatch, golden-set mismatch, failed/errored/skipped dbt tests, DuckDB read errors, or unexecuted dbt tests when `--strict` is passed). Under `--strict`, intentional fixture warnings and missingness thresholds remain `WARN` (exit `0`), while missing `run_results.json`, `dbt compile`, partial unexecuted test nodes, or `0` recorded tests return `FAIL` (exit `1`). See [ops/openfda-evals.md](ops/openfda-evals.md).

### 5. Run Scheduled Orchestration in Docker (`M07`, Optional)

Copy `.env.example` to `.env` if setting optional `OPENFDA_API_KEY`, `ORCH_SCHEDULE_CRON` (default `0 20 * * 1`, Mondays `20:00` `Asia/Ho_Chi_Minh`), or `ALERT_WEBHOOK_URL`:

```powershell
Copy-Item .env.example .env
docker compose --profile pipeline config
docker compose --profile pipeline build orchestrator
```

Run one isolated fixture pass (`--fixture`) or a live catch-up pass (`sort=effective_time:desc`, `--limit 100`), or start the background scheduler:

```powershell
docker compose --profile pipeline run --rm orchestrator run-once --fixture
docker compose --profile pipeline run --rm orchestrator run-once
docker compose --profile pipeline up -d orchestrator
docker compose --profile pipeline logs -f orchestrator
```

Outputs (`logs/*.json`, `alerts/*_alert.json`, `evals/latest_openfda_eval.json`) appear on the host under `./data/ops/`, while `data/raw`, `data/warehouse`, and `dbt/target` stay in Docker named volumes. Note: `supercronic` does not automatically catch up missed runs if Docker Desktop or Windows was off at the scheduled minute (run `run-once` manually to catch up), and do not run host `.venv-dbt` commands concurrently against the container's warehouse. See [ops/openfda-orchestration.md](ops/openfda-orchestration.md).

### 6. Run the Project Map Web App (`backend/` + `frontend/`)

Build the static frontend and run backend + dev proxy in two terminals:

```powershell
npm run build
py -m backend.server
```

```powershell
npm run dev
```

- Dev UI with API proxy: `http://localhost:5173` (Node dev server proxies `/api` to Python on `:8000`)
- Built static UI + API: `http://localhost:8000` (health check at `/api/health`)
- Read-only static demo build (no backend/live data; optional `--summary`): `node scripts/build.mjs --demo` + `npx --yes wrangler@4.177.0 dev` (see [ops/openfda-demo.md](ops/openfda-demo.md))
- Docker Compose: `docker compose up --build` -> `http://localhost:8080` (stores SQLite state in volume `healthbeauty-state`)

Roadmap module statuses in [modules.json](frontend/src/modules.json):

| Status | Definition | Modules |
|---|---|---|
| `draft` | No code implemented yet | `M08`–`M15` (`8`) |
| `active` | Runnable code with tests; under active development | `M00`–`M07` (`8`) |
| `frozen` | Complete and locked | — (`0`) |

### 7. Run Tests & Linters

```powershell
py -m unittest discover -s tests -v
.venv-dbt\Scripts\python.exe -m unittest discover -s tests -v
npm test
npm run build
.venv\Scripts\ruff.exe check .
npm run lint
```

## Data Quality & Verification Summary

- **Automated verification commands** (live pass/fail status shown in the CI badge above):
  - Stdlib Python unit/API/CLI/orchestration suite: `py -m unittest discover -s tests -v`
  - Full Python + DuckDB integration suite: `.venv-dbt\Scripts\python.exe -m unittest discover -s tests -v`
  - Node roadmap, dev server, demo build, CSP & UI suite: `npm test`
  - Static frontend & demo builds: `npm run build` and `node scripts/build.mjs --demo`
  - Linters: `.venv\Scripts\ruff.exe check .` and `npm run lint`
- **`dbt` tests:** `.venv-dbt\Scripts\dbt.exe test --project-dir dbt --profiles-dir dbt` runs column schema tests across `stg_openfda_drug_labels` and `mart_drug_labels` plus singular tests in `dbt/tests/` (verifying distinct `set_id` counts, latest version selection, non-blank mart slices, zero leaked `api_key` values in `source_url`, malformed JSON line warnings, and unparsed `effective_time` warnings).
- **Latest observed `evals.data_quality` measurements:**
  - **Offline fixture** (`tests/fixtures/openfda_dbt_sample.jsonl`): `14` non-empty lines -> `13` valid JSON (`1` malformed line skipped with warning) -> `13` staging rows -> `11` mart rows, `golden_set_cases` `PASS`, intentional fixture warnings remain `WARN` (exit `0`).
  - **Live `openFDA` sample (local host, `2026-12-22`):** `data/raw/openfda_drug_label/records.jsonl` (`100` labels) -> `100` staging -> `100` mart (`0` malformed lines, `0` unparsed `effective_date`), `70/100 (70.0%)` missing `openfda` metadata (`WARN`), `18/100 (18.0%)` missing `warnings` (`WARN`), freshness `latest_ingest_date=2026-12-22` (`<= 30d` threshold), `dbt_test_results` `PASS`.
  - **Live `openFDA` sample via `M07` Docker `orchestrator run-once` (`2026-12-30`, `sort=effective_time:desc`):** `100` new labels ingested -> `100` staging -> `100` mart (`4/100` `4.0%` missing `openfda`, `13/100` `13.0%` missing `warnings`, `0/100` unparsed `effective_date`, `dbt_test_results` `PASS`, `41.619s`).

## CI/CD Pipeline

[.github/workflows/ci-cd.yml](.github/workflows/ci-cd.yml) runs `validate` and `dbt-evals` in parallel on pull requests, pushes to `main` or `v*` tags, or manual dispatch, then gates `publish` and `deploy-demo` on both jobs passing:

```mermaid
flowchart LR
    TRIG["PR / push (main, v*) / dispatch"] --> VAL["validate<br/>ruff, biome lint, stdlib Python tests,<br/>npm test & build, docker build"]
    TRIG --> DBT["dbt-evals<br/>Python & DuckDB tests, dbt build,<br/>evals --fixture --strict, demo_summary"]
    VAL --> PUB["publish (push to main / v*)<br/>push image to ghcr.io"]
    DBT --> PUB
    VAL --> DEP["deploy-demo (push to main only)<br/>build --demo --summary, wrangler-action,<br/>post-deploy smoke test"]
    DBT --> DEP
```

## Key Design Decisions & Trade-Offs

- **Local DuckDB (`dbt-duckdb`) instead of a Dockerized Postgres service:** Zero local server setup and about 2s to build both models on the 100-label sample (measured locally); switching to Postgres later means changing `dbt/profiles.yml`, loading raw records into a table, and rewriting DuckDB-specific SQL (`read_json`, `json_extract_string`, `try_strptime`).
- **`payload JSON` + `ignore_errors=true` in staging instead of inferred structs:** Prevents schema-inference failures when `openfda: {}` is empty and avoids pipeline crashes on corrupted JSONL lines, while pairing with a dbt `warn` test and Python JSONL reconciliation so skipped lines stay visible.
- **SCD Type 1 mart (`mart_drug_labels`) instead of a Type 2 history table:** Keeps `1` row per `set_id` with `label_version_count` for fast downstream lookup and evals, while raw JSONL and `stg_openfda_drug_labels` retain all historical versions.
- **Isolated `.venv-dbt` alongside standard Python tests:** Keeps the core Python suite dependency-free so the CI `validate` job runs stdlib tests without DuckDB, while the CI `dbt-evals` job (and `.venv-dbt` locally) installs `dbt/requirements.txt` to run DuckDB SQL integration tests, `dbt build`, and `evals.data_quality --fixture --strict`.
- **`supercronic` (`v0.2.52`) + single `run-once` Python runner with OS `flock` instead of Airflow:** Keeps container resource overhead small on Windows Docker Desktop (`profiles: ["pipeline"]`), prevents overlapping HTTP/orchestrator retries (`--http-max-attempts 1`, max `3` API attempts/request), isolates raw/DuckDB data in named volumes while bind-mounting `./data/ops/`, and trades off automatic missed-run catchup when Docker is stopped.

## Limits & Next Steps

- `M01`–`M07` (`openFDA` vertical slice + scheduled Docker orchestration) and the Project Map app are implemented; `M08`–`M11` (`llm-gateway`, `knowledge-retrieval`, `agents-tools`, `verification-evals`), `M12`–`M14` (`analytics-reasoning`, `serving`, `safety-compliance`), `M15` (`platform-ops`), and additional sources (`PubMed`, `MedlinePlus`, `WHO`) remain unimplemented.
- CI runs offline against `tests/fixtures/openfda_dbt_sample.jsonl` in [.github/workflows/ci-cd.yml](.github/workflows/ci-cd.yml) without live `openFDA` API calls or secrets.
- `supercronic` does not run missed schedules after machine/Docker downtime; run `docker compose --profile pipeline run --rm orchestrator run-once` to catch up manually.
- Next planned milestone: RAG/LLM indexing and gateway (`M08`–`M09`) on top of `mart_drug_labels`.

## Repository Layout

- `src/`: `M01`–`M02` and `M07` source governance catalog, `openFDA` connector, idempotent JSONL raw store, OS run lock, pipeline orchestrator, and CLIs.
- `dbt/`: `M03`–`M05` DuckDB models (`stg_openfda_drug_labels`, `mart_drug_labels`) and data tests.
- `evals/`: `M06` Python data quality reconciliation, completeness, freshness, and golden-set verifier.
- `ops/`: Local CLI, Docker orchestration, and demo hosting runbooks (`openfda-ingestion.md`, `openfda-evals.md`, `openfda-orchestration.md`, `openfda-demo.md`).
- `backend/`, `frontend/`, `scripts/`: Project Map API (SQLite), web UI, Node dev proxy, static build scripts, and orchestrator container entrypoint.
- `wrangler.jsonc`, `Dockerfile`, `Dockerfile.orchestrator`, `compose.yaml`, `.env.example`: Cloudflare Workers Static Assets config (`frontend/dist-demo`), container definitions, and Compose profile (`pipeline`).
- `tests/`: Python unit/integration suites and test fixtures (`tests/fixtures/`).
- `docs/`, `skills/`: `M01` source catalog, planned docs layout, and skill catalog skeleton.
