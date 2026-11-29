"""Shared plumbing for the device simulators: a threaded HTTP server bound to 127.0.0.1."""
from __future__ import annotations

import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any


class SimPortBusy(RuntimeError):
    """The simulator could not bind its port (still busy after retrying). Tests turn this into pytest.skip."""


class _Server(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = False


class BaseSim:
    HOST = "127.0.0.1"
    BIND_RETRY_SECONDS = 5.0

    def __init__(self, port: int = 80):
        self.port = port
        self.requests: list[dict[str, Any]] = []
        self.lock = threading.RLock()
        self._httpd: _Server | None = None
        self._thread: threading.Thread | None = None

    # subclasses implement: handle(handler, method, path, query, body) -> (status, headers, body_bytes)
    def handle(self, handler: BaseHTTPRequestHandler, method: str, path: str, query: dict[str, list[str]],
               body: bytes) -> tuple[int, dict[str, str], bytes]:
        raise NotImplementedError

    def start(self) -> "BaseSim":
        sim = self

        class Handler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"
            wbufsize = 65536          # one TCP write per reply (avoids Nagle + delayed-ACK stalls)

            def log_message(self, *a):  # silence
                pass

            def _serve(self, method: str):
                from urllib.parse import parse_qs, urlsplit
                parts = urlsplit(self.path)
                n = int(self.headers.get("Content-Length") or 0)
                body = self.rfile.read(n) if n else b""
                with sim.lock:
                    query = parse_qs(parts.query, keep_blank_values=True)
                    status, headers, payload = sim.handle(self, method, parts.path, query, body)
                    sim.requests.append({"method": method, "path": parts.path,
                                         "query": {k: v[-1] for k, v in query.items()},
                                         "body": body.decode("utf-8", "replace"), "status": status,
                                         "authorization": self.headers.get("Authorization")})
                self.send_response(status)
                for k, v in headers.items():
                    self.send_header(k, v)
                self.send_header("Content-Length", str(len(payload)))
                self.end_headers()
                self.wfile.write(payload)
                self.wfile.flush()

            def do_GET(self):
                self._serve("GET")

            def do_POST(self):
                self._serve("POST")

        deadline = time.monotonic() + self.BIND_RETRY_SECONDS
        last: Exception | None = None
        while True:
            try:
                self._httpd = _Server((self.HOST, self.port), Handler)
                break
            except OSError as e:
                last = e
                if time.monotonic() >= deadline:
                    raise SimPortBusy(f"cannot bind {self.HOST}:{self.port}: {last}") from last
                time.sleep(0.25)
        self.port = self._httpd.server_address[1]
        self._thread = threading.Thread(target=self._httpd.serve_forever, daemon=True)
        self._thread.start()
        return self

    def stop(self) -> None:
        if self._httpd:
            self._httpd.shutdown()
            self._httpd.server_close()
            self._httpd = None
        if self._thread:
            self._thread.join(timeout=5)
            self._thread = None

    def __enter__(self):
        return self.start()

    def __exit__(self, *exc):
        self.stop()
