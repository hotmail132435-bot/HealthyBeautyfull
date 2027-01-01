# Static Demo Operations (`wrangler.jsonc` + Cloudflare Workers Static Assets)

Runbook for deploying the read-only Project Map demo (`frontend/dist-demo/`) to Cloudflare Workers Static Assets (`*.workers.dev`) without running a Worker script, Python backend, or live `openFDA` data.

> **Complete Sections 1–3 BEFORE merging to `main`.**
> Because the CI token uses an Account API Token with the **Editor** role scoped strictly to a single Worker (`healthbeauty-demo`), Cloudflare **cannot** create a brand-new Worker on the first CI run. Sections 1–3 must be finished before the PR merges to `main`, or the `deploy-demo` job will fail with Cloudflare API authentication/missing-worker errors.

---

## 1. Create Worker `healthbeauty-demo` and Enable `workers.dev` *(Required before merge)*

1. Sign in to the [Cloudflare Dashboard](https://dash.cloudflare.com/) and select your target **Account**.
2. In the left sidebar, open **Workers & Pages**.
3. If this account does not yet have a `workers.dev` subdomain configured, inspect **Your subdomain** on the **Workers & Pages** overview and set your `<account-subdomain>.workers.dev` subdomain.
4. Click **Create application** (or **Create** -> **Workers**).
5. Choose **Start with Hello World!**.
6. Set the Worker name to `healthbeauty-demo` (must match `"name"` in [wrangler.jsonc](../wrangler.jsonc)) and click **Deploy**.
   - *(The first `deploy-demo` GitHub Actions run replaces this placeholder with pure Static Assets from `frontend/dist-demo/` because `wrangler.jsonc` omits `"main"`.)*
7. Open the newly created **`healthbeauty-demo`** Worker -> **Settings** -> **Domains & Routes** and verify that **`workers.dev`** is **Enabled** (`healthbeauty-demo.<account-subdomain>.workers.dev`).

*(Alternative CLI bootstrap instead of the Dashboard clicks above: after building `frontend/dist-demo/` locally, run `npx wrangler@4.177.0 login` and `npx wrangler@4.177.0 deploy` once under an interactive account session.)*

---

## 2. Create Scoped Account API Token (`Editor`, 1 Worker) *(Required before merge)*

Use an **Account API Token** under **Manage account** (rather than a personal User API Token under **My Profile**) so CI credentials stay tied to the account.

1. In the Cloudflare Dashboard (account view), open **Manage account** -> **Account API tokens** (or **Manage account** -> **Settings** -> **Access management** -> **Account API tokens**).
2. Click **Create token** -> select **Create Custom Token** (**Get started** / **Start from scratch**).
3. Set **Token name** to `healthbeauty-demo-ci-deploy`.
4. Under **Permissions**, configure minimal permissions per the official Cloudflare Workers Authorization and Wrangler GitHub Actions docs:
   - Row 1: **Workers** -> **Individual Workers** -> **Editor** *(cannot create or delete Workers; can deploy updates to the selected Worker)*.
     - *(If the Dashboard custom policy selector shows **Workers Scripts** -> **Edit**, use **Account** -> **Workers Scripts** -> **Edit** and restrict resources in step 5 strictly to `healthbeauty-demo`.)*
   - Row 2 *(add if Wrangler fails account lookup during CI despite passing `accountId`)*: **Account** -> **Account Settings** -> **Read**.
5. Under **Worker Resources** / **Account Resources**, select **Include** -> **Specific Worker** (or **Individual Workers**) -> **`healthbeauty-demo`** only (and scope Account Resources to your single Cloudflare account).
6. Optional: set an expiration date under **TTL**, then click **Continue to summary** -> **Create Token**.
7. **Copy the generated token immediately** (Cloudflare shows it only once). Never store or paste token values or Account IDs in repository files, issues, or logs.

---

## 3. Add GitHub Repository Secrets *(Required before merge)*

1. Copy your **Account ID** from Cloudflare Dashboard (**Workers & Pages** overview -> right-hand **Account Details** panel -> **Copy** next to **Account ID**).
2. Open your GitHub repository -> **Settings** -> left sidebar **Secrets and variables** -> **Actions**.
3. Click **New repository secret** and add these two repository secrets:
   - `CLOUDFLARE_API_TOKEN`: paste the Account API Token created in Section 2.
   - `CLOUDFLARE_ACCOUNT_ID`: paste the Cloudflare Account ID copied in step 1.

After merging to `main`:

4. Wait for the `HealthBeauty CI/CD` workflow -> `deploy-demo` job to succeed (passes post-deploy smoke tests against `/`, `/pipeline-summary.json`, and `/api/modules`).
5. Copy the deployed URL from the `Deploy static demo to Cloudflare Workers` / `Smoke test deployed demo` step output and replace the **Live demo** placeholder in [README.md](../README.md).

---

## 4. Local Preview and Header Verification (No Cloudflare Login Required)

Build `frontend/dist-demo/` (either with or without a local `--summary` JSON) and test with the pinned Wrangler version:

```powershell
# Optional: generate pipeline-summary.json from offline fixture evals
.venv-dbt\Scripts\dbt.exe build --project-dir dbt --profiles-dir dbt
.venv-dbt\Scripts\python.exe -m evals.data_quality --fixture --strict --format json --out data\evals\fixture_eval.json
.venv-dbt\Scripts\python.exe -m evals.demo_summary --eval-json data\evals\fixture_eval.json --out data\evals\pipeline-summary.json

# Build demo bundle (omitting --summary builds cleanly and shows "summary not bundled")
node scripts/build.mjs --demo --summary data\evals\pipeline-summary.json

# Serve locally with pinned Wrangler using wrangler.jsonc and frontend/dist-demo/_headers
npx --yes wrangler@4.177.0 dev --port 8787
```

Verify response headers and routes locally:

- `GET http://127.0.0.1:8787/` -> HTTP `200`, includes `X-Content-Type-Options: nosniff`, `Referrer-Policy: strict-origin-when-cross-origin`, and `Content-Security-Policy` with `frame-ancestors 'none'`, `object-src 'none'`, `base-uri 'none'`, `form-action 'none'`.
- `GET http://127.0.0.1:8787/pipeline-summary.json` -> HTTP `200` with `commit_sha` and `generated_at` (UTC).
- `GET http://127.0.0.1:8787/api/modules` -> HTTP `404` (`not_found_handling: "404-page"`).

---

## 5. Rollback Procedure

Choose one of two paths depending on urgency:

- **Git revert (recommended to keep `main` and live demo aligned):**
  1. Revert the offending commit on `main` (`git revert <bad-commit-sha>`) and merge/push to `main`.
  2. `deploy-demo` rebuilds the previous clean bundle and smoke-tests the restored site.
- **Immediate Cloudflare edge rollback (emergency):**
  1. Open Cloudflare Dashboard -> **Workers & Pages** -> **`healthbeauty-demo`** -> **Deployments**.
  2. Click the **`...`** menu next to the last known good deployment -> **Rollback**.
  3. Enter an optional rollback note and confirm.
  4. Immediately follow up with a `git revert` on `main` so the next push to `main` does not re-deploy the reverted commit.

---

## 6. Revoke and Rotate Token If Exposed

If `CLOUDFLARE_API_TOKEN` is suspected exposed:

1. Open Cloudflare Dashboard -> **Manage account** -> **Account API tokens**.
2. Locate **`healthbeauty-demo-ci-deploy`** -> click **`...`** -> select **Revoke** immediately (stops all CI/API calls using the leaked token at once).
3. Inspect **Workers & Pages** -> **`healthbeauty-demo`** -> **Deployments** and GitHub Actions run history for unexpected deployments during the exposure window; roll back via Section 5 if needed.
4. Create a fresh scoped token following Section 2.
5. Open GitHub repository -> **Settings** -> **Secrets and variables** -> **Actions** -> click `CLOUDFLARE_API_TOKEN` -> **Update** (pencil icon) -> paste the new token -> **Update secret**.

---

## 7. Troubleshooting First-Time Deploy Errors

If the `deploy-demo` job fails during Cloudflare authentication or deployment:

- **Error code `7003`:** Invalid `CLOUDFLARE_ACCOUNT_ID`. Verify the secret holds the `32`-character hex Account ID from Cloudflare Dashboard -> **Workers & Pages** overview -> **Account Details** (no extra spaces or characters).
- **Error code `10000` with `9109` (`Authentication error`):** `CLOUDFLARE_API_TOKEN` is wrong, mistyped, or revoked. Create or copy a scoped Account API Token following Section 2 and update the secret.

After updating `CLOUDFLARE_ACCOUNT_ID` or `CLOUDFLARE_API_TOKEN` in GitHub **Settings** -> **Secrets and variables** -> **Actions**, click **Re-run failed jobs** on the failed workflow run — no new `git push` is required. Never commit real Account IDs or API tokens to the repository.
