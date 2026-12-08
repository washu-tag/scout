"""The pod-IP listener: liveness, readiness, metrics. All read-only.

`/healthz` answers 200 whenever the process is up, so an XNAT or Keycloak outage
never restarts the pod and starts its start-up fill again. `/readyz` answers 200 once a
Keycloak check has completed.
"""

import logging
import threading
from collections.abc import Callable
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from prometheus_client import CONTENT_TYPE_LATEST

log = logging.getLogger("xnat-role-reconciler")


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    disable_nagle_algorithm = True
    timeout = 10

    def log_message(self, fmt, *args):
        log.debug("http %s", fmt % args)

    def reply(self, code: int, body: bytes, content_type: str) -> None:
        self.send_response(code)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("X-Content-Type-Options", "nosniff")
        self.end_headers()
        self.wfile.write(body)

    def response_for(self, path: str) -> tuple[int, bytes, str]:
        if path == "/healthz":
            return 200, b"ok", "text/plain"
        if path == "/readyz":
            if self.server.ready():
                return 200, b"ready", "text/plain"
            return 503, b"no Keycloak check completed yet", "text/plain"
        if path == "/metrics":
            return 200, self.server.metrics(), CONTENT_TYPE_LATEST
        return 404, b"not found", "text/plain"

    def do_GET(self):
        path = self.path.split("?")[0].rstrip("/") or "/"
        try:
            code, body, content_type = self.response_for(path)
        except Exception:
            log.exception("GET %s failed", path.replace("\r", "").replace("\n", ""))
            code, body, content_type = 500, b"internal error", "text/plain"
        self.reply(code, body, content_type)


def serve(
    port: int, ready: Callable[[], bool], metrics: Callable[[], bytes]
) -> ThreadingHTTPServer:
    server = ThreadingHTTPServer(("", port), Handler)
    server.ready = ready
    server.metrics = metrics
    threading.Thread(target=server.serve_forever, daemon=True).start()
    log.info("health endpoint on :%s (/healthz, /readyz, /metrics)", port)
    return server
