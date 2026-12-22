from __future__ import annotations

import json
from pathlib import Path

from src.domain.source_governance import (
    InvalidSourceProfileError,
    RateLimitPolicy,
    SourceNotFoundError,
    SourceProfile,
    validate_source_profile,
)

DEFAULT_CATALOG_PATH = Path(__file__).resolve().parent / "sources" / "catalog.json"


def _parse_rate_limit(raw: object) -> RateLimitPolicy:
    if not isinstance(raw, dict):
        raise InvalidSourceProfileError("rate_limit must be a JSON object")
    try:
        return RateLimitPolicy(
            requests_per_minute=raw["requests_per_minute"],
            requests_per_day_unauthenticated=raw["requests_per_day_unauthenticated"],
            requests_per_day_authenticated=raw.get("requests_per_day_authenticated"),
            max_limit_per_request=raw["max_limit_per_request"],
            max_skip=raw.get("max_skip"),
        )
    except KeyError as error:
        raise InvalidSourceProfileError(f"Missing rate_limit field: {error.args[0]}") from error


def _parse_source_profile(raw: object) -> SourceProfile:
    if not isinstance(raw, dict):
        raise InvalidSourceProfileError("Each catalog entry must be a JSON object")
    try:
        record_fields_raw = raw["record_id_fields"]
        if not isinstance(record_fields_raw, list) or not all(
            isinstance(field, str) for field in record_fields_raw
        ):
            raise InvalidSourceProfileError("record_id_fields must be a list of strings")
        profile = SourceProfile(
            source_id=str(raw["source_id"]),
            name=str(raw["name"]),
            base_url=str(raw["base_url"]),
            terms_url=str(raw["terms_url"]),
            terms_summary=str(raw["terms_summary"]),
            rate_limit=_parse_rate_limit(raw["rate_limit"]),
            update_frequency=str(raw["update_frequency"]),
            trust_tier=str(raw["trust_tier"]),
            decision=str(raw["decision"]),
            api_key_env_var=raw.get("api_key_env_var"),
            record_id_fields=tuple(record_fields_raw),
            notes=str(raw.get("notes", "")),
        )
    except KeyError as error:
        raise InvalidSourceProfileError(f"Missing source profile field: {error.args[0]}") from error
    return validate_source_profile(profile)


def load_source_catalog(catalog_path: Path | None = None) -> dict[str, SourceProfile]:
    """Load and validate all M01 source profiles from a JSON catalog file."""
    path = Path(catalog_path or DEFAULT_CATALOG_PATH)
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except OSError as error:
        raise InvalidSourceProfileError(f"Cannot read catalog file {path}: {error}") from error
    except json.JSONDecodeError as error:
        raise InvalidSourceProfileError(f"Invalid catalog JSON in {path}: {error}") from error

    if not isinstance(payload, dict) or not isinstance(payload.get("sources"), list):
        raise InvalidSourceProfileError("Catalog JSON must be an object with a 'sources' list")

    catalog: dict[str, SourceProfile] = {}
    for entry in payload["sources"]:
        profile = _parse_source_profile(entry)
        if profile.source_id in catalog:
            raise InvalidSourceProfileError(f"Duplicate source_id in catalog: {profile.source_id}")
        catalog[profile.source_id] = profile
    return catalog


def get_source_profile(
    source_id: str,
    catalog_path: Path | None = None,
) -> SourceProfile:
    """Return a validated profile by source_id or raise SourceNotFoundError."""
    catalog = load_source_catalog(catalog_path)
    if source_id not in catalog:
        raise SourceNotFoundError(f"Unknown source: {source_id}")
    return catalog[source_id]


def list_source_profiles(catalog_path: Path | None = None) -> list[SourceProfile]:
    """Return all validated source profiles sorted by source_id."""
    catalog = load_source_catalog(catalog_path)
    return [catalog[key] for key in sorted(catalog)]
