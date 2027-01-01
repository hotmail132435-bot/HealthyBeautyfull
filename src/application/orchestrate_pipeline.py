import http.client
import json
import math
import os
import shutil
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
import uuid
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any, TextIO
from urllib.parse import urlsplit

from src.domain.ingestion import DEFAULT_SAMPLE_LIMIT, MAX_SAMPLE_LIMIT
from src.infrastructure.connectors.openfda import ALLOWED_OPENFDA_SORTS
from src.infrastructure.orchestration.lock import RunLock

PROJECT_ROOT = Path(__file__).resolve().parents[2]
ALLOWED_MODES = frozenset({"live", "fixture"})
DEFAULT_SORT = "effective_time:desc"


@dataclass(frozen=True)
class OrchestratorConfig:
    mode: str = "live"
    source_id: str = "openfda_drug_label"
    limit: int = DEFAULT_SAMPLE_LIMIT
    sort: str = DEFAULT_SORT
    max_retries: int = 2
    backoff_seconds: float = 30.0
    ingest_timeout_seconds: float = 600.0
    dbt_timeout_seconds: float = 1800.0
    evals_timeout_seconds: float = 600.0
    stale_lock_seconds: float = 3600.0
    log_retention_days: int = 90
    webhook_url: str | None = None
    webhook_timeout_seconds: float = 10.0
    project_root: Path = PROJECT_ROOT
    raw_root: Path = PROJECT_ROOT / "data" / "raw"
    db_path: Path = PROJECT_ROOT / "data" / "warehouse" / "healthbeauty.duckdb"
    dbt_project_dir: Path = PROJECT_ROOT / "dbt"
    dbt_profiles_dir: Path = PROJECT_ROOT / "dbt"
    dbt_target_dir: Path = PROJECT_ROOT / "dbt" / "target"
    ops_dir: Path = PROJECT_ROOT / "data" / "ops"
    lock_path: Path = PROJECT_ROOT / "data" / "warehouse" / ".orchestrator.lock"
    python_executable: str = sys.executable
    dbt_executable: str = "dbt"


@dataclass(frozen=True)
class CommandResult:
    returncode: int
    stdout: str
    stderr: str
    timed_out: bool = False
    launch_error: bool = False
    missing_executable: bool = False


@dataclass(frozen=True)
class PipelineRunSummary:
    run_id: str
    status: str
    exit_code: int
    started_at: str
    finished_at: str
    records_written: int | None
    failed_step: str | None
    log_path: Path | None
    alert_path: Path | None


def validate_webhook_url(raw_url: str | None) -> str | None:
    if raw_url is None:
        return None
    cleaned = raw_url.strip()
    if not cleaned:
        return None
    parsed = urlsplit(cleaned)
    is_https = parsed.scheme == "https" and bool(parsed.netloc)
    is_local_test_http = (
        parsed.scheme == "http" and parsed.hostname == "127.0.0.1" and bool(parsed.netloc)
    )
    if not (is_https or is_local_test_http):
        raise ValueError(
            "Invalid ALERT_WEBHOOK_URL: expected an HTTPS URL (or loopback HTTP for tests)"
        )
    return cleaned


def _parse_int(raw: Any, name: str, *, minimum: int, maximum: int | None = None) -> int:
    if isinstance(raw, bool):
        raise ValueError(f"{name} must be an integer")
    try:
        value = int(str(raw).strip())
    except ValueError as error:
        raise ValueError(f"{name} must be an integer") from error
    if value < minimum or (maximum is not None and value > maximum):
        upper = f"..{maximum}" if maximum is not None else "+"
        raise ValueError(f"{name} must be {minimum}{upper}, got {value}")
    return value


def _parse_float(raw: Any, name: str, *, allow_zero: bool) -> float:
    if isinstance(raw, bool):
        raise ValueError(f"{name} must be a finite number")
    try:
        value = float(str(raw).strip())
    except ValueError as error:
        raise ValueError(f"{name} must be a finite number") from error
    invalid = (not math.isfinite(value)) or (value < 0 if allow_zero else value <= 0)
    if invalid:
        bound = ">= 0" if allow_zero else "> 0"
        raise ValueError(f"{name} must be finite and {bound}, got {value}")
    return value


