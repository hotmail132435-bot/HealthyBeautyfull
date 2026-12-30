import json
import mimetypes
import os
import sqlite3
from contextlib import closing
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import unquote, urlsplit

PROJECT_ROOT = Path(__file__).resolve().parent.parent
MODULES_FILE = PROJECT_ROOT / "frontend" / "src" / "modules.json"
DEFAULT_WEB_ROOT = PROJECT_ROOT / "frontend" / "dist"
VALID_STATUSES = {"draft", "active", "frozen"}


def load_modules():
    with MODULES_FILE.open(encoding="utf-8") as file:
        modules = json.load(file)
    if len(modules) != 16:
        raise ValueError(f"Expected 16 roadmap modules, found {len(modules)}")
    return modules


def initialize_database(database_path):
    database_path = Path(database_path)
    database_path.parent.mkdir(parents=True, exist_ok=True)
    with closing(sqlite3.connect(database_path)) as connection, connection:
        connection.execute(
            """
            CREATE TABLE IF NOT EXISTS module_status (
                module_id TEXT PRIMARY KEY,
                status TEXT NOT NULL CHECK (status IN ('draft', 'active', 'frozen'))
            )
            """
        )


def get_statuses(database_path, modules):
    with closing(sqlite3.connect(database_path)) as connection:
        saved = dict(connection.execute("SELECT module_id, status FROM module_status"))
    return {module["id"]: saved.get(module["id"], module["status"]) for module in modules}


def update_status(database_path, module_id, status, module_ids):
    if module_id not in module_ids:
        raise KeyError(module_id)
    if status not in VALID_STATUSES:
        raise ValueError("status must be one of: draft, active, frozen")
    with closing(sqlite3.connect(database_path)) as connection, connection:
        connection.execute(
            """
            INSERT INTO module_status (module_id, status) VALUES (?, ?)
            ON CONFLICT(module_id) DO UPDATE SET status = excluded.status
            """,
            (module_id, status),
        )


def create_server(address=("127.0.0.1", 8000), database_path=None, web_root=None):
    modules = load_modules()
    database_path = Path(database_path or os.environ.get(
        "HEALTHBEAUTY_DB_PATH", PROJECT_ROOT / "data" / "status.sqlite3"
    ))
    web_root = Path(web_root or os.environ.get("HEALTHBEAUTY_WEB_ROOT", DEFAULT_WEB_ROOT)).resolve()
    initialize_database(database_path)
    module_ids = {module["id"] for module in modules}

    class RequestHandler(BaseHTTPRequestHandler):
        def send_json(self, status_code, payload):
            body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
            self.send_response(status_code)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def do_GET(self):
            path = urlsplit(self.path).path
            if path == "/api/health":
                self.send_json(200, {"status": "ok"})
                return
            if path == "/api/modules":
                self.send_json(200, {
                    "modules": modules,
                    "statuses": get_statuses(database_path, modules),
                })
                return
            self.serve_static(path)

        def do_PUT(self):
            path = urlsplit(self.path).path
            prefix = "/api/modules/"
            suffix = "/status"
            if not path.startswith(prefix) or not path.endswith(suffix):
                self.send_json(404, {"error": "API endpoint not found"})
                return
            module_id = path[len(prefix):-len(suffix)]
            try:
                content_length = int(self.headers.get("Content-Length", "0"))
                if content_length <= 0 or content_length > 4096:
                    raise ValueError("Request body must be between 1 and 4096 bytes")
                payload = json.loads(self.rfile.read(content_length).decode("utf-8"))
                if not isinstance(payload, dict) or not isinstance(payload.get("status"), str):
                    raise ValueError("Request must contain a string status")
                update_status(database_path, module_id, payload["status"], module_ids)
            except KeyError:
                self.send_json(404, {"error": f"Unknown module: {module_id}"})
                return
            except (UnicodeDecodeError, json.JSONDecodeError, ValueError) as error:
                self.send_json(400, {"error": str(error)})
                return
            self.send_json(200, {
                "moduleId": module_id,
                "statuses": get_statuses(database_path, modules),
            })

        def serve_static(self, request_path):
            relative_path = unquote(request_path).lstrip("/") or "index.html"
            file_path = (web_root / relative_path).resolve()
            if file_path != web_root and web_root not in file_path.parents:
                self.send_json(403, {"error": "Forbidden"})
                return
            if not file_path.is_file():
                self.send_json(404, {"error": "Not found"})
                return
            content = file_path.read_bytes()
            content_type = mimetypes.guess_type(file_path.name)[0] or "application/octet-stream"
            if content_type.startswith("text/") or content_type in {
                "application/javascript",
                "application/json",
            }:
                content_type += "; charset=utf-8"
            self.send_response(200)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(content)))
            self.send_header("X-Content-Type-Options", "nosniff")
            self.end_headers()
            self.wfile.write(content)

        def log_message(self, format_string, *args):
            super().log_message(format_string, *args)

    return ThreadingHTTPServer(address, RequestHandler)


def main():
    host = os.environ.get("HOST") or "127.0.0.1"
    port = int(os.environ.get("PORT", "8000"))
    server = create_server((host, port))
    print(f"HealthBeauty API and UI listening on http://{host}:{port}", flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("Shutting down HealthBeauty server.", flush=True)
    finally:
        server.server_close()


if __name__ == "__main__":
    main()
