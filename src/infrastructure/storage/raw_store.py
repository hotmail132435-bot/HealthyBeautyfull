from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
from typing import Any

from src.domain.ingestion import (
    ContentConflictError,
    FetchBatch,
    IngestionError,
    IngestionReport,
    IngestionSpec,
    RawRecord,
)

PROJECT_ROOT = Path(__file__).resolve().parents[3]
DEFAULT_RAW_ROOT = PROJECT_ROOT / "data" / "raw"


def _atomic_write_json(path: Path, payload: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = path.with_suffix(path.suffix + ".tmp")
    tmp_path.write_text(
        json.dumps(payload, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    os.replace(tmp_path, path)


class JsonlRawRecordStore:
    """Append-only raw JSONL landing store keyed by (source_id, record_key)."""

    def __init__(self, raw_root: Path | None = None) -> None:
        self.raw_root = (
            Path(raw_root).resolve() if raw_root is not None else DEFAULT_RAW_ROOT.resolve()
        )

    def _source_dir(self, source_id: str) -> Path:
        if not source_id or "/" in source_id or "\\" in source_id or ".." in source_id:
            raise IngestionError(f"Invalid source_id for storage path: {source_id!r}")
        source_dir = (self.raw_root / source_id).resolve()
        if self.raw_root not in source_dir.parents:
            raise IngestionError(f"Unsafe storage directory for {source_id!r}")
        return source_dir

    def _load_index(self, index_path: Path) -> dict[str, dict[str, Any]]:
        if not index_path.is_file():
            return {}
        try:
            loaded = json.loads(index_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as error:
            raise IngestionError(f"Cannot read raw index {index_path}: {error}") from error
        if not isinstance(loaded, dict):
            raise IngestionError(f"Corrupt raw index {index_path}: expected JSON object")
        return loaded

    def write_batch(self, spec: IngestionSpec, batch: FetchBatch) -> IngestionReport:
        """Persist new raw records idempotently and verify content hash on known keys."""
        source_dir = self._source_dir(spec.source_id)
        source_dir.mkdir(parents=True, exist_ok=True)
        records_path = source_dir / "records.jsonl"
        index_path = source_dir / "index.json"
        manifests_dir = source_dir / "manifests"

        index = self._load_index(index_path)
        seen_hashes: dict[str, str] = {
            key: str(entry["payload_sha256"]) for key, entry in index.items()
        }

        to_write: list[RawRecord] = []
        pending_index: dict[str, dict[str, Any]] = {}
        skipped_duplicate = 0

        for record in batch.records:
            existing_hash = seen_hashes.get(record.record_key)
            if existing_hash is not None:
                if existing_hash != record.payload_sha256:
                    raise ContentConflictError(
                        f"Content hash mismatch for {record.source_id} key "
                        f"{record.record_key!r}: existing={existing_hash}, "
                        f"incoming={record.payload_sha256}"
                    )
                skipped_duplicate += 1
                continue
            seen_hashes[record.record_key] = record.payload_sha256
            to_write.append(record)
            pending_index[record.record_key] = {
                "identity": dict(record.identity),
                "payload_sha256": record.payload_sha256,
                "fetched_at": record.fetched_at,
                "source_url": record.source_url,
            }

        if to_write:
            lines = []
            for record in to_write:
                envelope = {
                    "source_id": record.source_id,
                    "record_key": record.record_key,
                    "identity": dict(record.identity),
                    "source_url": record.source_url,
                    "fetched_at": record.fetched_at,
                    "ingest_date": record.fetched_at[:10],
                    "payload_sha256": record.payload_sha256,
                    "payload": record.payload,
                }
                lines.append(json.dumps(envelope, ensure_ascii=False) + "\n")
            with records_path.open("a", encoding="utf-8") as handle:
                handle.writelines(lines)
            index.update(pending_index)
            _atomic_write_json(index_path, index)

        manifest_seed = json.dumps(
            {
                "fetched_at": batch.fetched_at,
                "keys": [record.record_key for record in batch.records],
                "written": len(to_write),
            },
            sort_keys=True,
        ).encode("utf-8")
        short_hash = hashlib.sha256(manifest_seed).hexdigest()[:8]
        safe_ts = batch.fetched_at.replace(":", "").replace("-", "")
        manifest_path = manifests_dir / f"{safe_ts}_{short_hash}.json"
        manifest_payload = {
            "source_id": spec.source_id,
            "fetched_at": batch.fetched_at,
            "records_fetched": len(batch.records),
            "records_written": len(to_write),
            "records_skipped_duplicate": skipped_duplicate,
            "pages_fetched": batch.pages_fetched,
            "request_urls": list(batch.request_urls),
            "records_file": str(records_path),
            "total_unique_records": len(index),
        }
        _atomic_write_json(manifest_path, manifest_payload)

        return IngestionReport(
            source_id=spec.source_id,
            fetched_at=batch.fetched_at,
            records_fetched=len(batch.records),
            records_written=len(to_write),
            records_skipped_duplicate=skipped_duplicate,
            pages_fetched=batch.pages_fetched,
            request_urls=batch.request_urls,
            output_dir=str(source_dir),
            manifest_path=str(manifest_path),
        )