def _resolve_default_dbt(python_executable: str) -> str:
    candidate = Path(python_executable).with_name("dbt.exe" if os.name == "nt" else "dbt")
    if candidate.is_file():
        return str(candidate)
    return shutil.which("dbt") or "dbt"


def load_config_from_env(
    environ: Mapping[str, str] | None = None,
    **overrides: Any,
) -> OrchestratorConfig:
    env = os.environ if environ is None else environ

    def pick(key: str, env_name: str, default: Any) -> Any:
        if overrides.get(key) is not None:
            return overrides[key]
        raw = env.get(env_name)
        if raw is not None and str(raw).strip() != "":
            return raw
        return default

    mode = str(pick("mode", "ORCH_MODE", "live")).strip()
    if mode not in ALLOWED_MODES:
        raise ValueError(f"mode must be one of {sorted(ALLOWED_MODES)}, got {mode!r}")

    sort = str(pick("sort", "ORCH_SORT", DEFAULT_SORT)).strip()
    if sort not in ALLOWED_OPENFDA_SORTS:
        raise ValueError(
            f"sort must be one of {sorted(ALLOWED_OPENFDA_SORTS)}, got {sort!r}"
        )

    python_exe = str(pick("python_executable", "ORCH_PYTHON_EXECUTABLE", sys.executable)).strip()
    dbt_exe = str(
        pick("dbt_executable", "ORCH_DBT_EXECUTABLE", _resolve_default_dbt(python_exe))
    ).strip()

    project_root = Path(overrides.get("project_root") or PROJECT_ROOT)
    raw_root = Path(pick("raw_root", "ORCH_RAW_ROOT", project_root / "data" / "raw"))
    db_path = Path(
        pick(
            "db_path",
            "DBT_DUCKDB_PATH",
            project_root / "data" / "warehouse" / "healthbeauty.duckdb",
        )
    )
    ops_dir = Path(pick("ops_dir", "ORCH_OPS_DIR", project_root / "data" / "ops"))
    lock_path = Path(pick("lock_path", "ORCH_LOCK_PATH", db_path.parent / ".orchestrator.lock"))
    dbt_project_dir = Path(overrides.get("dbt_project_dir") or project_root / "dbt")
    dbt_profiles_dir = Path(overrides.get("dbt_profiles_dir") or project_root / "dbt")
    dbt_target_dir = Path(overrides.get("dbt_target_dir") or dbt_project_dir / "target")

    raw_webhook = (
        overrides["webhook_url"]
        if "webhook_url" in overrides and overrides["webhook_url"] is not None
        else env.get("ALERT_WEBHOOK_URL")
    )

    return OrchestratorConfig(
        mode=mode,
        source_id=str(pick("source_id", "ORCH_SOURCE_ID", "openfda_drug_label")).strip(),
        limit=_parse_int(
            pick("limit", "ORCH_LIMIT", DEFAULT_SAMPLE_LIMIT),
            "limit",
            minimum=1,
            maximum=MAX_SAMPLE_LIMIT,
        ),
        sort=sort,
        max_retries=_parse_int(
            pick("max_retries", "ORCH_MAX_RETRIES", 2),
            "max_retries",
            minimum=0,
        ),
        backoff_seconds=_parse_float(
            pick("backoff_seconds", "ORCH_BACKOFF_SECONDS", 30.0),
            "backoff_seconds",
            allow_zero=True,
        ),
        ingest_timeout_seconds=_parse_float(
            pick("ingest_timeout_seconds", "ORCH_INGEST_TIMEOUT_SECONDS", 600.0),
            "ORCH_INGEST_TIMEOUT_SECONDS",
            allow_zero=False,
        ),
        dbt_timeout_seconds=_parse_float(
            pick("dbt_timeout_seconds", "ORCH_DBT_TIMEOUT_SECONDS", 1800.0),
            "ORCH_DBT_TIMEOUT_SECONDS",
            allow_zero=False,
        ),
        evals_timeout_seconds=_parse_float(
            pick("evals_timeout_seconds", "ORCH_EVALS_TIMEOUT_SECONDS", 600.0),
            "ORCH_EVALS_TIMEOUT_SECONDS",
            allow_zero=False,
        ),
        stale_lock_seconds=_parse_float(
            pick("stale_lock_seconds", "ORCH_STALE_LOCK_SECONDS", 3600.0),
            "ORCH_STALE_LOCK_SECONDS",
            allow_zero=False,
        ),
        log_retention_days=_parse_int(
            pick("log_retention_days", "ORCH_LOG_RETENTION_DAYS", 90),
            "ORCH_LOG_RETENTION_DAYS",
            minimum=1,
        ),
        webhook_url=validate_webhook_url(raw_webhook),
        webhook_timeout_seconds=_parse_float(
            pick("webhook_timeout_seconds", "ALERT_WEBHOOK_TIMEOUT_SECONDS", 10.0),
            "ALERT_WEBHOOK_TIMEOUT_SECONDS",
            allow_zero=False,
        ),
        project_root=project_root,
        raw_root=raw_root,
        db_path=db_path,
        dbt_project_dir=dbt_project_dir,
        dbt_profiles_dir=dbt_profiles_dir,
        dbt_target_dir=dbt_target_dir,
        ops_dir=ops_dir,
        lock_path=lock_path,
        python_executable=python_exe,
        dbt_executable=dbt_exe,
    )


