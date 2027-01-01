# Operations — M07 Scheduled Pipeline Orchestration (Docker on Windows)

Runbook for running the automated `openFDA` pipeline (`ingest` -> `dbt build` -> `evals.data_quality --strict`) using `supercronic` (`v0.2.52`) inside Docker on Windows.

## Important Windows & Operational Notes

- **Auto-start on Windows:** Enable **"Start Docker Desktop when you sign in"** in Docker Desktop Settings so the scheduled `orchestrator` container resumes automatically after Windows reboots.
- **No automatic catch-up:** `supercronic` triggers only while Docker Desktop and the `orchestrator` container are running at the scheduled minute (`0 20 * * 1` — Mondays `20:00` `Asia/Ho_Chi_Minh`). If the machine was off at that time, run `run-once` manually to catch up.
- **Do not run host `dbt` against container data concurrently:** Docker uses dedicated named volumes (`healthbeauty-raw`, `healthbeauty-warehouse`, `healthbeauty-dbt-target`) while bind-mounting `./data/ops` to the Windows host. Do not share or run host `.venv-dbt` commands against the container's warehouse concurrently.
- **Secrets & webhook:** Place optional `OPENFDA_API_KEY` and `ALERT_WEBHOOK_URL` (`https://` only; disabled by default) in gitignored `.env` (copy from [`.env.example`](../.env.example)). Neither secret is ever written to logs or alerts.

## 1. Build & Start Scheduled Pipeline (`profiles: ["pipeline"]`)

The `orchestrator` service uses the `pipeline` profile so `docker compose up` for the Project Map web app stays isolated.

```powershell
docker compose --profile pipeline config
docker compose --profile pipeline build orchestrator
docker compose --profile pipeline up -d orchestrator
docker compose --profile pipeline logs -f orchestrator
```

Stop the scheduler without removing data volumes:

```powershell
docker compose --profile pipeline stop orchestrator
```

## 2. Run One-Off Executions (`run-once` / Manual Catch-Up)

Run against the offline fixture (no external API call):

```powershell
docker compose --profile pipeline run --rm orchestrator run-once --fixture
```

Run one live execution (`sort=effective_time:desc`, `--limit 100`):

```powershell
docker compose --profile pipeline run --rm orchestrator run-once
```

## 3. Outputs on Windows (`./data/ops/`)

- `data/ops/logs/*.json`: per-run structured summary (`run_id`, step attempts, `records_written`, duration); files older than `90` days (`ORCH_LOG_RETENTION_DAYS`) are pruned automatically.
- `data/ops/alerts/*_alert.json`: created on `FAILED` runs alongside `stderr` alerts (never includes `OPENFDA_API_KEY` or `ALERT_WEBHOOK_URL`).
- `data/ops/evals/latest_openfda_eval.json` and timestamped JSON reports from `evals.data_quality --strict`.

## 4. Policies, Timeouts & Exit Codes

- **Non-overlapping retries:** `ingest` runs with `--http-max-attempts 1` so `HttpClientError` delegates retries (`max_retries=2`, `30s`/`60s` backoff, respecting `Retry-After <= 60s`) to the orchestrator (`<= 3` total API attempts per failed request). `dbt build` retries up to `2` times (`30s`/`60s`). `evals --strict` `FAIL`, step timeouts, `HTTP 400`/`404`, and governance/content conflicts do not retry (`0` retries).
- **Step timeouts:** `ORCH_INGEST_TIMEOUT_SECONDS=600`, `ORCH_DBT_TIMEOUT_SECONDS=1800`, `ORCH_EVALS_TIMEOUT_SECONDS=600`. On timeout, the child process is killed, the run is marked `FAILED`, an alert is emitted, and the lock is released.
- **Run lock:** Uses OS non-blocking `flock` on the Linux warehouse volume as the sole locking authority; concurrent runs always exit with `SKIPPED_LOCKED`.

| Status | Exit Code | Behavior |
|---|---|---|
| `SUCCESS` | `0` | All 3 steps succeeded; `evals --strict` returned `PASS` |
| `WARN` | `0` | Pipeline succeeded; `evals --strict` returned `WARN` (expected on fixture/sparse live metadata) |
| `SKIPPED_LOCKED` | `0` | Another run holds OS `flock`; warning logged to `stderr` and run log |
| `FAILED` | `1` | Step failed after retries, timed out, or failed `evals --strict`; alert emitted |
| `CONFIG_ERROR` / Configuration error | `2` | Invalid CLI flag, env number, `ALERT_WEBHOOK_URL`, invalid 5-field `ORCH_SCHEDULE_CRON`, or missing `python`/`dbt` executable (preflight and launch `FileNotFoundError` write a log and alert before exiting) |
