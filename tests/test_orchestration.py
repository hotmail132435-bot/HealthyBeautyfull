import importlib.util
import io
import json
import os
import subprocess
import sys
import tempfile
import threading
import unittest
from datetime import UTC, datetime, timedelta
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from typing import Any
from unittest import mock

from src.application.orchestrate_pipeline import (
    CommandResult,
    OrchestratorConfig,
    execute_subprocess_command,
    load_config_from_env,
    prune_old_logs,
    run_pipeline_once,
)
from src.infrastructure.orchestration.lock import RunLock
from src.interfaces.orchestrator import main

HAS_DUCKDB = importlib.util.find_spec("duckdb") is not None
REPO_ROOT = Path(__file__).resolve().parents[1]


def _make_config(tmp: Path, **overrides: Any) -> OrchestratorConfig:
    defaults = {
        "project_root": REPO_ROOT,
        "raw_root": tmp / "data" / "raw",
        "db_path": tmp / "data" / "warehouse" / "healthbeauty.duckdb",
        "dbt_project_dir": REPO_ROOT / "dbt",
        "dbt_profiles_dir": REPO_ROOT / "dbt",
        "dbt_target_dir": tmp / "dbt_target",
        "ops_dir": tmp / "data" / "ops",
        "lock_path": tmp / "data" / "warehouse" / ".orchestrator.lock",
        "python_executable": sys.executable,
        "dbt_executable": "dbt",
        "backoff_seconds": 30.0,
    }
    defaults.update(overrides)
    return OrchestratorConfig(**defaults)


def _ingest_ok_stdout(written: int = 3, fetched: int = 5, skipped: int = 2) -> str:
    return json.dumps(
        {
            "ok": True,
            "report": {
                "source_id": "openfda_drug_label",
                "fetched_at": "2026-12-31T02:00:00Z",
                "records_fetched": fetched,
                "records_written": written,
                "records_skipped_duplicate": skipped,
                "pages_fetched": 1,
                "request_urls": ["https://api.fda.gov/drug/label.json?limit=100"],
                "output_dir": "/app/data/raw/openfda_drug_label",
                "manifest_path": "/app/data/raw/openfda_drug_label/manifests/m1.json",
            },
        }
    )


def _ingest_err_stdout(
    *,
    error_type: str = "HttpClientError",
    status_code: int | None = 429,
    retry_after_seconds: float | None = None,
    retryable: bool = True,
    message: str = "HTTP 429",
) -> str:
    return json.dumps(
        {
            "ok": False,
            "error_type": error_type,
            "status_code": status_code,
            "retry_after_seconds": retry_after_seconds,
            "retryable": retryable,
            "message": message,
        }
    )


def _evals_ok_stdout(status: str = "WARN") -> str:
    return json.dumps(
        {
            "dataset_label": "data/raw/openfda_drug_label/records.jsonl",
            "overall_status": status,
            "exit_code": 0,
            "checks": [],
        }
    )


