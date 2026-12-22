from __future__ import annotations

import json
import time
import urllib.error
import urllib.request
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

from src.domain.ingestion import HttpClientError

SENSITIVE_QUERY_PARAMS = frozenset({"api_key", "apikey", "key", "token"})


def sanitize_url(url: str) -> str:
    """Strip credential query parameters before persisting or logging URLs."""
    parsed = urlsplit(url)
    kept = [
        (key, value)
        for key, value in parse_qsl(parsed.query, keep_blank_values=True)
        if key.lower() not in SENSITIVE_QUERY_PARAMS
    ]
    return urlunsplit(
        (parsed.scheme, parsed.netloc, parsed.path, urlencode(kept, doseq=True), parsed.fragment)
    )


class RateLimiter:
    """Simple minimum-interval rate limiter using requests-per-minute."""

    def __init__(
        self,
        requests_per_minute: int,
        clock: Callable[[], float] = time.monotonic,
        sleeper: Callable[[float], None] = time.sleep,
    ) -> None:
        if requests_per_minute <= 0:
            raise ValueError("requests_per_minute must be positive")
        self.requests_per_minute = requests_per_minute
        self.clock = clock
        self.sleeper = sleeper
        self._min_interval = 60.0 / requests_per_minute
        self._last_request_at: float | None = None

    def wait_if_needed(self) -> float:
        """Sleep until the minimum request interval has elapsed and return wait seconds."""
        now = self.clock()
        waited = 0.0
        if self._last_request_at is not None:
            remaining = self._min_interval - (now - self._last_request_at)
            if remaining > 0:
                self.sleeper(remaining)
                waited = remaining
                now = self.clock()
        self._last_request_at = now
        return waited


@dataclass(frozen=True)
class RetryPolicy:
    """Retry configuration for transient HTTP and network failures."""

    max_attempts: int = 3
    base_backoff_seconds: float = 0.5
    retryable_status_codes: frozenset[int] = frozenset({429, 500, 502, 503, 504})


def _default_urlopen(request: urllib.request.Request, timeout: float) -> Any:
    return urllib.request.urlopen(request, timeout=timeout)


def _retry_after_seconds(headers: Any, fallback: float) -> float:
    if headers is None:
        return fallback
    raw = headers.get("Retry-After")
    if raw is None:
        return fallback
    try:
        return max(0.0, float(str(raw).strip()))
    except ValueError:
        return fallback


class HttpJsonClient:
    """Standard-library JSON HTTP client with explicit timeout, rate limit and retries."""

    def __init__(
        self,
        timeout_seconds: float = 15.0,
        retry_policy: RetryPolicy | None = None,
        sleeper: Callable[[float], None] = time.sleep,
        transport: Callable[[urllib.request.Request, float], Any] | None = None,
    ) -> None:
        if timeout_seconds <= 0:
            raise ValueError("timeout_seconds must be positive")
        policy = retry_policy or RetryPolicy()
        if policy.max_attempts < 1:
            raise ValueError("retry_policy.max_attempts must be at least 1")
        self.timeout_seconds = float(timeout_seconds)
        self.retry_policy = policy
        self.sleeper = sleeper
        self.transport = transport or _default_urlopen

    def get_json(
        self,
        url: str,
        rate_limiter: RateLimiter | None = None,
    ) -> dict[str, Any]:
        """Fetch a JSON object from an HTTP(S) URL with rate limiting and retries."""
        parsed = urlsplit(url)
        if parsed.scheme not in {"http", "https"} or not parsed.netloc:
            raise HttpClientError(f"Unsupported URL: {sanitize_url(url)}")
        safe_url = sanitize_url(url)
        headers = {
            "Accept": "application/json",
            "User-Agent": "HealthBeauty-Ingestion/1.0",
        }

        for attempt in range(1, self.retry_policy.max_attempts + 1):
            if rate_limiter is not None:
                rate_limiter.wait_if_needed()
            request = urllib.request.Request(url, headers=headers, method="GET")
            try:
                with self.transport(request, self.timeout_seconds) as response:
                    raw_bytes = response.read()
                decoded = json.loads(raw_bytes.decode("utf-8"))
                if not isinstance(decoded, dict):
                    raise HttpClientError(f"Expected JSON object from {safe_url}")
                return decoded
            except urllib.error.HTTPError as error:
                status = error.code
                retry_after = _retry_after_seconds(
                    error.headers,
                    self.retry_policy.base_backoff_seconds * (2 ** (attempt - 1)),
                )
                error.close()
                if (
                    status in self.retry_policy.retryable_status_codes
                    and attempt < self.retry_policy.max_attempts
                ):
                    self.sleeper(retry_after)
                    continue
                raise HttpClientError(
                    f"HTTP {status} for {safe_url}",
                    status_code=status,
                ) from error
            except (urllib.error.URLError, TimeoutError, OSError) as error:
                if attempt < self.retry_policy.max_attempts:
                    backoff = self.retry_policy.base_backoff_seconds * (2 ** (attempt - 1))
                    self.sleeper(backoff)
                    continue
                raise HttpClientError(
                    f"Network error for {safe_url}: {type(error).__name__}"
                ) from error
            except (UnicodeDecodeError, json.JSONDecodeError) as error:
                raise HttpClientError(f"Invalid JSON payload from {safe_url}") from error

        raise HttpClientError(f"Exhausted retries for {safe_url}")
