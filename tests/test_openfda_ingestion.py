import http.client
import io
import json
import os
import tempfile
import unittest
import urllib.error
import urllib.request
from datetime import UTC, datetime
from email.message import Message
from pathlib import Path
from unittest import mock

from src.application.ingest_source import ingest_source
from src.domain.ingestion import (
    ContentConflictError,
    FetchBatch,
    HttpClientError,
    IngestionError,
    IngestionSpec,
    RawRecord,
    RecordIdentityError,
    compute_payload_sha256,
)
from src.domain.source_governance import (
    RateLimitPolicy,
    SourceNotApprovedError,
    SourceNotFoundError,
    SourceProfile,
)
from src.infrastructure.connectors.openfda import OpenFDADrugLabelConnector
from src.infrastructure.http_client import HttpJsonClient, RateLimiter, RetryPolicy, sanitize_url
from src.infrastructure.source_catalog import DEFAULT_CATALOG_PATH, load_source_catalog
from src.infrastructure.storage.raw_store import JsonlRawRecordStore

FIXTURES_DIR = Path(__file__).resolve().parent / "fixtures"


class _FakeHttpResponse:
    def __init__(self, body: bytes, status: int = 200) -> None:
        self._body = body
        self.status = status

    def read(self) -> bytes:
        return self._body

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, tb):
        return False


class _FakeClock:
    def __init__(self) -> None:
        self.now = 100.0
        self.sleeps: list[float] = []

    def monotonic(self) -> float:
        return self.now

    def sleep(self, seconds: float) -> None:
        self.sleeps.append(seconds)
        self.now += seconds


def _make_http_error(url: str, code: int, headers_dict: dict[str, str] | None = None):
    hdrs = Message()
    for key, value in (headers_dict or {}).items():
        hdrs[key] = value
    return urllib.error.HTTPError(
        url=url,
        code=code,
        msg=f"HTTP {code}",
        hdrs=hdrs,
        fp=io.BytesIO(b'{"error": "temporary"}'),
    )


