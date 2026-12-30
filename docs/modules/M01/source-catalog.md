# M01 — Source Governance Catalog (`source-catalog`)

Module M01 manages the catalog of approved data sources (`src/infrastructure/sources/catalog.json`). Every M02 ingestion run passes through `require_approved_source()` and is blocked if the source is missing or not marked `approved`.

## Tier & Decision Conventions

- **`trust_tier`:**
  - `tier_1`: official health authority, government, or standardized medical database (FDA, NIH/NLM, WHO).
  - `tier_2`: domain literature or vetted secondary reference sources.
  - `tier_3`: unvetted open sources (never auto-approved).
- **`decision`:** `approved` (allowed to ingest), `pending` (under ToS review), `rejected` (blocked).

## Approved Source Profiles

### `openfda_drug_label` — openFDA Drug Product Labeling

| Field | Value |
|---|---|
| `source_id` | `openfda_drug_label` |
| Endpoint URL | `https://api.fda.gov/drug/label.json` |
| Terms of Use (ToS) | `https://open.fda.gov/terms/` |
| Terms summary | U.S. government open API (FDA Structured Product Labeling submissions). Allowed for research and data pipelines within published rate limits; data must not be relied upon for clinical or medical care decisions. |
| Rate limits | `240` requests/min; `1,000` requests/day (unauthenticated) or `120,000` requests/day (with `OPENFDA_API_KEY` env var); `limit <= 1000`, `skip <= 25000`. |
| Update frequency | `weekly` (public SPL weekly updates). |
| Trust tier (`trust_tier`) | `tier_1` |
| Decision (`decision`) | `approved` |
| Record identity key | `("set_id", "version")` (`payload_sha256` verifies content integrity; `id` and `effective_time` remain in the raw payload). |

## Adding Future Sources

When adding a new source (`PubMed`, `MedlinePlus`, `WHO`), add an entry in `src/infrastructure/sources/catalog.json` with HTTPS URLs, ToS summary, rate limits, update frequency, and record identity fields, then verify with:

```powershell
py -m unittest tests.test_source_governance -v
```
