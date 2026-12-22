import hashlib
import json
import os
import tempfile
from collections.abc import Iterator
from contextlib import contextmanager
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
    tmp_path: Path | None = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="w",
            encoding="utf-8",
            dir=path.parent,
            prefix=f".{path.stem}_",
            suffix=".tmp",
            delete=False,
        ) as handle:
            tmp_path = Path(handle.name)
            handle.write(json.dumps(payload, ensure_ascii=False, indent=2) + "\n")
        os.replace(tmp_path, path)
    except Exception:
        if tmp_path is not None:
            tmp_path.unlink(missing_ok=True)
        raise


@contextmanager
def _source_lock(lock_path: Path) -> Iterator[None]:
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    with lock_path.open("a+b") as handle:
        if lock_path.stat().st_size == 0:
            handle.write(b" ")
            handle.flush()
        if os.name == "nt":
            import msvcrt

            handle.seek(0)
            msvcrt.locking(handle.fileno(), msvcrt.LK_LOCK, 1)
            try:
                yield
            finally:
                handle.seek(0)
                msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)
        else:
            import fcntl

            fcntl.flock(handle.fileno(), fcntl.LOCK_EX)
            try:
                yield
            finally:
                fcntl.flock(handle.fileno(), fcntl.LOCK_UN)


class JsonlRawRecordStore:
    """Append-only raw JSONL landing store keyed by (source_id, record_key)."""

    def __init__(self, raw_root: Path | None = None) -> None:
        self.raw_root = Path(raw_root or DEFAULT_RAW_ROOT).resolve()

    def _source_dir(self, source_id: str) -> Path:
        source_dir = (self.raw_root / source_id).resolve()
        if not source_id or source_dir.parent != self.raw_root:
            raise IngestionError(f"Invalid source_id for storage path: {source_id!r}")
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
        for key, entry in loaded.items():
            if not isinstance(entry, dict) or not isinstance(entry.get("payload_sha256"), str):
                raise IngestionError(f"Corrupt raw index entry for {key!r} in {index_path}")
        return loaded

    def _count_records_lines(self, records_path: Path) -> int:
        if not records_path.is_file():
            return 0
        with records_path.open("r", encoding="utf-8") as handle:
            return sum(1 for line in handle if line.strip())

    def _reconcile_index(
        self,
        records_path: Path,
        index_path: Path,
        index: dict[str, dict[str, Any]],
    ) -> dict[str, dict[str, Any]]:
        if not records_path.is_file():
            return index
        if index_path.is_file() and self._count_records_lines(records_path) == len(index):
            return index
        rebuilt: dict[str, dict[str, Any]] = dict(index)
        changed = False
        with records_path.open("r", encoding="utf-8") as handle:
            for line_no, raw_line in enumerate(handle, start=1):
                stripped = raw_line.strip()
                if not stripped:
                    continue
                try:
                    envelope = json.loads(stripped)
                except json.JSONDecodeError as error:
                    raise IngestionError(
                        f"Corrupt raw record at {records_path}:{line_no}: {error}"
                    ) from error
                if (
                    not isinstance(envelope, dict)
                    or not isinstance(envelope.get("record_key"), str)
                    or not envelope["record_key"]
                ):
                    raise IngestionError(f"Corrupt raw record at {records_path}:{line_no}")
                key = envelope["record_key"]
                payload_sha = envelope.get("payload_sha256")
                if not isinstance(payload_sha, str) or not payload_sha:
                    raise IngestionError(f"Corrupt raw record at {records_path}:{line_no}")
                existing = rebuilt.get(key)
                if existing is not None:
                    if existing["payload_sha256"] != payload_sha:
                        raise ContentConflictError(
                            f"Content hash mismatch while reconciling {key!r}"
                        )
                    continue
                rebuilt[key] = {
                    "identity": dict(envelope.get("identity", {})),
                    "payload_sha256": payload_sha,
                    "fetched_at": envelope.get("fetched_at", ""),
                    "source_url": envelope.get("source_url", ""),
                }
                changed = True
        if changed or not index_path.is_file():
            _atomic_write_json(index_path, rebuilt)
        return rebuilt

    def _write_manifest(
        self,
        manifests_dir: Path,
        records_path: Path,
        spec: IngestionSpec,
        batch: FetchBatch,
        written: int,
        skipped_duplicate: int,
        total_unique: int,
    ) -> Path:
        manifest_seed = json.dumps(
            {
                "fetched_at": batch.fetched_at,
                "keys": [record.record_key for record in batch.records],
                "request_urls": list(batch.request_urls),
                "written": written,
                "skipped_duplicate": skipped_duplicate,
            },
            sort_keys=True,
        ).encode("utf-8")
        short_hash = hashlib.sha256(manifest_seed).hexdigest()[:8]
        safe_ts = batch.fetched_at.replace(":", "").replace("-", "")
        manifest_path = manifests_dir / f"{safe_ts}_{short_hash}.json"
        suffix_num = 1
        while manifest_path.exists():
            manifest_path = manifests_dir / f"{safe_ts}_{short_hash}_{suffix_num}.json"
            suffix_num += 1
        _atomic_write_json(
            manifest_path,
            {
                "source_id": spec.source_id,
                "fetched_at": batch.fetched_at,
                "records_fetched": len(batch.records),
                "records_written": written,
                "records_skipped_duplicate": skipped_duplicate,
                "pages_fetched": batch.pages_fetched,
                "request_urls": list(batch.request_urls),
                "records_file": str(records_path),
                "total_unique_records": total_unique,
            },
        )
        return manifest_path

    def write_batch(self, spec: IngestionSpec, batch: FetchBatch) -> IngestionReport:
        """Persist new raw records idempotently and verify content hash on known keys."""
        source_dir = self._source_dir(spec.source_id)
        source_dir.mkdir(parents=True, exist_ok=True)
        records_path = source_dir / "records.jsonl"
        index_path = source_dir / "index.json"
        manifests_dir = source_dir / "manifests"
        lock_path = source_dir / ".ingest.lock"

        with _source_lock(lock_path):
            index = self._reconcile_index(
                records_path,
                index_path,
                self._load_index(index_path),
            )
            seen_hashes: dict[str, str] = {
                key: entry["payload_sha256"] for key, entry in index.items()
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
                lines = [
                    json.dumps(
                        {
                            "source_id": record.source_id,
                            "record_key": record.record_key,
                            "identity": dict(record.identity),
                            "source_url": record.source_url,
                            "fetched_at": record.fetched_at,
                            "ingest_date": record.fetched_at[:10],
                            "payload_sha256": record.payload_sha256,
                            "payload": record.payload,
                        },
                        ensure_ascii=False,
                    )
                    + "\n"
                    for record in to_write
                ]
                with records_path.open("a", encoding="utf-8") as handle:
                    handle.writelines(lines)
                index.update(pending_index)
                _atomic_write_json(index_path, index)

            manifest_path = self._write_manifest(
                manifests_dir=manifests_dir,
                records_path=records_path,
                spec=spec,
                batch=batch,
                written=len(to_write),
                skipped_duplicate=skipped_duplicate,
                total_unique=len(index),
            )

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