def _redact_secrets(text: str, secrets: Sequence[str]) -> str:
    redacted = text
    for secret in secrets:
        if secret:
            redacted = redacted.replace(secret, "***REDACTED***")
    return redacted


def _atomic_write_text(path: Path, content: str) -> None:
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
            handle.write(content)
        os.replace(tmp_path, path)
    except Exception:
        if tmp_path is not None:
            tmp_path.unlink(missing_ok=True)
        raise


def _atomic_write_json(path: Path, payload: Any) -> None:
    _atomic_write_text(path, json.dumps(payload, ensure_ascii=False, indent=2) + "\n")


def _preflight_required_binaries(config: OrchestratorConfig) -> list[str]:
    missing: list[str] = []
    for label, executable in (
        ("python", config.python_executable),
        ("dbt", config.dbt_executable),
    ):
        if not executable.strip() or shutil.which(executable) is None:
            missing.append(f"{label} executable not found: {executable!r}")
    return missing


def prune_old_logs(logs_dir: Path, retention_days: int, now: datetime) -> list[Path]:
    if not logs_dir.is_dir():
        return []
    cutoff_ts = (now.astimezone(UTC) - timedelta(days=retention_days)).timestamp()
    removed: list[Path] = []
    for item in logs_dir.iterdir():
        if not item.is_file():
            continue
        try:
            if item.stat().st_mtime < cutoff_ts:
                item.unlink()
                removed.append(item)
        except OSError:
            continue
    return removed


def execute_subprocess_command(
    args: Sequence[str],
    *,
    cwd: Path,
    env: Mapping[str, str],
    timeout_seconds: float,
) -> CommandResult:
    try:
        proc = subprocess.Popen(
            list(args),
            cwd=str(cwd),
            env=dict(env),
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            encoding="utf-8",
            errors="replace",
            shell=False,
        )
    except FileNotFoundError as exc:
        binary = args[0] if args else "<empty>"
        if not Path(cwd).is_dir():
            return CommandResult(
                returncode=1,
                stdout="",
                stderr=f"Working directory not found: {cwd} ({exc})",
                launch_error=True,
                missing_executable=False,
            )
        return CommandResult(
            returncode=2,
            stdout="",
            stderr=f"Executable not found: {binary} ({exc})",
            launch_error=True,
            missing_executable=True,
        )
    except OSError as exc:
        binary = args[0] if args else "<empty>"
        return CommandResult(
            returncode=1,
            stdout="",
            stderr=f"Failed to start {binary} ({type(exc).__name__}): {exc}",
            launch_error=True,
            missing_executable=False,
        )
    try:
        stdout, stderr = proc.communicate(timeout=timeout_seconds)
        return CommandResult(
            returncode=proc.returncode if proc.returncode is not None else 1,
            stdout=stdout or "",
            stderr=stderr or "",
            timed_out=False,
        )
    except subprocess.TimeoutExpired:
        proc.kill()
        stdout, stderr = proc.communicate()
        return CommandResult(
            returncode=-1,
            stdout=stdout or "",
            stderr=stderr or "",
            timed_out=True,
        )


