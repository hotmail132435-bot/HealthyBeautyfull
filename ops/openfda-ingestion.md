# Local Operations — M01–M02 openFDA Drug Label Ingestion

This runbook documents local Windows PowerShell commands for the `M01`–`M02` slice. For scheduled weekly Docker orchestration (`M07`), see [openfda-orchestration.md](openfda-orchestration.md).

## Data Source & Terms of Use

- **Data source:** openFDA — Drug Product Labeling API (`https://api.fda.gov/drug/label.json`), provided by the U.S. Food and Drug Administration (U.S. FDA).
- **Terms URL:** `https://open.fda.gov/terms/`
- **Official openFDA notice:**

> "Do not rely on openFDA to make decisions regarding medical care. Always speak to your health provider about the risks and benefits of FDA-regulated products."

## Inspect Source Governance Catalog (M01)

```powershell
py -m src.interfaces.cli sources list
py -m src.interfaces.cli sources show openfda_drug_label
```

## Fetch Raw JSONL Records (M02)

Default `--limit 100` (allowed range `1` to `500`), stored under `data/raw/openfda_drug_label/`. Optional `--sort` (`effective_time:desc`, `effective_time:asc`) and `--http-max-attempts` (`1`–`5`, default `3`) control API sort order and HTTP retries:

```powershell
py -m src.interfaces.cli ingest --source openfda_drug_label
py -m src.interfaces.cli ingest --source openfda_drug_label --limit 250 --sort effective_time:desc
```

Optional API key via environment variable to raise the daily quota from `1,000` to `120,000` requests/day (never saved in code or persisted URLs):

```powershell
$env:OPENFDA_API_KEY = "your-openfda-api-key"
py -m src.interfaces.cli ingest --source openfda_drug_label --limit 100
```

Outputs saved in `data/raw/openfda_drug_label/` (excluded in `.gitignore` and `.dockerignore`):
- `records.jsonl`: one raw record per line preserving `payload`, `source_url` (with `api_key` redacted), `fetched_at`, `identity` (`set_id`, `version`), and `payload_sha256`.
- `index.json`: `(set_id, version)` identity and content-hash index ensuring idempotent re-runs without duplicate records.
- `manifests/*.json`: per-run counts (`records_fetched`, `records_written`, `records_skipped_duplicate`).

## Offline Tests & Lint

```powershell
py -m unittest discover -s tests -v
.venv\Scripts\ruff.exe check .
```
