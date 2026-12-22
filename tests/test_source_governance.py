import json
import tempfile
import unittest
from pathlib import Path

from src.domain.source_governance import (
    InvalidSourceProfileError,
    RateLimitPolicy,
    SourceNotApprovedError,
    SourceNotFoundError,
    SourceProfile,
    require_approved_source,
    validate_source_profile,
)
from src.infrastructure.source_catalog import (
    DEFAULT_CATALOG_PATH,
    get_source_profile,
    list_source_profiles,
    load_source_catalog,
)


def _sample_entry(**overrides):
    entry = {
        "source_id": "sample_source",
        "name": "Sample Open Source",
        "base_url": "https://api.example.org/v1/items.json",
        "terms_url": "https://example.org/terms",
        "terms_summary": "Public research API with attribution and no clinical use.",
        "rate_limit": {
            "requests_per_minute": 60,
            "requests_per_day_unauthenticated": 1000,
            "requests_per_day_authenticated": 10000,
            "max_limit_per_request": 100,
            "max_skip": 5000,
        },
        "update_frequency": "weekly",
        "trust_tier": "tier_1",
        "decision": "approved",
        "api_key_env_var": "SAMPLE_API_KEY",
        "record_id_fields": ["id"],
        "notes": "Test fixture entry.",
    }
    entry.update(overrides)
    return entry


