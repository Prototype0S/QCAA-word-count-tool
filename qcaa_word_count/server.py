"""Local preview server.

The HTML preview is opened over ``http://127.0.0.1:<port>/`` instead of
``file://`` so the page can send decisions back. That is what lets the
tool write your choices into ``<name>_qcaa_decisions.json`` while you
click, without a terminal command in between.

Endpoints
---------
    GET  /              the preview page
    POST /api/apply     {"spans":..., "tables":..., "blocks":...,
                         "footnotes":..., "citations_counted":[...]}
                        -> {"ok": true, "total": N, ...}
    POST /api/quit      ends the session (the page's "Done" button)
    GET  /api/ping      liveness check

Only ``127.0.0.1`` is bound, so nothing is exposed to the network.
"""
from __future__ import annotations

import json
import secrets
import threading
import time
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from types import SimpleNamespace
from urllib.parse import parse_qs, urlparse
from typing import Callable

IDLE_TIMEOUT_SECONDS = 30 * 60
MAX_BODY_BYTES = 8 * 1024 * 1024


class _Handler(BaseHTTPRequestHandler):
    server_version = "QCAAWordCountPreview/1.0"

    # The default handlers write to stderr on every request; the tool
    # is a console app and that noise drowns the report.
    def log_message(self, fmt, *args):  # noqa: A003 - stdlib signature
        pass

    def log_error(self, fmt, *args):
        pass

    # -- helpers -----------------------------------------------------
    @property
    def _state(self):
        return self.server.state  # type: ignore[attr-defined]

    def _touch(self) -> None:
        self._state.last_activity = time.time()

    def _send(self, code: int, body: bytes, content_type: str) -> None:
        self.send_response(code)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        if body:
            self.wfile.write(body)

    def _send_json(self, code: int, payload: dict) -> None:
        body = json.dumps(payload).encode("utf-8")
        self._send(code, body, "application/json; charset=utf-8")

    def _token_ok(self, payload: dict | None = None) -> bool:
        """Reject writes that did not come from this session's page.

        The server is on localhost, but any web page in the same browser
        can POST to it. Every write must carry the session token, which
        only the served page knows (header, query string, or body).
        """
        expected = getattr(self.server.state, "token", "")
        if not expected:
            # Fail closed: a server constructed without a token must not
            # accept writes from any page that happens to guess the port.
            return False
        given = self.headers.get("X-QCAA-Token") or ""
        if not given:
            query = parse_qs(urlparse(self.path).query)
            given = (query.get("token") or [""])[0]
        if not given and isinstance(payload, dict):
            given = str(payload.get("_token") or "")
        # compare_digest(str, str) raises TypeError for non-ASCII text,
        # which killed the request thread and dropped the connection
        # without a reply. Compare bytes instead.
        return secrets.compare_digest(
            given.encode("utf-8", "surrogatepass"),
            expected.encode("utf-8", "surrogatepass"),
        )

    # -- routes ------------------------------------------------------
    def do_GET(self):  # noqa: N802 - stdlib signature
        self._touch()
        if self.path in ("/", "/index.html"):
            html_text = self._state.html
            if html_text is None:
                self._send(503, b"Loading, please refresh in a moment.",
                           "text/plain; charset=utf-8")
                return
            self._send(200, html_text.encode("utf-8"),
                       "text/html; charset=utf-8")
            return
        if self.path == "/favicon.ico":
            self._send(204, b"", "image/x-icon")
            return
        if self.path == "/api/ping":
            self._send_json(200, {"ok": True})
            return
        self._send(404, b"Not found", "text/plain; charset=utf-8")

    def do_POST(self):  # noqa: N802 - stdlib signature
        self._touch()
        try:
            length = int(self.headers.get("Content-Length") or 0)
        except ValueError:
            length = 0
        if length < 0 or length > MAX_BODY_BYTES:
            # A negative Content-Length used to pass the size check and
            # then block the worker forever in rfile.read(-1).
            self._send_json(400, {"ok": False, "error": "bad content length"})
            return

        raw = self.rfile.read(length) if length else b"{}"
        try:
            payload = json.loads(raw.decode("utf-8")) if raw else {}
        except (UnicodeDecodeError, json.JSONDecodeError):
            self._send_json(400, {"ok": False, "error": "invalid JSON"})
            return
        if not isinstance(payload, dict):
            self._send_json(400, {"ok": False, "error": "expected an object"})
            return

        path_only = urlparse(self.path).path
        if not self._token_ok(payload):
            self._send_json(403, {"ok": False, "error": "bad session token"})
            return

        if path_only == "/api/apply":
            try:
                result = self._state.apply(payload)
            except Exception as exc:  # noqa: BLE001 - report, don't crash
                self._send_json(500, {"ok": False, "error": str(exc)})
                return
            self._send_json(200, result)
            return

        if path_only == "/api/quit":
            self._send_json(200, {"ok": True})
            self._state.finished.set()
            return

        self._send_json(404, {"ok": False, "error": "unknown endpoint"})


class PreviewServer:
    """Threaded localhost server for one preview page."""

    def __init__(self, apply_callback: Callable[[dict], dict], *,
                 host: str = "127.0.0.1", port: int = 0,
                 idle_timeout: int = IDLE_TIMEOUT_SECONDS) -> None:
        self._httpd = ThreadingHTTPServer((host, port), _Handler)
        self._httpd.daemon_threads = True
        self._host = host
        self._port = self._httpd.server_address[1]
        self._idle_timeout = idle_timeout
        self._thread: threading.Thread | None = None
        self.token = secrets.token_urlsafe(16)
        self._httpd.state = SimpleNamespace(  # type: ignore[attr-defined]
            html=None,
            token=self.token,
            apply=apply_callback,
            finished=threading.Event(),
            last_activity=time.time(),
        )

    # -- lifecycle ---------------------------------------------------
    @property
    def url(self) -> str:
        return f"http://{self._host}:{self._port}/"

    def start(self) -> None:
        self._thread = threading.Thread(
            target=self._httpd.serve_forever,
            name="qcaa-preview-server",
            daemon=True,
        )
        self._thread.start()

    def set_html(self, html_text: str) -> None:
        self._httpd.state.html = html_text  # type: ignore[attr-defined]

    def open_in_browser(self) -> bool:
        try:
            return bool(webbrowser.open(self.url))
        except Exception:  # noqa: BLE001 - never fail because of the browser
            return False

    def wait(self) -> bool:
        """Block until the page says Done, Ctrl+C, or the idle timeout.

        Returns True if the user finished deliberately, False on timeout.
        """
        finished = self._httpd.state.finished  # type: ignore[attr-defined]
        try:
            while not finished.wait(1.0):
                idle = time.time() - self._httpd.state.last_activity  # type: ignore[attr-defined]
                if self._idle_timeout and idle > self._idle_timeout:
                    print()
                    print("  Preview session timed out after "
                          f"{self._idle_timeout // 60} minutes of inactivity.")
                    return False
            return True
        except KeyboardInterrupt:
            print()
            print("  Ending the browser session.")
            return True

    def stop(self) -> None:
        self._httpd.state.finished.set()  # type: ignore[attr-defined]
        try:
            self._httpd.shutdown()
        except Exception:  # noqa: BLE001 - shutdown races are harmless
            pass
        try:
            self._httpd.server_close()
        except Exception:  # noqa: BLE001
            pass
