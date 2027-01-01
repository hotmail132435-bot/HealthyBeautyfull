import http.client
import io
import json
import os
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
from contextlib import redirect_stdout
from pathlib import Path
from unittest import mock

import backend.server as backend_server
from backend.server import create_server, get_statuses, load_modules


class ServerApiTests(unittest.TestCase):
    def setUp(self):
        self.temporary_directory = tempfile.TemporaryDirectory()
        root = Path(self.temporary_directory.name)
        web_root = root / "web"
        web_root.mkdir()
        (web_root / "index.html").write_text("<h1>HealthBeauty</h1>", encoding="utf-8")
        self.server = create_server(
            ("127.0.0.1", 0),
            database_path=root / "state.sqlite3",
            web_root=web_root,
        )
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.base_url = f"http://127.0.0.1:{self.server.server_port}"

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=2)
        self.temporary_directory.cleanup()

    def request(self, path, method="GET", payload=None):
        body = None if payload is None else json.dumps(payload).encode("utf-8")
        request = urllib.request.Request(
            self.base_url + path,
            data=body,
            method=method,
            headers={"Content-Type": "application/json"} if body else {},
        )
        try:
            response = urllib.request.urlopen(request, timeout=2)
        except urllib.error.HTTPError as error:
            response = error
        try:
            body = response.read().decode("utf-8")
            return response.status, json.loads(body) if (
                response.headers.get_content_type() == "application/json"
            ) else body
        finally:
            response.close()

    def test_module_api_returns_all_modules_and_default_statuses(self):
        status, result = self.request("/api/modules")
        self.assertEqual(status, 200)
        self.assertEqual(len(result["modules"]), 16)
        self.assertEqual(result["statuses"]["M00"], "active")
        self.assertEqual(result["statuses"]["M07"], "active")
        self.assertEqual(result["statuses"]["M08"], "draft")

    def test_status_update_is_saved_and_returned(self):
        status, result = self.request(
            "/api/modules/M08/status",
            method="PUT",
            payload={"status": "active"},
        )
        self.assertEqual(status, 200)
        self.assertEqual(result["statuses"]["M08"], "active")

    def test_invalid_module_and_status_are_rejected(self):
        status, result = self.request(
            "/api/modules/M99/status",
            method="PUT",
            payload={"status": "active"},
        )
        self.assertEqual(status, 404)
        self.assertIn("Unknown module", result["error"])

        status, result = self.request(
            "/api/modules/M04/status",
            method="PUT",
            payload={"status": "complete"},
        )
        self.assertEqual(status, 400)
        self.assertIn("status must be one of", result["error"])

    def test_static_ui_and_health_endpoint_are_served(self):
        status, page = self.request("/")
        self.assertEqual(status, 200)
        self.assertIn("HealthBeauty", page)
        status, result = self.request("/api/health")
        self.assertEqual(status, 200)
        self.assertEqual(result["status"], "ok")

    def test_defaults_are_not_mutated_when_reading_database(self):
        modules = load_modules()
        defaults = get_statuses(Path(self.temporary_directory.name) / "state.sqlite3", modules)
        self.assertEqual(sum(value == "active" for value in defaults.values()), 8)

    def test_static_blocks_path_traversal_with_403(self):
        outside = Path(self.temporary_directory.name) / "secret.txt"
        outside.write_text("do-not-leak", encoding="utf-8")

        for target in ("/../secret.txt", "/%2e%2e/secret.txt", "/../state.sqlite3"):
            with self.subTest(target=target):
                conn = http.client.HTTPConnection(
                    "127.0.0.1",
                    self.server.server_port,
                    timeout=2,
                )
                try:
                    conn.request("GET", target)
                    response = conn.getresponse()
                    payload = json.loads(response.read().decode("utf-8"))
                finally:
                    conn.close()
                self.assertEqual(response.status, 403)
                self.assertEqual(payload, {"error": "Forbidden"})

    def test_put_status_rejects_malformed_and_invalid_payloads_with_400(self):
        cases = (
            ("empty", b"", "between 1 and 4096"),
            ("oversized", b"{" + b" " * 4096, "between 1 and 4096"),
            ("invalid_utf8", b"\xff\xfe", ""),
            ("invalid_json", b"{not-json", ""),
            ("non_object_json", b'["active"]', "string status"),
            ("non_string_status", b'{"status": 123}', "string status"),
        )
        for name, raw_body, expected_fragment in cases:
            with self.subTest(case=name):
                conn = http.client.HTTPConnection(
                    "127.0.0.1",
                    self.server.server_port,
                    timeout=2,
                )
                try:
                    conn.request(
                        "PUT",
                        "/api/modules/M04/status",
                        body=raw_body,
                        headers={"Content-Type": "application/json"},
                    )
                    response = conn.getresponse()
                    payload = json.loads(response.read().decode("utf-8"))
                finally:
                    conn.close()
                self.assertEqual(response.status, 400)
                if expected_fragment:
                    self.assertIn(expected_fragment, payload["error"])

    def test_main_defaults_host_to_loopback_and_allows_env_override(self):
        fake_server = mock.MagicMock()
        with (
            mock.patch.dict(os.environ, {}, clear=True),
            mock.patch.object(backend_server, "create_server", return_value=fake_server) as create,
            redirect_stdout(io.StringIO()),
        ):
            backend_server.main()
        create.assert_called_once_with(("127.0.0.1", 8000))
        fake_server.serve_forever.assert_called_once_with()
        fake_server.server_close.assert_called_once_with()

        fake_empty = mock.MagicMock()
        with (
            mock.patch.dict(os.environ, {"HOST": ""}, clear=True),
            mock.patch.object(
                backend_server, "create_server", return_value=fake_empty
            ) as create_empty,
            redirect_stdout(io.StringIO()),
        ):
            backend_server.main()
        create_empty.assert_called_once_with(("127.0.0.1", 8000))

        fake_override = mock.MagicMock()
        with (
            mock.patch.dict(os.environ, {"HOST": "0.0.0.0", "PORT": "8080"}, clear=True),
            mock.patch.object(
                backend_server, "create_server", return_value=fake_override
            ) as create_override,
            redirect_stdout(io.StringIO()),
        ):
            backend_server.main()
        create_override.assert_called_once_with(("0.0.0.0", 8080))
        fake_override.serve_forever.assert_called_once_with()
        fake_override.server_close.assert_called_once_with()


if __name__ == "__main__":
    unittest.main()