class OpenFDAIngestionTests(unittest.TestCase):
    def setUp(self):
        self.catalog = load_source_catalog(DEFAULT_CATALOG_PATH)
        self.page1 = json.loads((FIXTURES_DIR / "openfda_label_page1.json").read_text("utf-8"))
        self.page2 = json.loads((FIXTURES_DIR / "openfda_label_page2.json").read_text("utf-8"))

    def test_paginated_ingestion_writes_raw_provenance_and_masks_api_key(self):
        captured_requests: list[tuple[str, float]] = []

        def transport(request: urllib.request.Request, timeout: float):
            captured_requests.append((request.full_url, timeout))
            if "skip=0" in request.full_url:
                return _FakeHttpResponse(json.dumps(self.page1).encode("utf-8"))
            if "skip=2" in request.full_url:
                return _FakeHttpResponse(json.dumps(self.page2).encode("utf-8"))
            raise AssertionError(f"Unexpected URL: {request.full_url}")

        clock = _FakeClock()
        http_client = HttpJsonClient(timeout_seconds=12.0, sleeper=clock.sleep, transport=transport)
        connector = OpenFDADrugLabelConnector(
            http_client=http_client,
            environ={"OPENFDA_API_KEY": "test-dummy-openfda-key"},
            now_fn=lambda: datetime(2026, 12, 22, 15, 35, 0, tzinfo=UTC),
        )

        with tempfile.TemporaryDirectory() as tmp_dir:
            store = JsonlRawRecordStore(raw_root=Path(tmp_dir))
            spec = IngestionSpec(source_id="openfda_drug_label", max_records=4, page_size=2)
            report = ingest_source(spec, self.catalog, connector, store)

            self.assertEqual(report.records_fetched, 4)
            self.assertEqual(report.records_written, 4)
            self.assertEqual(report.records_skipped_duplicate, 0)
            self.assertEqual(report.pages_fetched, 2)
            self.assertEqual(len(captured_requests), 2)
            self.assertTrue(all(timeout == 12.0 for _, timeout in captured_requests))
            self.assertTrue(
                all("api_key=test-dummy-openfda-key" in url for url, _ in captured_requests)
            )
            self.assertTrue(all("api_key" not in url for url in report.request_urls))

            records_file = Path(tmp_dir) / "openfda_drug_label" / "records.jsonl"
            lines = records_file.read_text(encoding="utf-8").splitlines()
            self.assertEqual(len(lines), 4)
            first = json.loads(lines[0])
            self.assertEqual(first["source_id"], "openfda_drug_label")
            self.assertEqual(first["record_key"], "set-001:1")
            self.assertEqual(first["identity"], {"set_id": "set-001", "version": "1"})
            self.assertEqual(first["fetched_at"], "2026-12-22T15:35:00Z")
            self.assertNotIn("api_key", first["source_url"])
            self.assertNotIn("test-dummy-openfda-key", first["source_url"])
            self.assertEqual(first["payload"], self.page1["results"][0])
            self.assertEqual(
                first["payload_sha256"],
                compute_payload_sha256(self.page1["results"][0]),
            )
            manifest = json.loads(Path(report.manifest_path).read_text(encoding="utf-8"))
            self.assertEqual(manifest["records_written"], 4)
            self.assertNotIn("test-dummy-openfda-key", json.dumps(manifest))

    def test_rerun_is_idempotent_and_preserves_new_label_version(self):
        def transport(request: urllib.request.Request, timeout: float):
            if "skip=0" in request.full_url:
                return _FakeHttpResponse(json.dumps(self.page1).encode("utf-8"))
            return _FakeHttpResponse(json.dumps(self.page2).encode("utf-8"))

        clock = _FakeClock()
        with tempfile.TemporaryDirectory() as tmp_dir:
            store = JsonlRawRecordStore(raw_root=Path(tmp_dir))
            connector = OpenFDADrugLabelConnector(
                http_client=HttpJsonClient(
                    timeout_seconds=10.0,
                    sleeper=clock.sleep,
                    transport=transport,
                ),
                environ={},
                now_fn=lambda: datetime(2026, 12, 22, 15, 40, 0, tzinfo=UTC),
            )
            spec = IngestionSpec(source_id="openfda_drug_label", max_records=4, page_size=2)

            first_report = ingest_source(spec, self.catalog, connector, store)
            second_report = ingest_source(spec, self.catalog, connector, store)

            self.assertEqual(first_report.records_written, 4)
            self.assertEqual(second_report.records_fetched, 4)
            self.assertEqual(second_report.records_written, 0)
            self.assertEqual(second_report.records_skipped_duplicate, 4)

            updated_payload = json.loads(json.dumps(self.page1["results"][0]))
            updated_payload["id"] = "lbl-001-v2"
            updated_payload["version"] = "2"
            updated_page = {
                "meta": {"results": {"skip": 0, "limit": 1, "total": 1}},
                "results": [updated_payload],
            }

            v2_connector = OpenFDADrugLabelConnector(
                http_client=HttpJsonClient(
                    timeout_seconds=10.0,
                    transport=lambda req, t: _FakeHttpResponse(
                        json.dumps(updated_page).encode("utf-8")
                    ),
                ),
                environ={},
                now_fn=lambda: datetime(2026, 12, 22, 15, 45, 0, tzinfo=UTC),
            )
            v2_report = ingest_source(
                IngestionSpec(source_id="openfda_drug_label", max_records=1, page_size=1),
                self.catalog,
                v2_connector,
                store,
            )
            self.assertEqual(v2_report.records_written, 1)
            records_file = Path(tmp_dir) / "openfda_drug_label" / "records.jsonl"
            stored_keys = [
                json.loads(line)["record_key"]
                for line in records_file.read_text(encoding="utf-8").splitlines()
            ]
            self.assertEqual(
                stored_keys,
                ["set-001:1", "set-002:1", "set-003:1", "set-004:1", "set-001:2"],
            )

    def test_content_conflict_for_same_set_id_and_version_raises_without_appending(self):
        with tempfile.TemporaryDirectory() as tmp_dir:
            store = JsonlRawRecordStore(raw_root=Path(tmp_dir))
            connector = OpenFDADrugLabelConnector(
                http_client=HttpJsonClient(
                    timeout_seconds=10.0,
                    transport=lambda req, t: _FakeHttpResponse(
                        json.dumps(self.page1).encode("utf-8")
                    ),
                ),
                environ={},
                now_fn=lambda: datetime(2026, 12, 22, 15, 50, 0, tzinfo=UTC),
            )
            ingest_source(
                IngestionSpec(source_id="openfda_drug_label", max_records=2, page_size=2),
                self.catalog,
                connector,
                store,
            )

            tampered = json.loads(json.dumps(self.page1))
            tampered["results"][0]["purpose"] = ["Tampered content"]
            tampered_connector = OpenFDADrugLabelConnector(
                http_client=HttpJsonClient(
                    timeout_seconds=10.0,
                    transport=lambda req, t: _FakeHttpResponse(
                        json.dumps(tampered).encode("utf-8")
                    ),
                ),
                environ={},
                now_fn=lambda: datetime(2026, 12, 22, 15, 55, 0, tzinfo=UTC),
            )
            with self.assertRaises(ContentConflictError):
                ingest_source(
                    IngestionSpec(source_id="openfda_drug_label", max_records=2, page_size=2),
                    self.catalog,
                    tampered_connector,
                    store,
                )

            records_file = Path(tmp_dir) / "openfda_drug_label" / "records.jsonl"
            self.assertEqual(len(records_file.read_text(encoding="utf-8").splitlines()), 2)

    def test_retry_on_429_and_503_respects_retry_after_and_no_retry_on_400(self):
        clock = _FakeClock()
        attempts = 0

        def transient_transport(request: urllib.request.Request, timeout: float):
            nonlocal attempts
            attempts += 1
            if attempts == 1:
                raise _make_http_error(request.full_url, 429, {"Retry-After": "2"})
            if attempts == 2:
                raise _make_http_error(request.full_url, 503)
            return _FakeHttpResponse(json.dumps({"results": []}).encode("utf-8"))

        client = HttpJsonClient(
            timeout_seconds=5.0,
            retry_policy=RetryPolicy(max_attempts=3, base_backoff_seconds=0.5),
            sleeper=clock.sleep,
            transport=transient_transport,
        )
        limiter = RateLimiter(requests_per_minute=240, clock=clock.monotonic, sleeper=clock.sleep)
        payload = client.get_json(
            "https://api.fda.gov/drug/label.json?limit=1",
            rate_limiter=limiter,
        )
        self.assertEqual(payload, {"results": []})
        self.assertEqual(attempts, 3)
        self.assertEqual(clock.sleeps, [2.0, 1.0])

        bad_attempts = 0

        def bad_request_transport(request: urllib.request.Request, timeout: float):
            nonlocal bad_attempts
            bad_attempts += 1
            raise _make_http_error(request.full_url, 400)

        strict_client = HttpJsonClient(
            timeout_seconds=5.0,
            retry_policy=RetryPolicy(max_attempts=3, base_backoff_seconds=0.5),
            sleeper=clock.sleep,
            transport=bad_request_transport,
        )
        with self.assertRaises(HttpClientError) as ctx:
            strict_client.get_json("https://api.fda.gov/drug/label.json?api_key=test-dummy-key")
        self.assertEqual(ctx.exception.status_code, 400)
        self.assertEqual(bad_attempts, 1)
        self.assertNotIn("test-dummy-key", str(ctx.exception))

    def test_rate_limiter_enforces_minimum_interval_and_requires_positive_timeout(self):
        clock = _FakeClock()
        limiter = RateLimiter(requests_per_minute=240, clock=clock.monotonic, sleeper=clock.sleep)
        limiter.wait_if_needed()
        limiter.wait_if_needed()
        self.assertEqual(len(clock.sleeps), 1)
        self.assertAlmostEqual(clock.sleeps[0], 0.25)

        with self.assertRaises(ValueError):
            HttpJsonClient(timeout_seconds=0)
        self.assertEqual(
            sanitize_url(
                "https://api.fda.gov/drug/label.json?limit=10&api_key=test-dummy-val&skip=0"
            ),
            "https://api.fda.gov/drug/label.json?limit=10&skip=0",
        )

    def test_governance_gate_and_missing_identity_and_extensible_second_connector(self):
        pending_profile = SourceProfile(
            source_id="pending_src",
            name="Pending",
            base_url="https://api.example.org/data.json",
            terms_url="https://example.org/terms",
            terms_summary="Pending review.",
            rate_limit=RateLimitPolicy(60, 1000, None, 100, 1000),
            update_frequency="weekly",
            trust_tier="tier_1",
            decision="pending",
            record_id_fields=("id",),
        )
        approved_other = SourceProfile(
            source_id="pubmed_mock",
            name="PubMed Mock",
            base_url="https://eutils.ncbi.nlm.nih.gov/entrez/eutils/esearch.fcgi",
            terms_url="https://www.ncbi.nlm.nih.gov/home/about/policies/",
            terms_summary="Public NIH/NLM research metadata.",
            rate_limit=RateLimitPolicy(180, 10000, None, 100, None),
            update_frequency="daily",
            trust_tier="tier_1",
            decision="approved",
            record_id_fields=("pmid",),
        )
        profiles = {
            **self.catalog,
            "pending_src": pending_profile,
            "pubmed_mock": approved_other,
        }

        called = False

        def fail_if_called(request, timeout):
            nonlocal called
            called = True
            raise AssertionError("Transport must not run for blocked sources")

        connector = OpenFDADrugLabelConnector(
            http_client=HttpJsonClient(timeout_seconds=5.0, transport=fail_if_called),
            environ={},
        )
        with tempfile.TemporaryDirectory() as tmp_dir:
            store = JsonlRawRecordStore(raw_root=Path(tmp_dir))
            with self.assertRaises(SourceNotApprovedError):
                ingest_source(
                    IngestionSpec(source_id="pending_src", max_records=10),
                    profiles,
                    connector,
                    store,
                )
            with self.assertRaises(SourceNotFoundError):
                ingest_source(
                    IngestionSpec(source_id="unknown_src", max_records=10),
                    profiles,
                    connector,
                    store,
                )
            self.assertFalse(called)

            bad_record_page = {"results": [{"set_id": "only-set-id"}]}
            bad_connector = OpenFDADrugLabelConnector(
                http_client=HttpJsonClient(
                    timeout_seconds=5.0,
                    transport=lambda req, t: _FakeHttpResponse(
                        json.dumps(bad_record_page).encode("utf-8")
                    ),
                ),
                environ={},
            )
            with self.assertRaises(RecordIdentityError):
                ingest_source(
                    IngestionSpec(source_id="openfda_drug_label", max_records=1, page_size=1),
                    profiles,
                    bad_connector,
                    store,
                )

            class MockPubMedConnector:
                def fetch(self, profile: SourceProfile, spec: IngestionSpec) -> FetchBatch:
                    article = {"pmid": "12345678", "title": "Skin barrier study"}
                    return FetchBatch(
                        records=(
                            RawRecord(
                                source_id=profile.source_id,
                                record_key="12345678",
                                identity={"pmid": "12345678"},
                                source_url=profile.base_url,
                                fetched_at="2026-12-22T16:00:00Z",
                                payload=article,
                                payload_sha256=compute_payload_sha256(article),
                            ),
                        ),
                        pages_fetched=1,
                        request_urls=(profile.base_url,),
                        fetched_at="2026-12-22T16:00:00Z",
                    )

            other_report = ingest_source(
                IngestionSpec(source_id="pubmed_mock", max_records=1, page_size=1),
                profiles,
                MockPubMedConnector(),
                store,
            )
            self.assertEqual(other_report.records_written, 1)
            self.assertTrue((Path(tmp_dir) / "pubmed_mock" / "records.jsonl").is_file())

            with self.assertRaises(IngestionError):
                ingest_source(
                    IngestionSpec(source_id="openfda_drug_label", max_records=501),
                    profiles,
                    connector,
                    store,
                )

    def test_api_key_never_leaks_to_raw_files_logs_or_errors(self):
        secret_value = "test-dummy-env-secret"
        seen_urls: list[str] = []

        def ok_transport(request: urllib.request.Request, timeout: float):
            seen_urls.append(request.full_url)
            return _FakeHttpResponse(json.dumps(self.page1).encode("utf-8"))

        with mock.patch.dict(os.environ, {"OPENFDA_API_KEY": secret_value}):
            connector = OpenFDADrugLabelConnector(
                http_client=HttpJsonClient(timeout_seconds=8.0, transport=ok_transport),
                now_fn=lambda: datetime(2026, 12, 22, 16, 20, 0, tzinfo=UTC),
            )
            with tempfile.TemporaryDirectory() as tmp_dir:
                store = JsonlRawRecordStore(raw_root=Path(tmp_dir))
                spec = IngestionSpec(source_id="openfda_drug_label", max_records=2, page_size=2)
                with self.assertLogs("src.infrastructure.connectors.openfda", level="INFO") as logs:
                    ingest_source(spec, self.catalog, connector, store)

                self.assertEqual(len(seen_urls), 1)
                self.assertIn(f"api_key={secret_value}", seen_urls[0])
                joined_logs = "\n".join(logs.output)
                self.assertNotIn(secret_value, joined_logs)
                self.assertNotIn("api_key", joined_logs)

                source_dir = Path(tmp_dir) / "openfda_drug_label"
                raw_files = [p for p in source_dir.rglob("*") if p.is_file()]
                self.assertGreaterEqual(len(raw_files), 3)
                for raw_file in raw_files:
                    text = raw_file.read_text(encoding="utf-8")
                    self.assertNotIn(secret_value, text)
                    self.assertNotIn("api_key", text)

            failing_client = HttpJsonClient(
                timeout_seconds=8.0,
                retry_policy=RetryPolicy(max_attempts=1),
                transport=lambda req, t: _raise_http_error(req.full_url, 503),
            )
            failing_connector = OpenFDADrugLabelConnector(http_client=failing_client)
            with tempfile.TemporaryDirectory() as tmp_dir:
                store = JsonlRawRecordStore(raw_root=Path(tmp_dir))
                with self.assertRaises(HttpClientError) as ctx:
                    ingest_source(
                        IngestionSpec(source_id="openfda_drug_label", max_records=2, page_size=2),
                        self.catalog,
                        failing_connector,
                        store,
                    )
                self.assertNotIn(secret_value, str(ctx.exception))
                self.assertNotIn("api_key", str(ctx.exception))

    def test_exhausted_retries_raises_http_client_error(self):
        clock = _FakeClock()
        http_attempts = 0

        def always_503(request: urllib.request.Request, timeout: float):
            nonlocal http_attempts
            http_attempts += 1
            raise _make_http_error(request.full_url, 503)

        http_client = HttpJsonClient(
            timeout_seconds=5.0,
            retry_policy=RetryPolicy(max_attempts=3, base_backoff_seconds=0.5),
            sleeper=clock.sleep,
            transport=always_503,
        )
        with self.assertRaises(HttpClientError) as http_ctx:
            http_client.get_json("https://api.fda.gov/drug/label.json?limit=1")
        self.assertEqual(http_ctx.exception.status_code, 503)
        self.assertEqual(http_attempts, 3)
        self.assertEqual(clock.sleeps, [0.5, 1.0])

        net_clock = _FakeClock()
        net_attempts = 0

        def always_url_error(request: urllib.request.Request, timeout: float):
            nonlocal net_attempts
            net_attempts += 1
            raise urllib.error.URLError("temporary network drop")

        net_client = HttpJsonClient(
            timeout_seconds=5.0,
            retry_policy=RetryPolicy(max_attempts=3, base_backoff_seconds=0.5),
            sleeper=net_clock.sleep,
            transport=always_url_error,
        )
        with self.assertRaises(HttpClientError) as net_ctx:
            net_client.get_json("https://api.fda.gov/drug/label.json?limit=1")
        self.assertIsNone(net_ctx.exception.status_code)
        self.assertEqual(net_attempts, 3)
        self.assertEqual(net_clock.sleeps, [0.5, 1.0])

    def test_default_urlopen_passes_explicit_timeout(self):
        client = HttpJsonClient(timeout_seconds=7.5)
        fake_response = _FakeHttpResponse(json.dumps({"results": []}).encode("utf-8"))
        with mock.patch("urllib.request.urlopen", return_value=fake_response) as mocked_urlopen:
            payload = client.get_json("https://api.fda.gov/drug/label.json?limit=1")
        self.assertEqual(payload, {"results": []})
        mocked_urlopen.assert_called_once()
        _, kwargs = mocked_urlopen.call_args
        self.assertEqual(kwargs.get("timeout"), 7.5)

    def test_null_or_non_string_identity_fields_raise_record_identity_error(self):
        invalid_items = [
            {"set_id": None, "version": "1"},
            {"set_id": "set-001", "version": None},
            {"set_id": True, "version": "1"},
            {"set_id": "set-001", "version": ["1"]},
        ]
        for item in invalid_items:
            connector = OpenFDADrugLabelConnector(
                http_client=HttpJsonClient(
                    timeout_seconds=5.0,
                    transport=lambda req, t, row=item: _FakeHttpResponse(
                        json.dumps({"results": [row]}).encode("utf-8")
                    ),
                ),
                environ={},
            )
            with self.assertRaises(RecordIdentityError):
                connector.fetch(
                    self.catalog["openfda_drug_label"],
                    IngestionSpec(source_id="openfda_drug_label", max_records=1, page_size=1),
                )

    def test_incomplete_read_retries_and_exhaustion_raises_http_client_error(self):
        clock = _FakeClock()
        attempts = 0

        def flaky_transport(request: urllib.request.Request, timeout: float):
            nonlocal attempts
            attempts += 1
            if attempts == 1:
                raise http.client.IncompleteRead(b"partial", 10)
            return _FakeHttpResponse(json.dumps({"results": []}).encode("utf-8"))

        client = HttpJsonClient(
            timeout_seconds=5.0,
            retry_policy=RetryPolicy(max_attempts=2, base_backoff_seconds=0.5),
            sleeper=clock.sleep,
            transport=flaky_transport,
        )
        self.assertEqual(
            client.get_json("https://api.fda.gov/drug/label.json?limit=1"),
            {"results": []},
        )
        self.assertEqual(attempts, 2)
        self.assertEqual(clock.sleeps, [0.5])

        def always_incomplete(request: urllib.request.Request, timeout: float):
            raise http.client.IncompleteRead(b"partial", 10)

        exhausted_client = HttpJsonClient(
            timeout_seconds=5.0,
            retry_policy=RetryPolicy(max_attempts=2, base_backoff_seconds=0.5),
            sleeper=clock.sleep,
            transport=always_incomplete,
        )
        with self.assertRaises(HttpClientError) as ctx:
            exhausted_client.get_json("https://api.fda.gov/drug/label.json?limit=1")
        self.assertIsNone(ctx.exception.status_code)

    def test_raw_store_recovers_after_index_write_failure_and_avoids_manifest_collision(self):
        with tempfile.TemporaryDirectory() as tmp_dir:
            store = JsonlRawRecordStore(raw_root=Path(tmp_dir))
            connector = OpenFDADrugLabelConnector(
                http_client=HttpJsonClient(
                    timeout_seconds=10.0,
                    transport=lambda req, t: _FakeHttpResponse(
                        json.dumps(self.page1).encode("utf-8")
                    ),
                ),
                environ={},
                now_fn=lambda: datetime(2026, 12, 22, 16, 30, 0, tzinfo=UTC),
            )
            spec = IngestionSpec(source_id="openfda_drug_label", max_records=2, page_size=2)
            batch = connector.fetch(self.catalog["openfda_drug_label"], spec)

            real_replace = os.replace
            call_count = 0

            def fail_first_replace(src, dst):
                nonlocal call_count
                call_count += 1
                if call_count == 1:
                    raise OSError("simulated disk full during index replace")
                return real_replace(src, dst)

            with mock.patch("src.infrastructure.storage.raw_store.os.replace", fail_first_replace):
                with self.assertRaises(OSError):
                    store.write_batch(spec, batch)

            source_dir = Path(tmp_dir) / "openfda_drug_label"
            self.assertEqual(list(source_dir.glob("*.tmp")), [])

            retry_report = store.write_batch(spec, batch)
            self.assertEqual(retry_report.records_written, 0)
            self.assertEqual(retry_report.records_skipped_duplicate, 2)
            records_file = source_dir / "records.jsonl"
            self.assertEqual(len(records_file.read_text(encoding="utf-8").splitlines()), 2)

            rerun_report = store.write_batch(spec, batch)
            self.assertEqual(rerun_report.records_written, 0)
            self.assertEqual(rerun_report.records_skipped_duplicate, 2)
            self.assertNotEqual(retry_report.manifest_path, rerun_report.manifest_path)
            self.assertTrue(Path(retry_report.manifest_path).is_file())
            self.assertTrue(Path(rerun_report.manifest_path).is_file())

    def test_openfda_connector_shares_clock_with_rate_limiter(self):
        clock = _FakeClock()

        def transport(request: urllib.request.Request, timeout: float):
            if "skip=0" in request.full_url:
                return _FakeHttpResponse(json.dumps(self.page1).encode("utf-8"))
            return _FakeHttpResponse(json.dumps(self.page2).encode("utf-8"))

        client = HttpJsonClient(
            timeout_seconds=10.0,
            sleeper=clock.sleep,
            clock=clock.monotonic,
            transport=transport,
        )
        connector = OpenFDADrugLabelConnector(
            http_client=client,
            environ={},
            now_fn=lambda: datetime(2026, 12, 22, 16, 35, 0, tzinfo=UTC),
        )
        spec = IngestionSpec(source_id="openfda_drug_label", max_records=4, page_size=2)
        connector.fetch(self.catalog["openfda_drug_label"], spec)
        self.assertEqual(clock.sleeps, [0.25])

        connector.fetch(self.catalog["openfda_drug_label"], spec)
        self.assertEqual(clock.sleeps, [0.25, 0.25, 0.25])

    def test_retry_after_caps_large_values_and_rejects_non_finite_or_negative(self):
        cases = (
            ("excessive_numeric", "86400", [60.0]),
            ("within_cap", "12", [12.0]),
            ("positive_infinity", "inf", [0.5]),
            ("negative_infinity", "-inf", [0.5]),
            ("nan", "nan", [0.5]),
            ("negative_value", "-5", [0.5]),
        )
        for name, header_value, expected_sleeps in cases:
            with self.subTest(case=name):
                clock = _FakeClock()
                attempts = 0

                def transport(request: urllib.request.Request, timeout: float, hdr=header_value):
                    nonlocal attempts
                    attempts += 1
                    if attempts == 1:
                        raise _make_http_error(request.full_url, 429, {"Retry-After": hdr})
                    return _FakeHttpResponse(json.dumps({"results": []}).encode("utf-8"))

                client = HttpJsonClient(
                    timeout_seconds=5.0,
                    retry_policy=RetryPolicy(max_attempts=2, base_backoff_seconds=0.5),
                    sleeper=clock.sleep,
                    transport=transport,
                )
                self.assertEqual(
                    client.get_json("https://api.fda.gov/drug/label.json?limit=1"),
                    {"results": []},
                )
                self.assertEqual(clock.sleeps, expected_sleeps)

        custom_clock = _FakeClock()
        custom_attempts = 0

        def custom_transport(request: urllib.request.Request, timeout: float):
            nonlocal custom_attempts
            custom_attempts += 1
            if custom_attempts == 1:
                raise _make_http_error(request.full_url, 429, {"Retry-After": "30"})
            return _FakeHttpResponse(json.dumps({"results": []}).encode("utf-8"))

        custom_client = HttpJsonClient(
            timeout_seconds=5.0,
            retry_policy=RetryPolicy(
                max_attempts=2,
                base_backoff_seconds=0.5,
                max_retry_after_seconds=10.0,
            ),
            sleeper=custom_clock.sleep,
            transport=custom_transport,
        )
        self.assertEqual(
            custom_client.get_json("https://api.fda.gov/drug/label.json?limit=1"),
            {"results": []},
        )
        self.assertEqual(custom_clock.sleeps, [10.0])

        for bad_cap in (-1.0, float("inf"), float("nan")):
            with self.assertRaises(ValueError):
                HttpJsonClient(retry_policy=RetryPolicy(max_retry_after_seconds=bad_cap))

    def test_openfda_connector_passes_allowed_sort_and_rejects_invalid_sort(self):
        seen_urls: list[str] = []

        def transport(request: urllib.request.Request, timeout: float):
            seen_urls.append(request.full_url)
            return _FakeHttpResponse(json.dumps(self.page1).encode("utf-8"))

        connector = OpenFDADrugLabelConnector(
            http_client=HttpJsonClient(timeout_seconds=5.0, transport=transport),
            environ={},
            now_fn=lambda: datetime(2026, 12, 31, 1, 0, 0, tzinfo=UTC),
        )
        profile = self.catalog["openfda_drug_label"]

        connector.fetch(
            profile,
            IngestionSpec(source_id="openfda_drug_label", max_records=1, page_size=1),
        )
        self.assertNotIn("sort=", seen_urls[-1])

        for sort_value in ("effective_time:desc", "effective_time:asc"):
            connector.fetch(
                profile,
                IngestionSpec(
                    source_id="openfda_drug_label",
                    max_records=1,
                    page_size=1,
                    sort=sort_value,
                ),
            )
            encoded = sort_value.replace(":", "%3A")
            self.assertIn(f"sort={encoded}", seen_urls[-1])

        calls_before = len(seen_urls)
        for bad_sort in ("", "   ", "id:desc", "effective_time:invalid"):
            with self.subTest(bad_sort=bad_sort), self.assertRaises(IngestionError):
                connector.fetch(
                    profile,
                    IngestionSpec(
                        source_id="openfda_drug_label",
                        max_records=1,
                        page_size=1,
                        sort=bad_sort,
                    ),
                )
        self.assertEqual(len(seen_urls), calls_before)

    def test_http_client_max_attempts_one_exposes_capped_retry_after_on_error(self):
        cases = (
            ("within_cap", 429, {"Retry-After": "45"}, 45.0),
            ("excessive_cap", 429, {"Retry-After": "86400"}, 60.0),
            ("missing_header", 503, None, None),
            ("inf_header", 429, {"Retry-After": "inf"}, None),
            ("nan_header", 429, {"Retry-After": "nan"}, None),
            ("negative_header", 429, {"Retry-After": "-5"}, None),
            ("non_retryable_400", 400, {"Retry-After": "15"}, None),
        )
        for name, code, headers, expected_retry_after in cases:
            with self.subTest(case=name):
                clock = _FakeClock()
                attempts = 0

                def transport(
                    request: urllib.request.Request,
                    timeout: float,
                    status_code=code,
                    hdrs=headers,
                ):
                    nonlocal attempts
                    attempts += 1
                    raise _make_http_error(request.full_url, status_code, hdrs)

                client = HttpJsonClient(
                    timeout_seconds=5.0,
                    retry_policy=RetryPolicy(max_attempts=1, base_backoff_seconds=0.5),
                    sleeper=clock.sleep,
                    transport=transport,
                )
                with self.assertRaises(HttpClientError) as ctx:
                    client.get_json("https://api.fda.gov/drug/label.json?limit=1")
                self.assertEqual(attempts, 1)
                self.assertEqual(clock.sleeps, [])
                self.assertEqual(ctx.exception.status_code, code)
                self.assertEqual(ctx.exception.retry_after_seconds, expected_retry_after)


def _raise_http_error(url: str, code: int):
    raise _make_http_error(url, code)


if __name__ == "__main__":
    unittest.main()
