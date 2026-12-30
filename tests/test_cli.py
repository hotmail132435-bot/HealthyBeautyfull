import io
import json
import tempfile
import unittest
import urllib.error
from datetime import UTC, datetime
from email.message import Message
from pathlib import Path
from unittest import mock

from src.domain.ingestion import (
    FetchBatch,
    HttpClientError,
    IngestionSpec,
    RawRecord,
    compute_payload_sha256,
)
from src.domain.source_governance import SourceProfile
from src.infrastructure.http_client import RetryPolicy
from src.infrastructure.storage.raw_store import JsonlRawRecordStore
from src.interfaces.cli import main

FIXTURES_DIR = Path(__file__).resolve().parent / "fixtures"


class _FixtureConnector:
    def __init__(self, payloads: list[dict]) -> None:
        self.payloads = payloads
        self.seen_specs: list[IngestionSpec] = []

    def fetch(self, profile: SourceProfile, spec: IngestionSpec) -> FetchBatch:
        self.seen_specs.append(spec)
        selected = self.payloads[: spec.max_records]
        fetched_at = datetime(2026, 12, 22, 16, 15, 0, tzinfo=UTC).strftime(
            "%Y-%m-%dT%H:%M:%SZ"
        )
        records = tuple(
            RawRecord(
                source_id=profile.source_id,
                record_key=f"{item['set_id']}:{item['version']}",
                identity={"set_id": item["set_id"], "version": item["version"]},
                source_url=f"{profile.base_url}?limit={spec.max_records}&skip={spec.skip_start}",
                fetched_at=fetched_at,
                payload=item,
                payload_sha256=compute_payload_sha256(item),
            )
            for item in selected
        )
        return FetchBatch(
            records=records,
            pages_fetched=1,
            request_urls=(f"{profile.base_url}?limit={spec.max_records}&skip={spec.skip_start}",),
            fetched_at=fetched_at,
        )


