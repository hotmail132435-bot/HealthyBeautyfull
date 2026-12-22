from __future__ import annotations

import logging
import os
from collections.abc import Callable, Mapping
from datetime import UTC, datetime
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

    def _resolve_api_key(self, profile: SourceProfile) -> str:
        if not profile.api_key_env_var:
            return ""
        env = os.environ if self.environ is None else self.environ
        return str(env.get(profile.api_key_env_var, "")).strip()

    def fetch(self, profile: SourceProfile, spec: IngestionSpec) -> FetchBatch:
        """Fetch paginated openFDA drug label records within sample and rate limits."""
        api_key = self._resolve_api_key(profile)
        limiter = RateLimiter(
            requests_per_minute=profile.rate_limit.requests_per_minute,
            sleeper=self.http_client.sleeper,
        )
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
            if api_key:
                params.append(("api_key", api_key))

            request_url = f"{profile.base_url}?{urlencode(params)}"
            clean_url = sanitize_url(request_url)
            payload = self.http_client.get_json(request_url, rate_limiter=limiter)
            pages_fetched += 1
            request_urls.append(clean_url)

            results = payload.get("results")
            if results is None:
                results = []
            if not isinstance(results, list):
                raise IngestionError("openFDA response 'results' must be a list")
            if not results:
                break

            for item in results:
                if not isinstance(item, dict):
                    raise IngestionError("openFDA result item must be a JSON object")
                set_id = str(item.get("set_id", "")).strip()
                version = str(item.get("version", "")).strip()
                if not set_id or not version:
                    raise RecordIdentityError(
                        "openFDA record missing required 'set_id' or 'version'"
                    )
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
