import logging
import os
from collections.abc import Callable, Mapping
from datetime import UTC, datetime
from typing import Any
from urllib.parse import urlencode

from src.domain.ingestion import (
    FetchBatch,
    IngestionError,
    IngestionSpec,
    RawRecord,
    RecordIdentityError,
    compute_payload_sha256,
)
from src.domain.source_governance import SourceProfile
from src.infrastructure.http_client import HttpJsonClient, RateLimiter, sanitize_url

logger = logging.getLogger(__name__)
ALLOWED_OPENFDA_SORTS = frozenset({"effective_time:desc", "effective_time:asc"})


def _extract_identity_value(item: Mapping[str, Any], field_name: str) -> str:
    value = item.get(field_name)
    if isinstance(value, bool) or not isinstance(value, str | int):
        raise RecordIdentityError(f"openFDA record missing or invalid {field_name!r}")
    cleaned = str(value).strip()
    if not cleaned:
        raise RecordIdentityError(f"openFDA record missing or invalid {field_name!r}")
    return cleaned


class OpenFDADrugLabelConnector:
    """Connector for the openFDA drug product labeling endpoint."""

    def __init__(
        self,
        http_client: HttpJsonClient | None = None,
        environ: Mapping[str, str] | None = None,
        now_fn: Callable[[], datetime] | None = None,
    ) -> None:
        self.http_client = http_client or HttpJsonClient()
        self.environ = environ
        self.now_fn = now_fn or (lambda: datetime.now(UTC))
        self._limiters: dict[str, RateLimiter] = {}

    def fetch(self, profile: SourceProfile, spec: IngestionSpec) -> FetchBatch:
        """Fetch paginated openFDA drug label records within sample and rate limits."""
        sort_value: str | None = None
        if spec.sort is not None:
            sort_value = spec.sort.strip()
            if sort_value not in ALLOWED_OPENFDA_SORTS:
                allowed = ", ".join(sorted(ALLOWED_OPENFDA_SORTS))
                raise IngestionError(f"Unsupported sort {spec.sort!r}; allowed: {allowed}")
        env = os.environ if self.environ is None else self.environ
        api_key = (
            str(env.get(profile.api_key_env_var, "")).strip() if profile.api_key_env_var else ""
        )
        rpm = profile.rate_limit.requests_per_minute
        limiter = self._limiters.get(profile.source_id)
        if limiter is None or limiter.requests_per_minute != rpm:
            limiter = RateLimiter(
                requests_per_minute=rpm,
                clock=self.http_client.clock,
                sleeper=self.http_client.sleeper,
            )
            self._limiters[profile.source_id] = limiter
        fetched_at = self.now_fn().astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")

        records: list[RawRecord] = []
        request_urls: list[str] = []
        pages_fetched = 0
        skip = spec.skip_start

        while len(records) < spec.max_records:
            if profile.rate_limit.max_skip is not None and skip > profile.rate_limit.max_skip:
                break
            remaining = spec.max_records - len(records)
            page_limit = min(
                spec.page_size,
                remaining,
                profile.rate_limit.max_limit_per_request,
            )
            params: list[tuple[str, str]] = [
                ("limit", str(page_limit)),
                ("skip", str(skip)),
            ]
            if spec.search_query:
                params.append(("search", spec.search_query))
            if sort_value is not None:
                params.append(("sort", sort_value))
            if api_key:
                params.append(("api_key", api_key))

            request_url = f"{profile.base_url}?{urlencode(params)}"
            clean_url = sanitize_url(request_url)
            payload = self.http_client.get_json(request_url, rate_limiter=limiter)
            pages_fetched += 1
            request_urls.append(clean_url)

            results = [] if payload.get("results") is None else payload.get("results")
            if not isinstance(results, list):
                raise IngestionError("openFDA response 'results' must be a list")
            if not results:
                break

            for item in results:
                if not isinstance(item, dict):
                    raise IngestionError("openFDA result item must be a JSON object")
                set_id = _extract_identity_value(item, "set_id")
                version = _extract_identity_value(item, "version")
                records.append(
                    RawRecord(
                        source_id=profile.source_id,
                        record_key=f"{set_id}:{version}",
                        identity={"set_id": set_id, "version": version},
                        source_url=clean_url,
                        fetched_at=fetched_at,
                        payload=item,
                        payload_sha256=compute_payload_sha256(item),
                    )
                )
                if len(records) >= spec.max_records:
                    break

            skip += len(results)
            meta = payload.get("meta")
            total = (
                meta.get("results", {}).get("total")
                if isinstance(meta, dict) and isinstance(meta.get("results"), dict)
                else None
            )
            if len(results) < page_limit or (isinstance(total, int) and skip >= total):
                break

        logger.info(
            "fetched %d records across %d page(s) from %s",
            len(records),
            pages_fetched,
            profile.source_id,
        )
        return FetchBatch(
            records=tuple(records),
            pages_fetched=pages_fetched,
            request_urls=tuple(request_urls),
            fetched_at=fetched_at,
        )
