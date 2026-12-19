"""A stand-in for the backend: serves the contract fixtures over HTTP.

The UI tests point ``HEATMAP_API_URL`` at it, so they need no backend
process and no database. It can stop and restart on the same port, to test
how the app behaves offline.
"""

from __future__ import annotations

import json
import socket
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

FIXTURES = Path(__file__).resolve().parent / "fixtures" / "api"


def load_fixture(name: str) -> dict:
    return json.loads((FIXTURES / name).read_text())


def dashboard_fixture(params: dict[str, str]) -> dict:
    if params.get("state") == "CA":
        return load_fixture("dashboard_CA.json")
    if params.get("metric") == "volume":
        return load_fixture("dashboard_volume_1h.json")
    return load_fixture("dashboard.json")


def free_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


class StubApi:
    def __init__(self, port: int | None = None) -> None:
        self.port = port or free_port()
        self.requests: list[tuple[str, dict[str, str]]] = []
        self._server: ThreadingHTTPServer | None = None

    @property
    def url(self) -> str:
        return f"http://127.0.0.1:{self.port}"

    def start(self) -> None:
        stub = self

        class Handler(BaseHTTPRequestHandler):
            def do_GET(self) -> None:  # noqa: N802 (http.server's name)
                url = urlparse(self.path)
                params = {k: v[-1] for k, v in parse_qs(url.query).items()}
                stub.requests.append((url.path, params))
                if url.path == "/api/v1/dashboard":
                    body = dashboard_fixture(params)
                elif url.path == "/api/v1/health":
                    body = load_fixture("health.json")
                elif url.path == "/api/v1/states":
                    body = load_fixture("states.json")
                else:
                    self.send_error(404)
                    return
                data = json.dumps(body).encode()
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            def log_message(self, format: str, *args: object) -> None:
                pass  # keep test output quiet

        ThreadingHTTPServer.allow_reuse_address = True
        self._server = ThreadingHTTPServer(("127.0.0.1", self.port), Handler)
        threading.Thread(target=self._server.serve_forever, daemon=True).start()

    def stop(self) -> None:
        if self._server is not None:
            self._server.shutdown()
            self._server.server_close()
            self._server = None