class CliTests(unittest.TestCase):
    def setUp(self):
        page1 = json.loads((FIXTURES_DIR / "openfda_label_page1.json").read_text("utf-8"))
        page2 = json.loads((FIXTURES_DIR / "openfda_label_page2.json").read_text("utf-8"))
        self.fixture_records = [*page1["results"], *page2["results"]]

    def test_sources_list_and_show_return_json_and_handle_missing(self):
        out = io.StringIO()
        err = io.StringIO()
        code = main(["sources", "list"], stdout=out, stderr=err)
        self.assertEqual(code, 0)
        self.assertEqual(err.getvalue(), "")
        listed = json.loads(out.getvalue())
        self.assertEqual([item["source_id"] for item in listed], ["openfda_drug_label"])

        out = io.StringIO()
        err = io.StringIO()
        code = main(["sources", "show", "openfda_drug_label"], stdout=out, stderr=err)
        self.assertEqual(code, 0)
        profile = json.loads(out.getvalue())
        self.assertEqual(profile["base_url"], "https://api.fda.gov/drug/label.json")
        self.assertEqual(profile["decision"], "approved")

        out = io.StringIO()
        err = io.StringIO()
        code = main(["sources", "show", "unknown_source"], stdout=out, stderr=err)
        self.assertEqual(code, 1)
        self.assertIn("Unknown source", err.getvalue())

    def test_ingest_defaults_limit_100_and_enforces_1_to_500_bounds(self):
        connector = _FixtureConnector(self.fixture_records)
        factories = {"openfda_drug_label": lambda: connector}

        with tempfile.TemporaryDirectory() as tmp_dir:
            out = io.StringIO()
            err = io.StringIO()
            code = main(
                ["ingest", "--source", "openfda_drug_label", "--output-dir", tmp_dir],
                stdout=out,
                stderr=err,
                connector_factories=factories,
            )
            self.assertEqual(code, 0)
            self.assertEqual(connector.seen_specs[-1].max_records, 100)
            summary = json.loads(out.getvalue())
            self.assertEqual(summary["records_written"], 4)

            for valid_limit in ("1", "500"):
                out = io.StringIO()
                err = io.StringIO()
                code = main(
                    [
                        "ingest",
                        "--source",
                        "openfda_drug_label",
                        "--limit",
                        valid_limit,
                        "--output-dir",
                        tmp_dir,
                    ],
                    stdout=out,
                    stderr=err,
                    connector_factories=factories,
                )
                self.assertEqual(code, 0)
                self.assertEqual(connector.seen_specs[-1].max_records, int(valid_limit))

            for bad_limit in ("0", "501"):
                out = io.StringIO()
                err = io.StringIO()
                code = main(
                    [
                        "ingest",
                        "--source",
                        "openfda_drug_label",
                        "--limit",
                        bad_limit,
                        "--output-dir",
                        tmp_dir,
                    ],
                    stdout=out,
                    stderr=err,
                    connector_factories=factories,
                )
                self.assertEqual(code, 2)
                self.assertIn("between 1 and 500", err.getvalue())

    def test_ingest_rerun_is_idempotent_and_reports_unregistered_or_http_errors(self):
        connector = _FixtureConnector(self.fixture_records)
        factories = {"openfda_drug_label": lambda: connector}

        with tempfile.TemporaryDirectory() as tmp_dir:
            out1 = io.StringIO()
            code1 = main(
                [
                    "ingest",
                    "--source",
                    "openfda_drug_label",
                    "--limit",
                    "4",
                    "--output-dir",
                    tmp_dir,
                ],
                stdout=out1,
                stderr=io.StringIO(),
                connector_factories=factories,
                store_factory=lambda root: JsonlRawRecordStore(raw_root=root),
            )
            self.assertEqual(code1, 0)
            first = json.loads(out1.getvalue())
            self.assertEqual(first["records_written"], 4)
            self.assertEqual(first["records_skipped_duplicate"], 0)

            out2 = io.StringIO()
            code2 = main(
                [
                    "ingest",
                    "--source",
                    "openfda_drug_label",
                    "--limit",
                    "4",
                    "--output-dir",
                    tmp_dir,
                ],
                stdout=out2,
                stderr=io.StringIO(),
                connector_factories=factories,
                store_factory=lambda root: JsonlRawRecordStore(raw_root=root),
            )
            self.assertEqual(code2, 0)
            second = json.loads(out2.getvalue())
            self.assertEqual(second["records_written"], 0)
            self.assertEqual(second["records_skipped_duplicate"], 4)

            class _FailingConnector:
                def fetch(self, profile: SourceProfile, spec: IngestionSpec) -> FetchBatch:
                    raise HttpClientError("HTTP 503 for https://api.fda.gov/drug/label.json", 503)

            err_http = io.StringIO()
            code_http = main(
                ["ingest", "--source", "openfda_drug_label", "--output-dir", tmp_dir],
                stdout=io.StringIO(),
                stderr=err_http,
                connector_factories={"openfda_drug_label": _FailingConnector},
            )
            self.assertEqual(code_http, 1)
            self.assertIn("HTTP 503", err_http.getvalue())

            approved_extra = {
                "sources": [
                    {
                        "source_id": "pubmed_future",
                        "name": "PubMed Future",
                        "base_url": "https://eutils.ncbi.nlm.nih.gov/entrez/eutils/esearch.fcgi",
                        "terms_url": "https://www.ncbi.nlm.nih.gov/home/about/policies/",
                        "terms_summary": "Public NLM metadata.",
                        "rate_limit": {
                            "requests_per_minute": 180,
                            "requests_per_day_unauthenticated": 10000,
                            "requests_per_day_authenticated": None,
                            "max_limit_per_request": 100,
                            "max_skip": None,
                        },
                        "update_frequency": "daily",
                        "trust_tier": "tier_1",
                        "decision": "approved",
                        "record_id_fields": ["pmid"],
                    }
                ]
            }
            cat_path = Path(tmp_dir) / "catalog.json"
            cat_path.write_text(json.dumps(approved_extra), encoding="utf-8")
            err_unreg = io.StringIO()
            code_unreg = main(
                [
                    "ingest",
                    "--source",
                    "pubmed_future",
                    "--catalog",
                    str(cat_path),
                    "--output-dir",
                    tmp_dir,
                ],
                stdout=io.StringIO(),
                stderr=err_unreg,
                connector_factories=factories,
            )
            self.assertEqual(code_unreg, 1)
            self.assertIn("No connector registered", err_unreg.getvalue())

    def test_ingest_validates_sort_and_http_max_attempts_while_keeping_m02_defaults(self):
        self.assertEqual(RetryPolicy().max_attempts, 3)
        connector = _FixtureConnector(self.fixture_records)
        factories = {"openfda_drug_label": lambda: connector}

        with tempfile.TemporaryDirectory() as tmp_dir:
            out_default = io.StringIO()
            code_default = main(
                [
                    "ingest",
                    "--source",
                    "openfda_drug_label",
                    "--limit",
                    "2",
                    "--output-dir",
                    tmp_dir,
                ],
                stdout=out_default,
                stderr=io.StringIO(),
                connector_factories=factories,
            )
            self.assertEqual(code_default, 0)
            self.assertIsNone(connector.seen_specs[-1].sort)

            for sort_value in ("effective_time:desc", "effective_time:asc"):
                out_sort = io.StringIO()
                code_sort = main(
                    [
                        "ingest",
                        "--source",
                        "openfda_drug_label",
                        "--limit",
                        "2",
                        "--sort",
                        sort_value,
                        "--output-dir",
                        tmp_dir,
                    ],
                    stdout=out_sort,
                    stderr=io.StringIO(),
                    connector_factories=factories,
                )
                self.assertEqual(code_sort, 0)
                self.assertEqual(connector.seen_specs[-1].sort, sort_value)

            seen_count = len(connector.seen_specs)
            for bad_sort in ("", "   ", "id:desc", "effective_time:invalid"):
                err_sort = io.StringIO()
                code_bad_sort = main(
                    [
                        "ingest",
                        "--source",
                        "openfda_drug_label",
                        "--sort",
                        bad_sort,
                        "--output-dir",
                        tmp_dir,
                    ],
                    stdout=io.StringIO(),
                    stderr=err_sort,
                    connector_factories=factories,
                )
                self.assertEqual(code_bad_sort, 2)
                self.assertIn("--sort", err_sort.getvalue())

            for bad_attempts in ("0", "-1", "6"):
                err_attempts = io.StringIO()
                code_bad_attempts = main(
                    [
                        "ingest",
                        "--source",
                        "openfda_drug_label",
                        "--http-max-attempts",
                        bad_attempts,
                        "--output-dir",
                        tmp_dir,
                    ],
                    stdout=io.StringIO(),
                    stderr=err_attempts,
                    connector_factories=factories,
                )
                self.assertEqual(code_bad_attempts, 2)
                self.assertIn("--http-max-attempts", err_attempts.getvalue())

            self.assertEqual(len(connector.seen_specs), seen_count)

            for attempts_str, expected_calls in (("1", 1), ("5", 5)):
                with self.subTest(http_max_attempts=attempts_str):
                    calls = 0

                    def always_503(request, timeout=None):
                        nonlocal calls
                        calls += 1
                        raise urllib.error.HTTPError(
                            url=request.full_url,
                            code=503,
                            msg="Service Unavailable",
                            hdrs=Message(),
                            fp=io.BytesIO(b"{}"),
                        )

                    err_http = io.StringIO()
                    with (
                        mock.patch("urllib.request.urlopen", side_effect=always_503),
                        mock.patch("time.sleep"),
                    ):
                        code_http = main(
                            [
                                "ingest",
                                "--source",
                                "openfda_drug_label",
                                "--limit",
                                "1",
                                "--http-max-attempts",
                                attempts_str,
                                "--output-dir",
                                tmp_dir,
                            ],
                            stdout=io.StringIO(),
                            stderr=err_http,
                        )
                    self.assertEqual(code_http, 1)
                    self.assertEqual(calls, expected_calls)
                    self.assertIn("HTTP 503", err_http.getvalue())


if __name__ == "__main__":
    unittest.main()