def _send_webhook(url: str, payload: dict[str, Any], timeout_seconds: float) -> None:
    body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    request = urllib.request.Request(
        url,
        data=body,
        method="POST",
        headers={
            "Content-Type": "application/json; charset=utf-8",
            "User-Agent": "HealthBeauty-Orchestrator/1.0",
        },
    )
    try:
        with urllib.request.urlopen(request, timeout=timeout_seconds) as response:
            response.read()
    except urllib.error.HTTPError as exc:
        exc.close()
        raise


def _parse_json_dict(text: str) -> dict[str, Any] | None:
    stripped = text.strip()
    if not stripped:
        return None
    try:
        parsed = json.loads(stripped)
    except json.JSONDecodeError:
        return None
    return parsed if isinstance(parsed, dict) else None


def _run_step_with_retries(
    *,
    step_name: str,
    args: Sequence[str],
    cwd: Path,
    env: Mapping[str, str],
    timeout_seconds: float,
    max_retries: int,
    backoff_seconds: float,
    secrets: Sequence[str],
    command_runner: Callable[..., CommandResult],
    sleeper: Callable[[float], None],
    parse_failure: Callable[[CommandResult], tuple[bool, float | None, str]],
) -> tuple[bool, CommandResult, dict[str, Any]]:
    attempts: list[dict[str, Any]] = []
    last_result = CommandResult(1, "", "")
    for attempt in range(1, max_retries + 2):
        result = command_runner(args, cwd=cwd, env=env, timeout_seconds=timeout_seconds)
        last_result = result
        if not result.timed_out and result.returncode == 0:
            attempts.append(
                {
                    "attempt": attempt,
                    "returncode": 0,
                    "timed_out": False,
                }
            )
            return True, result, {"step": step_name, "attempts": attempts}

        if result.timed_out or result.launch_error:
            reason = _redact_secrets(
                (
                    f"{step_name} timed out after {timeout_seconds}s"
                    if result.timed_out
                    else (result.stderr or f"{step_name} failed to start")
                ),
                secrets,
            )
            attempts.append(
                {
                    "attempt": attempt,
                    "returncode": result.returncode,
                    "timed_out": result.timed_out,
                    "retryable": False,
                    "error": reason,
                }
            )
            return False, result, {"step": step_name, "attempts": attempts, "error": reason}

        retryable, retry_after, error_msg = parse_failure(result)
        clean_err = _redact_secrets(error_msg, secrets)
        attempts.append(
            {
                "attempt": attempt,
                "returncode": result.returncode,
                "timed_out": False,
                "retryable": retryable,
                "retry_after_seconds": retry_after,
                "error": clean_err,
            }
        )
        if not retryable or attempt > max_retries:
            return False, result, {"step": step_name, "attempts": attempts, "error": clean_err}

        delay = backoff_seconds * (2 ** (attempt - 1))
        if retry_after is not None:
            delay = max(delay, retry_after)
        sleeper(delay)

    return False, last_result, {"step": step_name, "attempts": attempts, "error": "Step failed"}


def _parse_ingest_failure(result: CommandResult) -> tuple[bool, float | None, str]:
    parsed = _parse_json_dict(result.stdout)
    if parsed is not None and parsed.get("ok") is False:
        retryable = bool(parsed.get("retryable", False))
        raw_ra = parsed.get("retry_after_seconds")
        retry_after = float(raw_ra) if isinstance(raw_ra, int | float) else None
        msg = str(parsed.get("message") or result.stderr or "ingest failed")
        return retryable, retry_after, msg
    msg = (result.stderr or result.stdout or f"ingest exited with {result.returncode}").strip()
    return False, None, msg[-500:]


def _parse_dbt_failure(result: CommandResult) -> tuple[bool, float | None, str]:
    parts = [part.strip() for part in (result.stderr, result.stdout) if part and part.strip()]
    text = "\n".join(parts) if parts else f"dbt build exited with {result.returncode}"
    return True, None, text[-500:]


def _failure_outcome(result: CommandResult) -> tuple[str, int]:
    if result.missing_executable:
        return "CONFIG_ERROR", 2
    return "FAILED", 1


