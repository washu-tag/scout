"""Read the environment, wire the pieces, run the minute loop."""

from __future__ import annotations

import logging
import os
import signal
import threading
from datetime import datetime, timezone

import httpx2 as httpx

from . import api
from .auth import TokenVerifier
from .enforcer import Enforcer
from .hub import Hub, HubError
from .notices import ClientToken, NoNotices, Notifier

log = logging.getLogger("jupyter-server-lifetime")
PREFIX = "JUPYTER_SERVER_LIFETIME_"


def env(name: str, default: str | None = None) -> str:
    value = os.environ.get(PREFIX + name, default)
    if value is None or not value.strip():
        raise SystemExit(f"{PREFIX}{name} is required")
    return value.strip()


def notifier(issuer: str) -> Notifier | NoNotices:
    url = os.environ.get(PREFIX + "NOTICES_URL", "").strip()
    if not url:
        log.info("notices_off")
        return NoNotices()
    client = httpx.Client(timeout=10, follow_redirects=False, trust_env=False)
    token = ClientToken(
        client,
        env("TOKEN_URL"),
        issuer,
        env("CLIENT_ID", "jupyter-server-lifetime"),
        env("CLIENT_SECRET"),
    )
    return Notifier(
        httpx.Client(base_url=url, timeout=10, follow_redirects=False, trust_env=False),
        token,
    )


def main() -> None:
    logging.basicConfig(
        level=os.environ.get(PREFIX + "LOG_LEVEL", "INFO").upper(),
        format="%(asctime)s %(levelname)s %(name)s %(message)s",
    )
    issuer = env("ISSUER").rstrip("/")
    hub = Hub.connect(env("HUB_API_URL"), env("HUB_TOKEN"))
    verifier = TokenVerifier.from_jwks(
        issuer,
        env("AUDIENCE", "jupyter-server-lifetime"),
        env("JWKS_URL", f"{issuer}/protocol/openid-connect/certs"),
    )
    enforcer = Enforcer(hub, notifier(issuer))
    interval = int(env("INTERVAL_SECONDS", "60"))
    server = api.serve(int(env("PORT", "8080")), api.Api(hub, verifier))

    stop = threading.Event()
    signal.signal(signal.SIGTERM, lambda *_: stop.set())
    signal.signal(signal.SIGINT, lambda *_: stop.set())
    while not stop.is_set():
        try:
            enforcer.run_once(datetime.now(timezone.utc))
        except HubError as exc:
            log.warning("pass_failed %s", exc)
        except Exception:
            log.exception("pass_failed")
        stop.wait(interval)
    server.shutdown()
