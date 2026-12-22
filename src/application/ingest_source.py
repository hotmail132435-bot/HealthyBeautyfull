from __future__ import annotations

from collections.abc import Mapping

from src.domain.ingestion import (
    MAX_SAMPLE_LIMIT,
    IngestionError,
    IngestionReport,
    IngestionSpec,
    RawRecordStore,
    SourceConnector,
)
from src.domain.source_governance import SourceProfile, require_approved_source


def ingest_source(
    spec: IngestionSpec,
    profiles: Mapping[str, SourceProfile],
    connector: SourceConnector,
    store: RawRecordStore,
) -> IngestionReport:
    """Enforce M01 governance approval, fetch sample records, and persist idempotently."""
    profile = require_approved_source(profiles, spec.source_id)
    if spec.max_records <= 0 or spec.max_records > MAX_SAMPLE_LIMIT:
        raise IngestionError(
            f"max_records must be between 1 and {MAX_SAMPLE_LIMIT}, got {spec.max_records}"
        )
    if spec.page_size <= 0:
        raise IngestionError(f"page_size must be positive, got {spec.page_size}")
    if spec.skip_start < 0:
        raise IngestionError(f"skip_start must be non-negative, got {spec.skip_start}")
    if profile.rate_limit.max_skip is not None and spec.skip_start > profile.rate_limit.max_skip:
        raise IngestionError(
            f"skip_start {spec.skip_start} exceeds max_skip {profile.rate_limit.max_skip}"
        )

    batch = connector.fetch(profile, spec)
    return store.write_batch(spec, batch)