class OrchestrationTests(unittest.TestCase):
    def test_live_sequence_passes_sort_http_attempts_1_and_logs_records_written(self):
        with tempfile.TemporaryDirectory() as tmp_dir:
            tmp = Path(tmp_dir)
            calls: list[list[str]] = []
            envs: list[dict[str, str]] = []
            secret_api_key = "test-dummy-openfda-secret-xyz"

            def fake_runner(args, *, cwd, env, timeout_seconds):
                calls.append(list(args))
                envs.append(dict(env))
                if "_ingest-step" in args:
                    return CommandResult(0, _ingest_ok_stdout(written=7, fetched=10, skipped=3), "")
                if "build" in args:
                    return CommandResult(0, "Done. PASS=45 WARN=0 ERROR=0", "")
                if "evals.data_quality" in args:
                    out_idx = args.index("--out") + 1
                    out_file = Path(args[out_idx])
                    out_file.parent.mkdir(parents=True, exist_ok=True)
                    out_file.write_text(_evals_ok_stdout("WARN"), encoding="utf-8")
                    return CommandResult(0, _evals_ok_stdout("WARN"), "")
                raise AssertionError(f"Unexpected command: {args}")

            out = io.StringIO()
            err = io.StringIO()
            summary = run_pipeline_once(
                _make_config(tmp),
                command_runner=fake_runner,
                sleeper=lambda _: None,
                now_fn=lambda: datetime(2026, 12, 31, 2, 0, 0, tzinfo=UTC),
                environ={"OPENFDA_API_KEY": secret_api_key},
                out_stream=out,
                err_stream=err,
            )

            self.assertEqual(summary.status, "WARN")
            self.assertEqual(summary.exit_code, 0)
            self.assertEqual(summary.records_written, 7)
            self.assertIsNone(summary.alert_path)
            self.assertEqual(len(calls), 3)

            ingest_args, dbt_args, evals_args = calls
            self.assertIn("_ingest-step", ingest_args)
            self.assertIn("effective_time:desc", ingest_args)
            self.assertIn("--http-max-attempts", ingest_args)
            self.assertEqual(ingest_args[ingest_args.index("--http-max-attempts") + 1], "1")
            self.assertNotIn(secret_api_key, " ".join(ingest_args))
            self.assertEqual(envs[0].get("OPENFDA_API_KEY"), secret_api_key)

            self.assertEqual(dbt_args[1], "build")
            vars_payload = json.loads(dbt_args[dbt_args.index("--vars") + 1])
            expected_raw = (
                tmp / "data" / "raw" / "openfda_drug_label" / "records.jsonl"
            ).as_posix()
            self.assertEqual(vars_payload["raw_records_path"], expected_raw)

            self.assertIn("evals.data_quality", evals_args)
            self.assertIn("--strict", evals_args)
            self.assertTrue((tmp / "data" / "ops" / "evals" / "latest_openfda_eval.json").is_file())

            log_text = summary.log_path.read_text(encoding="utf-8")
            log_doc = json.loads(log_text)
            self.assertEqual(log_doc["records_written"], 7)
            self.assertEqual(log_doc["steps"][0]["records_written"], 7)
            self.assertNotIn(secret_api_key, log_text)
            self.assertNotIn(secret_api_key, out.getvalue())
            self.assertNotIn(secret_api_key, err.getvalue())
            self.assertIn("records_written=7", out.getvalue())

    def test_non_overlapping_retry_on_ingest_and_dbt_respects_retry_after_and_stops_on_fail(self):
        with tempfile.TemporaryDirectory() as tmp_dir:
            tmp = Path(tmp_dir)
            sleeps: list[float] = []
            ingest_calls = 0
            dbt_calls = 0

            def retry_then_pass_runner(args, *, cwd, env, timeout_seconds):
                nonlocal ingest_calls, dbt_calls
                if "_ingest-step" in args:
                    ingest_calls += 1
                    if ingest_calls == 1:
                        return CommandResult(
                            1,
                            _ingest_err_stdout(
                                status_code=429,
                                retry_after_seconds=45.0,
                                retryable=True,
                                message="HTTP 429",
                            ),
                            "HTTP 429",
                        )
                    if ingest_calls == 2:
                        return CommandResult(
                            1,
                            _ingest_err_stdout(
                                status_code=503,
                                retry_after_seconds=None,
                                retryable=True,
                                message="HTTP 503",
                            ),
                            "HTTP 503",
                        )
                    return CommandResult(
                        0,
                        _ingest_ok_stdout(written=12, fetched=12, skipped=0),
                        "",
                    )
                if "build" in args:
                    dbt_calls += 1
                    if dbt_calls == 1:
                        return CommandResult(1, "", "transient dbt error")
                    return CommandResult(0, "Done. PASS=45 WARN=0 ERROR=0", "")
                if "evals.data_quality" in args:
                    return CommandResult(0, _evals_ok_stdout("PASS"), "")
                raise AssertionError(f"Unexpected args: {args}")

            summary = run_pipeline_once(
                _make_config(tmp, max_retries=2, backoff_seconds=30.0),
                command_runner=retry_then_pass_runner,
                sleeper=sleeps.append,
                now_fn=lambda: datetime(2026, 12, 31, 2, 0, 0, tzinfo=UTC),
                out_stream=io.StringIO(),
                err_stream=io.StringIO(),
            )
            self.assertEqual(summary.status, "SUCCESS")
            self.assertEqual(summary.exit_code, 0)
            self.assertEqual(ingest_calls, 3)
            self.assertEqual(dbt_calls, 2)
            self.assertEqual(sleeps, [45.0, 60.0, 30.0])

            # Exhausted ingest retries stop before dbt build and emit alert + exit 1
            exhausted_calls: list[str] = []

            def always_fail_ingest(args, *, cwd, env, timeout_seconds):
                if "_ingest-step" in args:
                    exhausted_calls.append("ingest")
                    return CommandResult(
                        1,
                        _ingest_err_stdout(status_code=503, retryable=True, message="HTTP 503"),
                        "HTTP 503",
                    )
                exhausted_calls.append("other")
                return CommandResult(0, "", "")

            err_fail = io.StringIO()
            failed_summary = run_pipeline_once(
                _make_config(tmp / "exhausted", max_retries=2, backoff_seconds=30.0),
                command_runner=always_fail_ingest,
                sleeper=lambda _: None,
                now_fn=lambda: datetime(2026, 12, 31, 2, 5, 0, tzinfo=UTC),
                out_stream=io.StringIO(),
                err_stream=err_fail,
            )
            self.assertEqual(failed_summary.status, "FAILED")
            self.assertEqual(failed_summary.exit_code, 1)
            self.assertEqual(failed_summary.failed_step, "ingest")
            self.assertEqual(exhausted_calls, ["ingest", "ingest", "ingest"])
            self.assertIsNotNone(failed_summary.alert_path)
            self.assertTrue(failed_summary.alert_path.is_file())
            self.assertIn("FAILED", err_fail.getvalue())

    def test_no_retry_on_evals_fail_or_non_retryable_ingest_errors(self):
        with tempfile.TemporaryDirectory() as tmp_dir:
            tmp = Path(tmp_dir)
            for error_type, status_code, msg in (
                ("HttpClientError", 400, "HTTP 400"),
                ("SourceNotApprovedError", None, "Source is pending"),
                ("ContentConflictError", None, "Content hash mismatch"),
            ):
                with self.subTest(error_type=error_type):
                    calls: list[str] = []

                    def fail_non_retryable(
                        args,
                        *,
                        cwd,
                        env,
                        timeout_seconds,
                        captured_calls=calls,
                        err_kind=error_type,
                        err_status=status_code,
                        err_msg=msg,
                    ):
                        captured_calls.append(args[1] if len(args) > 1 else "cmd")
                        return CommandResult(
                            1,
                            _ingest_err_stdout(
                                error_type=err_kind,
                                status_code=err_status,
                                retryable=False,
                                message=err_msg,
                            ),
                            err_msg,
                        )

                    summary = run_pipeline_once(
                        _make_config(tmp / error_type, max_retries=2),
                        command_runner=fail_non_retryable,
                        sleeper=lambda _: self.fail("must not sleep on non-retryable error"),
                        out_stream=io.StringIO(),
                        err_stream=io.StringIO(),
                    )
                    self.assertEqual(summary.status, "FAILED")
                    self.assertEqual(summary.exit_code, 1)
                    self.assertEqual(len(calls), 1)

            eval_calls = 0

            def eval_fail_runner(args, *, cwd, env, timeout_seconds):
                nonlocal eval_calls
                if "_ingest-step" in args:
                    return CommandResult(0, _ingest_ok_stdout(), "")
                if "build" in args:
                    return CommandResult(0, "Done. PASS=45 WARN=0 ERROR=0", "")
                if "evals.data_quality" in args:
                    eval_calls += 1
                    return CommandResult(
                        1,
                        json.dumps({"overall_status": "FAIL", "exit_code": 1}),
                        "evals failed",
                    )
                raise AssertionError(f"Unexpected args: {args}")

            eval_summary = run_pipeline_once(
                _make_config(tmp / "eval_fail", max_retries=2),
                command_runner=eval_fail_runner,
                sleeper=lambda _: self.fail("must not sleep when evals fails"),
                out_stream=io.StringIO(),
                err_stream=io.StringIO(),
            )
            self.assertEqual(eval_summary.status, "FAILED")
            self.assertEqual(eval_summary.exit_code, 1)
            self.assertEqual(eval_summary.failed_step, "evals_strict")
            self.assertEqual(eval_calls, 1)

    def test_step_timeout_kills_hung_subprocess_marks_failed_alerts_and_releases_lock(self):
        with tempfile.TemporaryDirectory() as tmp_dir:
            tmp = Path(tmp_dir)
            sleeps: list[float] = []

            def hung_ingest_runner(args, *, cwd, env, timeout_seconds):
                if "_ingest-step" in args:
                    return execute_subprocess_command(
                        [sys.executable, "-c", "import time; time.sleep(30)"],
                        cwd=REPO_ROOT,
                        env=env,
                        timeout_seconds=timeout_seconds,
                    )
                raise AssertionError("Subsequent steps must not run after timeout")

            err = io.StringIO()
            cfg = _make_config(tmp, ingest_timeout_seconds=0.25, max_retries=2)
            with mock.patch("subprocess.Popen", wraps=subprocess.Popen) as popen_spy:
                summary = run_pipeline_once(
                    cfg,
                    command_runner=hung_ingest_runner,
                    sleeper=sleeps.append,
                    now_fn=lambda: datetime(2026, 12, 31, 2, 10, 0, tzinfo=UTC),
                    out_stream=io.StringIO(),
                    err_stream=err,
                )

            self.assertTrue(popen_spy.called)
            for _, kwargs in popen_spy.call_args_list:
                self.assertFalse(kwargs.get("shell", False))

            self.assertEqual(summary.status, "FAILED")
            self.assertEqual(summary.exit_code, 1)
            self.assertEqual(summary.failed_step, "ingest")
            self.assertEqual(sleeps, [])
            self.assertIsNotNone(summary.alert_path)
            self.assertTrue(summary.alert_path.is_file())
            self.assertIn("timed out", summary.alert_path.read_text(encoding="utf-8").lower())

            # Lock must be released after timeout so a subsequent run acquires it
            probe_lock = RunLock(cfg.lock_path, run_id="after-timeout")
            acq = probe_lock.acquire()
            try:
                self.assertTrue(acq.acquired)
            finally:
                probe_lock.release()

    def test_flock_sole_authority_blocks_expired_active_run_and_recovers_after_crash(self):
        with tempfile.TemporaryDirectory() as tmp_dir:
            tmp = Path(tmp_dir)
            cfg = _make_config(tmp, mode="fixture", stale_lock_seconds=3600.0)
            ready_file = tmp / "lock_ready.txt"

            # Subprocess holds OS lock and writes expired expires_at (> 3600s old)
            holder_code = (
                "import sys, time\n"
                "from datetime import UTC, datetime, timedelta\n"
                "from pathlib import Path\n"
                "from src.infrastructure.orchestration.lock import RunLock\n"
                "lock_path = Path(sys.argv[1])\n"
                "ready_path = Path(sys.argv[2])\n"
                "old_now = datetime.now(UTC) - timedelta(seconds=7200)\n"
                "lock = RunLock(lock_path, run_id='long-running', stale_after_seconds=3600.0, "
                "now_fn=lambda: old_now)\n"
                "acq = lock.acquire()\n"
                "assert acq.acquired\n"
                "ready_path.write_text('held', encoding='utf-8')\n"
                "time.sleep(30)\n"
            )
            proc = subprocess.Popen(
                [sys.executable, "-c", holder_code, str(cfg.lock_path), str(ready_file)],
                cwd=str(REPO_ROOT),
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
            )
            try:
                deadline = datetime.now(UTC) + timedelta(seconds=10)
                while not ready_file.exists():
                    if proc.poll() is not None:
                        _, p_err = proc.communicate(timeout=2)
                        self.fail(f"Lock holder exited early: {p_err}")
                    if datetime.now(UTC) > deadline:
                        self.fail("Timed out waiting for subprocess lock holder")

                ran_steps: list[list[str]] = []
                err = io.StringIO()
                skipped = run_pipeline_once(
                    cfg,
                    command_runner=lambda args, **kw: (
                        ran_steps.append(list(args)) or CommandResult(0, "", "")
                    ),
                    out_stream=io.StringIO(),
                    err_stream=err,
                )
                self.assertEqual(skipped.status, "SKIPPED_LOCKED")
                self.assertEqual(skipped.exit_code, 0)
                self.assertEqual(ran_steps, [])
                self.assertIn("SKIPPED_LOCKED", err.getvalue())
            finally:
                proc.kill()
                proc.communicate(timeout=5)

            # After process kill, OS lock clears and stale metadata (>3600s) is cleaned
            err_after = io.StringIO()
            after_crash = run_pipeline_once(
                cfg,
                command_runner=lambda args, **kw: CommandResult(
                    0,
                    _evals_ok_stdout("WARN") if "evals.data_quality" in args else "OK",
                    "",
                ),
                out_stream=io.StringIO(),
                err_stream=err_after,
            )
            self.assertEqual(after_crash.status, "WARN")
            self.assertEqual(after_crash.exit_code, 0)
            self.assertIn("stale", err_after.getvalue().lower())

    def test_config_validation_and_exit_code_2_for_invalid_env_or_cli(self):
        defaults = load_config_from_env({})
        self.assertEqual(defaults.ingest_timeout_seconds, 600.0)
        self.assertEqual(defaults.dbt_timeout_seconds, 1800.0)
        self.assertEqual(defaults.evals_timeout_seconds, 600.0)
        self.assertEqual(defaults.max_retries, 2)
        self.assertEqual(defaults.backoff_seconds, 30.0)
        self.assertEqual(defaults.stale_lock_seconds, 3600.0)
        self.assertEqual(defaults.log_retention_days, 90)
        self.assertIsNone(defaults.webhook_url)

        bad_envs = [
            {"ORCH_INGEST_TIMEOUT_SECONDS": "0"},
            {"ORCH_DBT_TIMEOUT_SECONDS": "-5"},
            {"ORCH_EVALS_TIMEOUT_SECONDS": "nan"},
            {"ORCH_MAX_RETRIES": "-1"},
            {"ORCH_BACKOFF_SECONDS": "inf"},
            {"ORCH_STALE_LOCK_SECONDS": "0"},
            {"ORCH_LOG_RETENTION_DAYS": "0"},
            {"ALERT_WEBHOOK_URL": "http://example.com/hook"},
            {"ALERT_WEBHOOK_URL": "http://169.254.169.254/latest"},
            {"ALERT_WEBHOOK_URL": "https://"},
            {"ALERT_WEBHOOK_URL": "https:///missing-host?token=secret-1"},
        ]
        for env in bad_envs:
            with self.subTest(env=env):
                with self.assertRaises(ValueError):
                    load_config_from_env(env)
                err = io.StringIO()
                with mock.patch.dict(os.environ, env, clear=True):
                    code = main(["run-once", "--fixture"], stdout=io.StringIO(), stderr=err)
                self.assertEqual(code, 2)
                for val in env.values():
                    if val.startswith("http"):
                        self.assertNotIn(val, err.getvalue())

        for bad_cli in (
            ["run-once", "--limit", "0"],
            ["run-once", "--max-retries", "-1"],
            ["run-once", "--backoff-seconds", "-1"],
            ["run-once", "--sort", "bad_field:desc"],
        ):
            with self.subTest(cli=bad_cli):
                err = io.StringIO()
                self.assertEqual(main(bad_cli, stdout=io.StringIO(), stderr=err), 2)
                self.assertIn("Configuration error", err.getvalue())

        self.assertEqual(
            load_config_from_env({"ALERT_WEBHOOK_URL": "https://hooks.example.org/abc"}).webhook_url,
            "https://hooks.example.org/abc",
        )
        self.assertEqual(
            load_config_from_env({"ALERT_WEBHOOK_URL": "http://127.0.0.1:9000/hook"}).webhook_url,
            "http://127.0.0.1:9000/hook",
        )

    def test_webhook_off_by_default_delivers_to_loopback_and_handles_failure_without_url_leak(self):
        received: list[tuple[str, dict[str, Any]]] = []
        status_to_return = 200

        class Handler(BaseHTTPRequestHandler):
            def do_POST(self):
                length = int(self.headers.get("Content-Length", "0"))
                body = json.loads(self.rfile.read(length).decode("utf-8"))
                received.append((self.path, body))
                self.send_response(status_to_return)
                self.end_headers()

            def log_message(self, format, *args):
                return

        server = HTTPServer(("127.0.0.1", 0), Handler)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            port = server.server_port
            secret_hook = f"http://127.0.0.1:{port}/hook?token=secret-hook-token-999"

            with tempfile.TemporaryDirectory() as tmp_dir:
                tmp = Path(tmp_dir)

                def fail_dbt(args, *, cwd, env, timeout_seconds):
                    if "_ingest-step" in args:
                        return CommandResult(0, _ingest_ok_stdout(), "")
                    return CommandResult(1, "", "dbt model error")

                # 1. Webhook disabled by default -> 0 requests
                summary_off = run_pipeline_once(
                    _make_config(tmp / "off", max_retries=0, webhook_url=None),
                    command_runner=fail_dbt,
                    out_stream=io.StringIO(),
                    err_stream=io.StringIO(),
                )
                self.assertEqual(summary_off.exit_code, 1)
                self.assertEqual(received, [])

                # 2. Webhook enabled -> delivers POST without leaking webhook URL into logs/alerts
                out_ok = io.StringIO()
                err_ok = io.StringIO()
                summary_on = run_pipeline_once(
                    _make_config(tmp / "on", max_retries=0, webhook_url=secret_hook),
                    command_runner=fail_dbt,
                    out_stream=out_ok,
                    err_stream=err_ok,
                )
                self.assertEqual(summary_on.exit_code, 1)
                self.assertEqual(len(received), 1)
                self.assertEqual(received[0][0], "/hook?token=secret-hook-token-999")
                self.assertEqual(received[0][1]["failed_step"], "dbt_build")

                for text in (
                    out_ok.getvalue(),
                    err_ok.getvalue(),
                    summary_on.log_path.read_text(encoding="utf-8"),
                    summary_on.alert_path.read_text(encoding="utf-8"),
                ):
                    self.assertNotIn("secret-hook-token-999", text)
                    self.assertNotIn(secret_hook, text)

                # 3. Webhook returns 500 -> logs "alert delivery failed" without URL, keeps exit 1
                status_to_return = 500
                out_fail_hook = io.StringIO()
                err_fail_hook = io.StringIO()
                summary_hook_err = run_pipeline_once(
                    _make_config(tmp / "hook_500", max_retries=0, webhook_url=secret_hook),
                    command_runner=fail_dbt,
                    out_stream=out_fail_hook,
                    err_stream=err_fail_hook,
                )
                self.assertEqual(summary_hook_err.exit_code, 1)
                self.assertEqual(summary_hook_err.failed_step, "dbt_build")
                self.assertIn("alert delivery failed", err_fail_hook.getvalue())
                self.assertNotIn("secret-hook-token-999", err_fail_hook.getvalue())
                self.assertNotIn(secret_hook, err_fail_hook.getvalue())
        finally:
            server.shutdown()
            server.server_close()
            thread.join(timeout=2)

    def test_prune_old_logs_deletes_only_files_older_than_90_days(self):
        with tempfile.TemporaryDirectory() as tmp_dir:
            logs_dir = Path(tmp_dir) / "logs"
            logs_dir.mkdir()
            now = datetime(2026, 12, 31, 2, 0, 0, tzinfo=UTC)
            old_file = logs_dir / "old_run.json"
            recent_file = logs_dir / "recent_run.json"
            old_file.write_text("{}", encoding="utf-8")
            recent_file.write_text("{}", encoding="utf-8")

            old_ts = (now - timedelta(days=91)).timestamp()
            recent_ts = (now - timedelta(days=89)).timestamp()
            os.utime(old_file, (old_ts, old_ts))
            os.utime(recent_file, (recent_ts, recent_ts))

            removed = prune_old_logs(logs_dir, retention_days=90, now=now)
            self.assertEqual(removed, [old_file])
            self.assertFalse(old_file.exists())
            self.assertTrue(recent_file.exists())

    def test_preflight_checks_required_binaries_before_lock_and_ingest(self):
        with tempfile.TemporaryDirectory() as tmp_dir:
            tmp = Path(tmp_dir)
            secret_hook = "https://hooks.example.com/services/secret-preflight-hook"

            # 1. Missing dbt executable fails with exit 2 + log + alert BEFORE acquiring lock
            cfg_locked = _make_config(
                tmp / "locked",
                mode="live",
                dbt_executable="nonexistent_dbt_binary_xyz",
                max_retries=2,
                webhook_url=secret_hook,
            )
            holder = RunLock(cfg_locked.lock_path, run_id="active-holder")
            self.assertTrue(holder.acquire().acquired)
            sent_hooks: list[tuple[str, dict[str, Any], float]] = []
            try:
                out_locked = io.StringIO()
                err_locked = io.StringIO()
                with mock.patch(
                    "src.application.orchestrate_pipeline.execute_subprocess_command",
                    side_effect=AssertionError("must not invoke subprocesses on preflight failure"),
                ):
                    summary = run_pipeline_once(
                        cfg_locked,
                        sleeper=lambda _: self.fail("must not sleep on preflight failure"),
                        webhook_sender=lambda u, p, t: sent_hooks.append((u, p, t)),
                        out_stream=out_locked,
                        err_stream=err_locked,
                    )
            finally:
                holder.release()

            self.assertEqual(summary.exit_code, 2)
            self.assertEqual(summary.status, "CONFIG_ERROR")
            self.assertEqual(summary.failed_step, "preflight")
            self.assertIsNotNone(summary.log_path)
            self.assertTrue(summary.log_path.is_file())
            self.assertIsNotNone(summary.alert_path)
            self.assertTrue(summary.alert_path.is_file())
            self.assertEqual(len(sent_hooks), 1)
            self.assertEqual(sent_hooks[0][1]["failed_step"], "preflight")
            for text in (
                out_locked.getvalue(),
                err_locked.getvalue(),
                summary.log_path.read_text(encoding="utf-8"),
                summary.alert_path.read_text(encoding="utf-8"),
            ):
                self.assertNotIn(secret_hook, text)

            # 2. Missing python executable in live mode fails preflight without lock or ingest
            cfg_no_py = _make_config(
                tmp / "no_python",
                mode="live",
                python_executable="nonexistent_python_binary_xyz",
                dbt_executable=sys.executable,
            )
            with mock.patch(
                "src.application.orchestrate_pipeline.execute_subprocess_command",
                side_effect=AssertionError("ingest must not run when preflight fails"),
            ):
                summary_py = run_pipeline_once(
                    cfg_no_py,
                    sleeper=lambda _: self.fail("must not sleep on preflight failure"),
                    out_stream=io.StringIO(),
                    err_stream=io.StringIO(),
                )
            self.assertEqual(summary_py.exit_code, 2)
            self.assertEqual(summary_py.status, "CONFIG_ERROR")
            self.assertEqual(summary_py.failed_step, "preflight")
            self.assertFalse(cfg_no_py.lock_path.exists())
            self.assertTrue(summary_py.alert_path.is_file())

            # 3. CLI main() returns exit 2 and creates alert when ORCH_DBT_EXECUTABLE is missing
            cli_dir = tmp / "cli_preflight"
            err_cli = io.StringIO()
            with (
                mock.patch.dict(
                    os.environ,
                    {"ORCH_DBT_EXECUTABLE": "nonexistent_dbt_binary_xyz"},
                    clear=False,
                ),
                mock.patch(
                    "src.application.orchestrate_pipeline.execute_subprocess_command",
                    side_effect=AssertionError("must not run ingest when dbt is missing"),
                ),
            ):
                cli_code = main(
                    [
                        "run-once",
                        "--raw-root",
                        str(cli_dir / "raw"),
                        "--db-path",
                        str(cli_dir / "warehouse" / "healthbeauty.duckdb"),
                        "--ops-dir",
                        str(cli_dir / "ops"),
                        "--lock-path",
                        str(cli_dir / "warehouse" / ".orchestrator.lock"),
                    ],
                    stdout=io.StringIO(),
                    stderr=err_cli,
                )
            self.assertEqual(cli_code, 2)
            self.assertFalse((cli_dir / "warehouse" / ".orchestrator.lock").exists())
            self.assertTrue(any((cli_dir / "ops" / "alerts").glob("*_alert.json")))
            self.assertIn("CONFIG_ERROR", err_cli.getvalue())

    def test_step_launch_file_not_found_exits_2_and_other_oserror_exits_1_without_retry(self):
        res_missing = execute_subprocess_command(
            ["nonexistent_dbt_binary_xyz", "build"],
            cwd=REPO_ROOT,
            env=os.environ,
            timeout_seconds=5.0,
        )
        self.assertEqual(res_missing.returncode, 2)

        with mock.patch("subprocess.Popen", side_effect=PermissionError("access denied")):
            res_perm = execute_subprocess_command(
                [sys.executable, "--version"],
                cwd=REPO_ROOT,
                env=os.environ,
                timeout_seconds=5.0,
            )
        self.assertEqual(res_perm.returncode, 1)

        with tempfile.TemporaryDirectory() as tmp_dir:
            tmp = Path(tmp_dir)
            cases = (
                ("file_not_found", FileNotFoundError("No such file"), 2, "CONFIG_ERROR"),
                ("permission_error", PermissionError("access denied"), 1, "FAILED"),
            )
            for name, exc, expected_code, expected_status in cases:
                with self.subTest(case=name):
                    cfg = _make_config(
                        tmp / name,
                        mode="fixture",
                        dbt_executable=sys.executable,
                        max_retries=2,
                    )
                    sleeps: list[float] = []
                    with mock.patch("subprocess.Popen", side_effect=exc) as popen_mock:
                        summary = run_pipeline_once(
                            cfg,
                            sleeper=sleeps.append,
                            out_stream=io.StringIO(),
                            err_stream=io.StringIO(),
                        )
                    self.assertEqual(popen_mock.call_count, 1)
                    self.assertEqual(sleeps, [])
                    self.assertEqual(summary.exit_code, expected_code)
                    self.assertEqual(summary.status, expected_status)
                    self.assertEqual(summary.failed_step, "dbt_build")
                    self.assertTrue(summary.log_path.is_file())
                    self.assertTrue(summary.alert_path.is_file())

                    probe = RunLock(cfg.lock_path, run_id=f"after-{name}")
                    acq = probe.acquire()
                    try:
                        self.assertTrue(acq.acquired)
                    finally:
                        probe.release()

    def test_dbt_failure_combines_stderr_and_stdout_and_latest_eval_writes_atomically(self):
        with tempfile.TemporaryDirectory() as tmp_dir:
            tmp = Path(tmp_dir)

            def dbt_warn_and_fail_runner(args, *, cwd, env, timeout_seconds):
                return CommandResult(
                    1,
                    "Completed with 1 error:\nFailure in test unique_mart_drug_labels_set_id",
                    "UserWarning: deprecation notice",
                )

            summary_fail = run_pipeline_once(
                _make_config(tmp / "dbt_err", mode="fixture", max_retries=0),
                command_runner=dbt_warn_and_fail_runner,
                out_stream=io.StringIO(),
                err_stream=io.StringIO(),
            )
            self.assertEqual(summary_fail.exit_code, 1)
            alert_text = summary_fail.alert_path.read_text(encoding="utf-8")
            self.assertIn("UserWarning: deprecation notice", alert_text)
            self.assertIn("unique_mart_drug_labels_set_id", alert_text)

            def ok_eval_runner(args, *, cwd, env, timeout_seconds):
                if "build" in args:
                    return CommandResult(0, "Done. PASS=43 WARN=2 ERROR=0", "")
                if "evals.data_quality" in args:
                    out_file = Path(args[args.index("--out") + 1])
                    out_file.parent.mkdir(parents=True, exist_ok=True)
                    out_file.write_text(_evals_ok_stdout("WARN"), encoding="utf-8")
                    return CommandResult(0, _evals_ok_stdout("WARN"), "")
                raise AssertionError(f"Unexpected args: {args}")

            cfg_ok = _make_config(tmp / "atomic_eval", mode="fixture", max_retries=0)
            latest_path = cfg_ok.ops_dir / "evals" / "latest_openfda_eval.json"
            with mock.patch("os.replace", wraps=os.replace) as replace_spy:
                summary_ok = run_pipeline_once(
                    cfg_ok,
                    command_runner=ok_eval_runner,
                    out_stream=io.StringIO(),
                    err_stream=io.StringIO(),
                )
            self.assertEqual(summary_ok.exit_code, 0)
            self.assertTrue(latest_path.is_file())
            replaced_targets = [Path(call.args[1]) for call in replace_spy.call_args_list]
            self.assertIn(latest_path, replaced_targets)

    @unittest.skipUnless(
        HAS_DUCKDB,
        "duckdb is installed in .venv-dbt, skipped when running outside .venv-dbt",
    )
    def test_fixture_run_once_end_to_end_in_temp_workspace(self):
        dbt_exe = Path(sys.executable).with_name("dbt.exe" if os.name == "nt" else "dbt")
        if not dbt_exe.is_file():
            self.skipTest(f"dbt executable not found next to {sys.executable}")
        with tempfile.TemporaryDirectory() as tmp_dir:
            tmp = Path(tmp_dir)
            cfg = _make_config(
                tmp,
                mode="fixture",
                dbt_executable=str(dbt_exe),
                max_retries=0,
            )
            summary = run_pipeline_once(
                cfg,
                out_stream=io.StringIO(),
                err_stream=io.StringIO(),
            )
            self.assertEqual(summary.status, "WARN")
            self.assertEqual(summary.exit_code, 0)
            eval_report = json.loads(
                (tmp / "data" / "ops" / "evals" / "latest_openfda_eval.json").read_text(
                    encoding="utf-8"
                )
            )
            self.assertEqual(eval_report["overall_status"], "WARN")
            self.assertEqual(eval_report["warehouse_metrics"]["mart_row_count"], 11)


if __name__ == "__main__":
    unittest.main()
