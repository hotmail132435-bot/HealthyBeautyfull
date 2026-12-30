import json
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
from pathlib import Path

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
        self.assertEqual(result["statuses"]["M07"], "draft")

    def test_status_update_is_saved_and_returned(self):
        status, result = self.request(
            "/api/modules/M07/status",
            method="PUT",
            payload={"status": "active"},
        )
        self.assertEqual(status, 200)
        self.assertEqual(result["statuses"]["M07"], "active")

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
        self.assertEqual(sum(value == "active" for value in defaults.values()), 7)


if __name__ == "__main__":
    unittest.main()
