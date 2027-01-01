import hashlib
import json
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any, Protocol

from src.domain.source_governance import SourceProfile

DEFAULT_SAMPLE_LIMIT = 100
MAX_SAMPLE_LIMIT = 500


class IngestionError(Exception):
    pass


class RecordIdentityError(IngestionError):
    pass


class ContentConflictError(IngestionError):
    pass


class HttpClientError(IngestionError):
    def __init__(
        self,
        message: str,
        status_code: int | None = None,
        retry_after_seconds: float | None = None,
    ) -> None:
        super().__init__(message)
        self.status_code = status_code
        self.retry_after_seconds = retry_after_seconds


def compute_payload_sha256(payload: Mapping[str, Any]) -> str:
    canonical = json.dumps(
        payload,
        sort_keys=True,
        ensure_ascii=False,
        separators=(",", ":"),
    ).encode("utf-8")
    return hashlib.sha256(canonical).hexdigest()


@dataclass(frozen=True)
class RawRecord:
    source_id: str
    record_key: str
    identity: Mapping[str, str]
    source_url: str
    fetched_at: str
    payload: Mapping[str, Any]
    payload_sha256: str


@dataclass(frozen=True)
class IngestionSpec:
    source_id: str
    max_records: int = DEFAULT_SAMPLE_LIMIT
    page_size: int = DEFAULT_SAMPLE_LIMIT
    search_query: str | None = None
    skip_start: int = 0
    sort: str | None = None


@dataclass(frozen=True)
class FetchBatch:
    records: tuple[RawRecord, ...]
    pages_fetched: int
    request_urls: tuple[str, ...]
    fetched_at: str


@dataclass(frozen=True)
class IngestionReport:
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