def _finalize_run_output(
    *,
    run_id: str,
    config: OrchestratorConfig,
    status: str,
    exit_code: int,
    started_dt: datetime,
    finished_dt: datetime,
    records_written: int | None,
    failed_step: str | None,
    failure_message: str | None,
    stale_lock_cleaned: bool,
    steps_log: Sequence[dict[str, Any]],
    log_path: Path,
    alerts_dir: Path,
    logs_dir: Path,
    stamp: str,
    secrets: Sequence[str],
    post_webhook: Callable[[str, dict[str, Any], float], None],
    out: TextIO,
    err: TextIO,
) -> PipelineRunSummary:
    started_str = started_dt.strftime("%Y-%m-%dT%H:%M:%SZ")
    finished_str = finished_dt.strftime("%Y-%m-%dT%H:%M:%SZ")
    duration_seconds = round((finished_dt - started_dt).total_seconds(), 3)

    run_record: dict[str, Any] = {
        "run_id": run_id,
        "mode": config.mode,
        "status": status,
        "exit_code": exit_code,
        "started_at": started_str,
        "finished_at": finished_str,
        "duration_seconds": duration_seconds,
        "records_written": records_written,
        "failed_step": failed_step,
        "stale_lock_cleaned": stale_lock_cleaned,
        "steps": list(steps_log),
    }
    if failure_message:
        run_record["error"] = _redact_secrets(failure_message, secrets)
    _atomic_write_json(log_path, run_record)
    prune_old_logs(logs_dir, config.log_retention_days, finished_dt)

    out.write(
        f"run_id={run_id} mode={config.mode} status={status} "
        f"records_written={records_written} duration_s={duration_seconds} log={log_path}\n"
    )

    alert_path: Path | None = None
    if exit_code != 0:
        alert_path = alerts_dir / f"{stamp}_{run_id}_alert.json"
        alert_payload = {
            "run_id": run_id,
            "mode": config.mode,
            "status": status,
            "exit_code": exit_code,
            "failed_step": failed_step,
            "error": _redact_secrets(failure_message or "Pipeline failed", secrets),
            "timestamp": finished_str,
            "log_path": str(log_path),
            "webhook_configured": bool(config.webhook_url),
        }
        _atomic_write_json(alert_path, alert_payload)
        err.write(
            f"[{status}] run_id={run_id} failed_step={failed_step} "
            f"error={alert_payload['error']} alert={alert_path}\n"
        )
        if config.webhook_url:
            try:
                post_webhook(config.webhook_url, alert_payload, config.webhook_timeout_seconds)
            except (
                urllib.error.URLError,
                urllib.error.HTTPError,
                http.client.HTTPException,
                TimeoutError,
                OSError,
            ) as exc:
                err.write(f"alert delivery failed ({type(exc).__name__})\n")

    return PipelineRunSummary(
        run_id=run_id,
        status=status,
        exit_code=exit_code,
        started_at=started_str,
        finished_at=finished_str,
        records_written=records_written,
        failed_step=failed_step,
        log_path=log_path,
        alert_path=alert_path,
    )


def _parse_evals_failure(result: CommandResult) -> tuple[bool, float | None, str]:
    text = (result.stderr or result.stdout or f"evals exited with {result.returncode}").strip()
    return False, None, text[-500:]


