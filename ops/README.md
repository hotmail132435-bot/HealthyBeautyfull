# Operations

Local operational runbooks and commands (ingestion, dbt transformations, data
quality evaluations, scheduled Docker orchestration, and static demo hosting):

- [openfda-ingestion.md](openfda-ingestion.md): `M01`–`M02` source catalog and `openFDA` raw ingestion CLI.
- [openfda-evals.md](openfda-evals.md): `M06` data quality checks, `--strict` mode, and `dbt` test integration.
- [openfda-orchestration.md](openfda-orchestration.md): `M07` weekly Docker scheduler (`supercronic`), `run-once`, retries, locks, alerts, and exit codes.
- [openfda-demo.md](openfda-demo.md): `M13` static read-only demo (`wrangler.jsonc`), scoped Cloudflare token setup, rollback, and revocation.
