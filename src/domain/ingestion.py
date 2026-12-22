from __future__ import annotations

import hashlib
import json
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any, Protocol

from src.domain.source_governance import SourceProfile

DEFAULT_SAMPLE_LIMIT = 100
MAX_SAMPLE_LIMIT = 500


class IngestionError(Exception):
    """Base error for M02 ingestion and storage operations."""


class RecordIdentityError(IngestionError):
    """Raised when a fetched record lacks required identity fields."""


class ContentConflictError(IngestionError):
    """Raised when an existing record identity is seen with a different content hash."""


class HttpClientError(IngestionError):
    """Raised when an HTTP request fails or exhausts retries."""

    def __init__(self, message: str, status_code: int | None = None) -> None:
        super().__init__(message)
        self.status_code = status_code


def compute_payload_sha256(payload: Mapping[str, Any]) -> str:
    """Compute a deterministic SHA-256 hex digest for raw payload integrity checks."""
    canonical = json.dumps(
        payload,
        sort_keys=True,
        ensure_ascii=False,
        separators=(",", ":"),
    ).encode("utf-8")
    return hashlib.sha256(canonical).hexdigest()


@dataclass(frozen=True)
class RawRecord:
    """Immutable raw record wrapper with provenance metadata."""

    source_id: str
    record_key: str
    identity: Mapping[str, str]
    source_url: str
    fetched_at: str
    payload: Mapping[str, Any]
    payload_sha256: str


@dataclass(frozen=True)
class IngestionSpec:
    """Parameters controlling a single sample ingestion run."""

    source_id: str
    max_records: int = DEFAULT_SAMPLE_LIMIT
    page_size: int = DEFAULT_SAMPLE_LIMIT
    search_query: str | None = None
    skip_start: int = 0


@dataclass(frozen=True)
class FetchBatch:
    """Collection of fetched raw records and request telemetry for one run."""

    records: tuple[RawRecord, ...]
    pages_fetched: int
    request_urls: tuple[str, ...]
    fetched_at: str


@dataclass(frozen=True)
class IngestionReport:
    """Summary counts and output paths returned after persisting a batch."""

    source_id: str
    fetched_at: str
    records_fetched: int
    records_written: int
    records_skipped_duplicate: int
    pages_fetched: int
    request_urls: tuple[str, ...]
    output_dir: str
    manifest_path: str


class SourceConnector(Protocol):
    """Contract implemented by each external source connector."""

    def fetch(self, profile: SourceProfile, spec: IngestionSpec) -> FetchBatch:
        ...


class RawRecordStore(Protocol):
    """Contract implemented by raw landing storage backends."""

    def write_batch(self, spec: IngestionSpec, batch: FetchBatch) -> IngestionReport:
        ...
