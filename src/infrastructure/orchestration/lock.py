import json
import math
import os
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import IO, Any


@dataclass(frozen=True)
class LockAcquisition:
    acquired: bool
    lock_path: Path
    stale_cleaned: bool = False
    existing_metadata: dict[str, Any] | None = None


def read_lock_metadata(lock_path: Path) -> dict[str, Any] | None:
    if not lock_path.is_file():
        return None
    try:
        raw = lock_path.read_text(encoding="utf-8").strip()
    except OSError:
        return None
    if not raw:
        return None
    try:
        parsed = json.loads(raw)
    except json.JSONDecodeError:
        return None
    return parsed if isinstance(parsed, dict) and parsed else None


def is_lock_expired(metadata: dict[str, Any] | None, now: datetime) -> bool:
    if not metadata:
        return False
    raw_expires = metadata.get("expires_at")
    if not isinstance(raw_expires, str) or not raw_expires.strip():
        return False
    try:
        expires_at = datetime.fromisoformat(raw_expires.replace("Z", "+00:00"))
    except ValueError:
        return False
    if expires_at.tzinfo is None:
        expires_at = expires_at.replace(tzinfo=UTC)
    return now.astimezone(UTC) >= expires_at.astimezone(UTC)


def _acquire_os_lock(handle: IO[bytes]) -> None:
    if os.name == "nt":
        import msvcrt

        handle.seek(0)
        msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
    else:
        import fcntl

        fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)


def _release_os_lock(handle: IO[bytes]) -> None:
    if os.name == "nt":
        import msvcrt

        handle.seek(0)
        msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)
    else:
        import fcntl

        fcntl.flock(handle.fileno(), fcntl.LOCK_UN)


class RunLock:
    """Non-blocking OS file lock where flock/msvcrt is the sole authority."""

    def __init__(
        self,
        lock_path: Path,
        *,
        run_id: str,
        stale_after_seconds: float = 3600.0,
        now_fn: Callable[[], datetime] | None = None,
    ) -> None:
        if not math.isfinite(stale_after_seconds) or stale_after_seconds <= 0:
            raise ValueError("stale_after_seconds must be positive and finite")
        self.lock_path = Path(lock_path)
        self.run_id = run_id
        self.stale_after_seconds = float(stale_after_seconds)
        self.now_fn = now_fn or (lambda: datetime.now(UTC))
        self._handle: IO[bytes] | None = None

    def acquire(self) -> LockAcquisition:
        self.lock_path.parent.mkdir(parents=True, exist_ok=True)
        handle = self.lock_path.open("a+b")
        try:
            if os.name == "nt" and handle.tell() == 0:
                handle.seek(0, os.SEEK_END)
                if handle.tell() == 0:
                    handle.write(b"{}\n")
                    handle.flush()
            try:
                _acquire_os_lock(handle)
            except OSError:
                handle.close()
                return LockAcquisition(
                    acquired=False,
                    lock_path=self.lock_path,
                    stale_cleaned=False,
                    existing_metadata=read_lock_metadata(self.lock_path),
                )

            now = self.now_fn().astimezone(UTC)
            handle.seek(0)
            raw = handle.read().decode("utf-8", errors="replace").strip()
            existing_metadata: dict[str, Any] | None = None
            if raw:
                try:
                    parsed = json.loads(raw)
                    if isinstance(parsed, dict) and parsed:
                        existing_metadata = parsed
                except json.JSONDecodeError:
                    existing_metadata = {"raw": raw[:200]}

            stale_cleaned = existing_metadata is not None and (
                is_lock_expired(existing_metadata, now)
                or "run_id" in existing_metadata
            )

            expires_at = now + timedelta(seconds=self.stale_after_seconds)
            metadata = {
                "run_id": self.run_id,
                "pid": os.getpid(),
                "acquired_at": now.strftime("%Y-%m-%dT%H:%M:%SZ"),
                "expires_at": expires_at.strftime("%Y-%m-%dT%H:%M:%SZ"),
            }
            handle.seek(0)
            handle.truncate(0)
            handle.write((json.dumps(metadata, ensure_ascii=False) + "\n").encode("utf-8"))
            handle.flush()
            self._handle = handle
            return LockAcquisition(
                acquired=True,
                lock_path=self.lock_path,
                stale_cleaned=stale_cleaned,
                existing_metadata=existing_metadata,
            )
        except Exception:
            handle.close()
            raise

    def release(self) -> None:
        if self._handle is None:
            return
        handle = self._handle
        self._handle = None
        try:
            handle.seek(0)
            handle.truncate(0)
            handle.write(b"{}\n")
            handle.flush()
            _release_os_lock(handle)
        finally:
            handle.close()

    def __enter__(self) -> LockAcquisition:
        return self.acquire()

    def __exit__(self, exc_type: Any, exc: Any, tb: Any) -> None:
        self.release()
