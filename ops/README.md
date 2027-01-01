# Operations

Local operational runbooks and commands (ingestion, dbt transformations, data
quality evaluations, and scheduled Docker orchestration):

- [openfda-ingestion.md](openfda-ingestion.md): `M01`–`M02` source catalog and `openFDA` raw ingestion CLI.
- [openfda-evals.md](openfda-evals.md): `M06` data quality checks, `--strict` mode, and `dbt` test integration.
- [openfda-orchestration.md](openfda-orchestration.md): `M07` weekly Docker scheduler (`supercronic`), `run-once`, retries, locks, alerts, and exit codes.