def run_pipeline_once(
    config: OrchestratorConfig,
    *,
    command_runner: Callable[..., CommandResult] | None = None,
    sleeper: Callable[[float], None] | None = None,
    now_fn: Callable[[], datetime] | None = None,
    webhook_sender: Callable[[str, dict[str, Any], float], None] | None = None,
    environ: Mapping[str, str] | None = None,
    out_stream: TextIO | None = None,
    err_stream: TextIO | None = None,
) -> PipelineRunSummary:
    """Execute one locked pipeline run (ingest -> dbt build -> evals --strict)."""
    runner = command_runner or execute_subprocess_command
    sleep_fn = sleeper or time.sleep
    get_now = now_fn or (lambda: datetime.now(UTC))
    post_webhook = webhook_sender or _send_webhook
    base_env = os.environ if environ is None else environ
    out = sys.stdout if out_stream is None else out_stream
    err = sys.stderr if err_stream is None else err_stream

    started_dt = get_now().astimezone(UTC)
    run_id = uuid.uuid4().hex[:12]
    stamp = started_dt.strftime("%Y%m%dT%H%M%SZ")
    secrets = tuple(
        val
        for val in (
            base_env.get("OPENFDA_API_KEY", ""),
            base_env.get("ALERT_WEBHOOK_URL", ""),
            config.webhook_url or "",
        )
        if val
    )

    logs_dir = config.ops_dir / "logs"
    alerts_dir = config.ops_dir / "alerts"
    evals_dir = config.ops_dir / "evals"
    log_path = logs_dir / f"{stamp}_{run_id}.json"

    if command_runner is None:
        preflight_errors = _preflight_required_binaries(config)
        if preflight_errors:
            return _finalize_run_output(
                run_id=run_id,
                config=config,
                status="CONFIG_ERROR",
                exit_code=2,
                started_dt=started_dt,
                finished_dt=get_now().astimezone(UTC),
                records_written=None,
                failed_step="preflight",
                failure_message="; ".join(preflight_errors),
                stale_lock_cleaned=False,
                steps_log=[],
                log_path=log_path,
                alerts_dir=alerts_dir,
                logs_dir=logs_dir,
                stamp=stamp,
                secrets=secrets,
                post_webhook=post_webhook,
                out=out,
                err=err,
            )

    lock = RunLock(
        config.lock_path,
        run_id=run_id,
        stale_after_seconds=config.stale_lock_seconds,
        now_fn=get_now,
    )
    acquisition = lock.acquire()
    if not acquisition.acquired:
        finished_dt = get_now().astimezone(UTC)
        warning_msg = f"[WARN] SKIPPED_LOCKED run_id={run_id} lock={config.lock_path}"
        err.write(warning_msg + "\n")
        _atomic_write_json(
            log_path,
            {
                "run_id": run_id,
                "mode": config.mode,
                "status": "SKIPPED_LOCKED",
                "exit_code": 0,
                "started_at": started_dt.strftime("%Y-%m-%dT%H:%M:%SZ"),
                "finished_at": finished_dt.strftime("%Y-%m-%dT%H:%M:%SZ"),
                "records_written": None,
                "steps": [],
            },
        )
        prune_old_logs(logs_dir, config.log_retention_days, finished_dt)
        return PipelineRunSummary(
            run_id=run_id,
            status="SKIPPED_LOCKED",
            exit_code=0,
            started_at=started_dt.strftime("%Y-%m-%dT%H:%M:%SZ"),
            finished_at=finished_dt.strftime("%Y-%m-%dT%H:%M:%SZ"),
            records_written=None,
            failed_step=None,
            log_path=log_path,
            alert_path=None,
        )

    steps_log: list[dict[str, Any]] = []
    records_written: int | None = None
    failed_step: str | None = None
    failure_message: str | None = None
    final_status = "SUCCESS"
    final_exit_code = 0

    try:
        if acquisition.stale_cleaned:
            err.write(
                f"[WARN] Cleaned stale lock metadata before run_id={run_id} "
                f"lock={config.lock_path}\n"
            )

        child_env = {**base_env, "DBT_DUCKDB_PATH": str(config.db_path)}
        raw_records_path = config.raw_root / config.source_id / "records.jsonl"

        if config.mode == "live":
            ingest_args = [
                config.python_executable,
                "-m",
                "src.interfaces.orchestrator",
                "_ingest-step",
                "--source",
                config.source_id,
                "--limit",
                str(config.limit),
                "--sort",
                config.sort,
                "--http-max-attempts",
                "1",
                "--output-dir",
                str(config.raw_root),
            ]
            ok, ingest_res, step_meta = _run_step_with_retries(
                step_name="ingest",
                args=ingest_args,
                cwd=config.project_root,
                env=child_env,
                timeout_seconds=config.ingest_timeout_seconds,
                max_retries=config.max_retries,
                backoff_seconds=config.backoff_seconds,
                secrets=secrets,
                command_runner=runner,
                sleeper=sleep_fn,
                parse_failure=_parse_ingest_failure,
            )
            if ok:
                parsed_ingest = _parse_json_dict(ingest_res.stdout)
                if parsed_ingest and isinstance(parsed_ingest.get("report"), dict):
                    rep = parsed_ingest["report"]
                    records_written = int(rep.get("records_written", 0))
                    step_meta["records_fetched"] = rep.get("records_fetched")
                    step_meta["records_written"] = records_written
                    step_meta["records_skipped_duplicate"] = rep.get("records_skipped_duplicate")
                step_meta["status"] = "SUCCESS"
                steps_log.append(step_meta)
            else:
                final_status, final_exit_code = _failure_outcome(ingest_res)
                step_meta["status"] = final_status
                steps_log.append(step_meta)
                failed_step = "ingest"
                failure_message = str(step_meta.get("error", "ingest failed"))

        if failed_step is None:
            config.db_path.parent.mkdir(parents=True, exist_ok=True)
            dbt_args = [
                config.dbt_executable,
                "build",
                "--project-dir",
                str(config.dbt_project_dir),
                "--profiles-dir",
                str(config.dbt_profiles_dir),
                "--target-path",
                str(config.dbt_target_dir),
            ]
            if config.mode == "live":
                dbt_args.extend(
                    ["--vars", json.dumps({"raw_records_path": raw_records_path.as_posix()})]
                )
            ok, dbt_res, step_meta = _run_step_with_retries(
                step_name="dbt_build",
                args=dbt_args,
                cwd=config.project_root,
                env=child_env,
                timeout_seconds=config.dbt_timeout_seconds,
                max_retries=config.max_retries,
                backoff_seconds=config.backoff_seconds,
                secrets=secrets,
                command_runner=runner,
                sleeper=sleep_fn,
                parse_failure=_parse_dbt_failure,
            )
            if not ok:
                final_status, final_exit_code = _failure_outcome(dbt_res)
                step_meta["status"] = final_status
                steps_log.append(step_meta)
                failed_step = "dbt_build"
                failure_message = str(step_meta.get("error", "dbt_build failed"))
            else:
                step_meta["status"] = "SUCCESS"
                steps_log.append(step_meta)

        if failed_step is None:
            evals_dir.mkdir(parents=True, exist_ok=True)
            eval_run_path = evals_dir / f"{stamp}_{run_id}_eval.json"
            latest_eval_path = evals_dir / "latest_openfda_eval.json"
            eval_args = [
                config.python_executable,
                "-m",
                "evals.data_quality",
                "--strict",
                "--db-path",
                str(config.db_path),
                "--run-results",
                str(config.dbt_target_dir / "run_results.json"),
                "--format",
                "json",
                "--out",
                str(eval_run_path),
            ]
            if config.mode == "fixture":
                eval_args.append("--fixture")
            else:
                eval_args.extend(["--raw-path", str(raw_records_path)])

            ok, eval_res, step_meta = _run_step_with_retries(
                step_name="evals_strict",
                args=eval_args,
                cwd=config.project_root,
                env=child_env,
                timeout_seconds=config.evals_timeout_seconds,
                max_retries=0,
                backoff_seconds=0.0,
                secrets=secrets,
                command_runner=runner,
                sleeper=sleep_fn,
                parse_failure=_parse_evals_failure,
            )
            eval_doc = _parse_json_dict(eval_res.stdout)
            eval_overall = str(eval_doc.get("overall_status", "PASS")) if eval_doc else "PASS"
            if ok:
                if eval_run_path.is_file():
                    _atomic_write_text(
                        latest_eval_path,
                        eval_run_path.read_text(encoding="utf-8"),
                    )
                else:
                    _atomic_write_json(
                        latest_eval_path,
                        eval_doc if eval_doc is not None else {"overall_status": eval_overall},
                    )
                final_status = "WARN" if eval_overall == "WARN" else "SUCCESS"
                step_meta["status"] = final_status
                step_meta["eval_overall_status"] = eval_overall
                steps_log.append(step_meta)
            else:
                final_status, final_exit_code = _failure_outcome(eval_res)
                step_meta["status"] = final_status
                steps_log.append(step_meta)
                failed_step = "evals_strict"
                failure_message = str(step_meta.get("error", "evals_strict failed"))
    finally:
        lock.release()

    return _finalize_run_output(
        run_id=run_id,
        config=config,
        status=final_status,
        exit_code=final_exit_code,
        started_dt=started_dt,
        finished_dt=get_now().astimezone(UTC),
        records_written=records_written,
        failed_step=failed_step,
        failure_message=failure_message,
        stale_lock_cleaned=acquisition.stale_cleaned,
        steps_log=steps_log,
        log_path=log_path,
        alerts_dir=alerts_dir,
        logs_dir=logs_dir,
        stamp=stamp,
        secrets=secrets,
        post_webhook=post_webhook,
        out=out,
        err=err,
    )