class SourceGovernanceTests(unittest.TestCase):
    def test_default_catalog_contains_approved_openfda_profile(self):
        catalog = load_source_catalog(DEFAULT_CATALOG_PATH)
        self.assertIn("openfda_drug_label", catalog)
        profile = catalog["openfda_drug_label"]
        self.assertEqual(profile.base_url, "https://api.fda.gov/drug/label.json")
        self.assertEqual(profile.terms_url, "https://open.fda.gov/terms/")
        self.assertIn("clinical", profile.terms_summary.lower())
        self.assertEqual(profile.update_frequency, "weekly")
        self.assertEqual(profile.trust_tier, "tier_1")
        self.assertEqual(profile.decision, "approved")
        self.assertEqual(profile.api_key_env_var, "OPENFDA_API_KEY")
        self.assertEqual(profile.record_id_fields, ("set_id", "version"))
        self.assertEqual(profile.rate_limit.requests_per_minute, 240)
        self.assertEqual(profile.rate_limit.requests_per_day_unauthenticated, 1000)
        self.assertEqual(profile.rate_limit.requests_per_day_authenticated, 120000)
        self.assertEqual(profile.rate_limit.max_limit_per_request, 1000)
        self.assertEqual(profile.rate_limit.max_skip, 25000)

    def test_require_approved_source_blocks_missing_pending_and_rejected(self):
        approved = SourceProfile(
            source_id="ok_src",
            name="Approved Source",
            base_url="https://api.example.org/ok.json",
            terms_url="https://example.org/terms",
            terms_summary="Allowed for ingestion.",
            rate_limit=RateLimitPolicy(60, 1000, None, 100, 1000),
            update_frequency="weekly",
            trust_tier="tier_1",
            decision="approved",
            record_id_fields=("set_id", "version"),
        )
        pending = SourceProfile(
            source_id="pending_src",
            name="Pending Source",
            base_url="https://api.example.org/pending.json",
            terms_url="https://example.org/terms",
            terms_summary="Under ToS review.",
            rate_limit=RateLimitPolicy(60, 1000, None, 100, 1000),
            update_frequency="monthly",
            trust_tier="tier_2",
            decision="pending",
            record_id_fields=("id",),
        )
        rejected = SourceProfile(
            source_id="rejected_src",
            name="Rejected Source",
            base_url="https://api.example.org/rejected.json",
            terms_url="https://example.org/terms",
            terms_summary="Scraping prohibited.",
            rate_limit=RateLimitPolicy(60, 1000, None, 100, 1000),
            update_frequency="daily",
            trust_tier="tier_3",
            decision="rejected",
            record_id_fields=("id",),
        )
        catalog = {
            "ok_src": approved,
            "pending_src": pending,
            "rejected_src": rejected,
        }

        self.assertEqual(require_approved_source(catalog, "ok_src"), approved)
        with self.assertRaises(SourceNotFoundError):
            require_approved_source(catalog, "unknown_src")
        with self.assertRaises(SourceNotApprovedError):
            require_approved_source(catalog, "pending_src")
        with self.assertRaises(SourceNotApprovedError):
            require_approved_source(catalog, "rejected_src")

    def test_validate_source_profile_rejects_invalid_fields(self):
        valid = SourceProfile(
            source_id="valid_src",
            name="Valid",
            base_url="https://api.example.org/v1",
            terms_url="https://example.org/tos",
            terms_summary="Open data terms.",
            rate_limit=RateLimitPolicy(60, 1000, 5000, 100, 1000),
            update_frequency="weekly",
            trust_tier="tier_1",
            decision="approved",
            record_id_fields=("id",),
        )
        self.assertEqual(validate_source_profile(valid), valid)

        invalid_cases = [
            SourceProfile(**{**valid.__dict__, "base_url": "http://insecure.example.org"}),
            SourceProfile(**{**valid.__dict__, "terms_url": "not-a-url"}),
            SourceProfile(**{**valid.__dict__, "terms_summary": "   "}),
            SourceProfile(**{**valid.__dict__, "trust_tier": "tier_9"}),
            SourceProfile(**{**valid.__dict__, "decision": "maybe"}),
            SourceProfile(**{**valid.__dict__, "update_frequency": "hourly"}),
            SourceProfile(**{**valid.__dict__, "record_id_fields": ()}),
            SourceProfile(
                **{
                    **valid.__dict__,
                    "rate_limit": RateLimitPolicy(0, 1000, None, 100, None),
                }
            ),
        ]
        for broken in invalid_cases:
            with self.assertRaises(InvalidSourceProfileError):
                validate_source_profile(broken)

    def test_catalog_file_validation_and_lookup_helpers(self):
        with tempfile.TemporaryDirectory() as tmp_dir:
            tmp_path = Path(tmp_dir)
            good_file = tmp_path / "good_catalog.json"
            good_file.write_text(
                json.dumps(
                    {
                        "sources": [
                            _sample_entry(source_id="z_source"),
                            _sample_entry(source_id="a_source", decision="pending"),
                        ]
                    }
                ),
                encoding="utf-8",
            )

            profiles = list_source_profiles(good_file)
            self.assertEqual([p.source_id for p in profiles], ["a_source", "z_source"])
            self.assertEqual(get_source_profile("z_source", good_file).source_id, "z_source")
            with self.assertRaises(SourceNotFoundError):
                get_source_profile("missing", good_file)

            dup_file = tmp_path / "dup_catalog.json"
            dup_file.write_text(
                json.dumps({"sources": [_sample_entry(), _sample_entry()]}),
                encoding="utf-8",
            )
            with self.assertRaises(InvalidSourceProfileError):
                load_source_catalog(dup_file)

            bad_json = tmp_path / "bad_catalog.json"
            bad_json.write_text("{not valid json", encoding="utf-8")
            with self.assertRaises(InvalidSourceProfileError):
                load_source_catalog(bad_json)

    def test_catalog_loader_rejects_null_strings_and_non_string_api_key_env_var(self):
        with tempfile.TemporaryDirectory() as tmp_dir:
            tmp_path = Path(tmp_dir)
            bad_entries = [
                _sample_entry(terms_summary=None),
                _sample_entry(source_id=None),
                _sample_entry(notes=None),
                _sample_entry(api_key_env_var=123),
                _sample_entry(api_key_env_var="   "),
            ]
            for index, entry in enumerate(bad_entries):
                cat_file = tmp_path / f"bad_{index}.json"
                cat_file.write_text(json.dumps({"sources": [entry]}), encoding="utf-8")
                with self.assertRaises(InvalidSourceProfileError):
                    load_source_catalog(cat_file)


if __name__ == "__main__":
    unittest.main()
