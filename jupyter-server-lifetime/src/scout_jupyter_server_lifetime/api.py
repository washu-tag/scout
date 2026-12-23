"""The launchpad's API: the caller's own default server, and stopping it."""

from __future__ import annotations

import json
import logging
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from .auth import KeysUnavailable, TokenVerifier, Unauthorized
from .deadline import Server, isoformat
from .hub import Hub, HubError

log = logging.getLogger("jupyter-server-lifetime")

STOPPED = {
    "state": "stopped",
    "startedAt": None,
    "stopAt": None,
    "stopAfter": None,
    "profile": None,
    "size": None,
    "researchProjects": None,
    "zone": None,
    "interface": None,
}


def _text(value: object) -> str | None:
    return value if isinstance(value, str) and value else None


def status(server: Server | None) -> dict:
    if server is None:
        return dict(STOPPED)
    options = server.options
    projects = options.get("scout_research_projects")
    return {
        "state": server.state,
        "startedAt": isoformat(server.started),
        "stopAt": isoformat(server.stop_at),
        "stopAfter": server.stop_after,
        "profile": _text(options.get("scout_profile")) or _text(options.get("profile")),
        "size": _text(options.get("scout_size")),
        "researchProjects": (
            projects
            if isinstance(projects, int) and not isinstance(projects, bool)
            else None
        ),
        "zone": _text(options.get("zone")),
        "interface": _text(options.get("interface")),
    }


class Api:
    def __init__(self, hub: Hub, verifier: TokenVerifier):
        self.hub = hub
        self.verifier = verifier

    def handle(
        self, method: str, path: str, authorization: str | None
    ) -> tuple[int, dict]:
        if path == "/healthz" and method == "GET":
            return 200, {"status": "ok"}
        routes = {
            ("GET", "/api/server"): self.read,
            ("POST", "/api/server/stop"): self.stop,
        }
        route = routes.get((method, path))
        if route is None:
            return 404, {"error": "not_found"}
        try:
            user = self.verifier.username(authorization)
            return route(user)
        except Unauthorized as exc:
            return 401, {"error": str(exc)}
        except KeysUnavailable:
            return 503, {"error": "keys_unavailable"}
        except HubError as exc:
            log.warning("hub_unavailable %s", exc)
            return 502, {"error": "hub_unavailable"}

    def read(self, user: str) -> tuple[int, dict]:
        return 200, status(self.hub.server(user))

    def stop(self, user: str) -> tuple[int, dict]:
        server = self.hub.server(user)
        if server is None:
            return 404, {"error": "not_running"}
        if server.state != "stopping":
            self.hub.stop(server)
            log.info("stopped_by_user user=%s", user)
        return 202, {"state": "stopping"}


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    timeout = 30

    def log_message(self, fmt, *args):
        log.debug("http %s", fmt % args)

    def _serve(self, method: str) -> None:
        length = int(self.headers.get("Content-Length") or 0)
        if length:
            self.rfile.read(min(length, 65536))
        path = self.path.split("?", 1)[0].rstrip("/") or "/"
        try:
            code, body = self.server.api.handle(
                method, path, self.headers.get("Authorization")
            )
        except Exception:
            log.exception("request failed")
            code, body = 500, {"error": "internal"}
        payload = json.dumps(body).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(payload)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        if code == 401:
            self.send_header("WWW-Authenticate", 'Bearer error="invalid_token"')
        self.end_headers()
        self.wfile.write(payload)

    def do_GET(self):
        self._serve("GET")

    def do_POST(self):
        self._serve("POST")


def serve(port: int, api: Api) -> ThreadingHTTPServer:
    server = ThreadingHTTPServer(("", port), Handler)
    server.api = api
    server.daemon_threads = True
    threading.Thread(target=server.serve_forever, daemon=True).start()
    log.info("listening port=%s", port)
    return server
