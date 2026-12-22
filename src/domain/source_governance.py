from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from urllib.parse import urlsplit

VALID_TIERS = frozenset({"tier_1", "tier_2", "tier_3"})
VALID_DECISIONS = frozenset({"approved", "pending", "rejected"})
VALID_UPDATE_FREQUENCIES = frozenset({"daily", "weekly", "monthly", "irregular"})


class SourceGovernanceError(Exception):
    """Base error for M01 source governance checks."""


class SourceNotFoundError(SourceGovernanceError):
    """Raised when a requested source_id is not present in the catalog."""


class SourceNotApprovedError(SourceGovernanceError):
    """Raised when ingestion is attempted for a source without approved status."""


class InvalidSourceProfileError(SourceGovernanceError):
    """Raised when a source catalog entry fails schema or policy validation."""


@dataclass(frozen=True)
class RateLimitPolicy:
    """Access limits declared for an external source."""

    requests_per_minute: int
    requests_per_day_unauthenticated: int
    requests_per_day_authenticated: int | None
    max_limit_per_request: int
    max_skip: int | None = None


@dataclass(frozen=True)
class SourceProfile:
    """Governance profile for a single external data source."""

    source_id: str
    name: str
    base_url: str
    terms_url: str
    terms_summary: str
    rate_limit: RateLimitPolicy
    update_frequency: str
    trust_tier: str
    decision: str
    api_key_env_var: str | None = None
    record_id_fields: tuple[str, ...] = ()
    notes: str = ""


def _require_https_url(url: str, field_name: str) -> None:
    parsed = urlsplit(url.strip())
    if parsed.scheme != "https" or not parsed.netloc:
        raise InvalidSourceProfileError(f"{field_name} must be a valid https URL: {url!r}")


def _validate_positive_int(value: int, field_name: str) -> None:
    if isinstance(value, bool) or not isinstance(value, int) or value <= 0:
        raise InvalidSourceProfileError(f"{field_name} must be a positive integer")


def validate_source_profile(profile: SourceProfile) -> SourceProfile:
    """Validate required fields, HTTPS endpoints, rate limits and governance enums."""
    if not profile.source_id.strip():
        raise InvalidSourceProfileError("source_id must not be empty")
    if not profile.name.strip():
        raise InvalidSourceProfileError("name must not be empty")
    _require_https_url(profile.base_url, "base_url")
    _require_https_url(profile.terms_url, "terms_url")
    if not profile.terms_summary.strip():
        raise InvalidSourceProfileError("terms_summary must not be empty")
    if profile.update_frequency not in VALID_UPDATE_FREQUENCIES:
        raise InvalidSourceProfileError(
            f"update_frequency must be one of {sorted(VALID_UPDATE_FREQUENCIES)}"
        )
    if profile.trust_tier not in VALID_TIERS:
        raise InvalidSourceProfileError(f"trust_tier must be one of {sorted(VALID_TIERS)}")
    if profile.decision not in VALID_DECISIONS:
        raise InvalidSourceProfileError(f"decision must be one of {sorted(VALID_DECISIONS)}")
    if not profile.record_id_fields or any(not f.strip() for f in profile.record_id_fields):
        raise InvalidSourceProfileError("record_id_fields must contain at least one field name")

    rl = profile.rate_limit
    _validate_positive_int(rl.requests_per_minute, "rate_limit.requests_per_minute")
    _validate_positive_int(
        rl.requests_per_day_unauthenticated,
        "rate_limit.requests_per_day_unauthenticated",
    )
    if rl.requests_per_day_authenticated is not None:
        _validate_positive_int(
            rl.requests_per_day_authenticated,
            "rate_limit.requests_per_day_authenticated",
        )
    _validate_positive_int(rl.max_limit_per_request, "rate_limit.max_limit_per_request")
    if rl.max_skip is not None and (
        isinstance(rl.max_skip, bool) or not isinstance(rl.max_skip, int) or rl.max_skip < 0
    ):
        raise InvalidSourceProfileError("rate_limit.max_skip must be a non-negative integer")
    return profile


def require_approved_source(
    profiles: Mapping[str, SourceProfile],
    source_id: str,
) -> SourceProfile:
    """Return validated source profile if approved, otherwise raise a governance error."""
    if source_id not in profiles:
        raise SourceNotFoundError(f"Unknown source: {source_id}")
    profile = validate_source_profile(profiles[source_id])
    if profile.decision != "approved":
        raise SourceNotApprovedError(
            f"Source {source_id!r} is not approved (decision={profile.decision!r})"
        )
    return profile
