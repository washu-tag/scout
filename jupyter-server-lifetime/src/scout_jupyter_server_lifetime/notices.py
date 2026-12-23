"""Bell notices through the launchpad (ADR 0043), sent as the service's own Keycloak
client with a client-credentials token."""

from __future__ import annotations

import hashlib
import logging
import threading
import time
from urllib.parse import urlsplit

import httpx2 as httpx
import jwt

from .deadline import STOP, Server, isoformat

log = logging.getLogger("jupyter-server-lifetime")

SCOPE = "launchpad-notifications"
CATEGORY = "server-stop"
TEXT = {
    "1h": ("Your Code server stops in 1 hour", "/hub/"),
    "15m": ("Your Code server stops in 15 minutes", "/hub/"),
    STOP: ("Your Code server stopped", "/hub/spawn"),
}


def _digest(server: Server) -> str:
    return hashlib.sha256("\n".join(server.session).encode()).hexdigest()[:40]


def notice(server: Server, kind: str) -> dict:
    """One session's notices share a collapse key, so each replaces the one before."""
    title, link = TEXT[kind]
    body = {
        "recipients": {"users": [server.user]},
        "category": CATEGORY,
        "title": title,
        "link": link,
        "collapseKey": f"server-{_digest(server)}",
        "idempotencyKey": f"server-{kind}-{_digest(server)}",
    }
    if kind != STOP:
        body["expiresAt"] = isoformat(server.stop_at)
    return body


class ClientToken:
    """The client-credentials token, reused until shortly before it expires.

    The launchpad accepts only tokens whose issuer is the realm's public URL. A token
    fetched from Keycloak's in-cluster URL names that URL's host unless the request
    carries the public origin in forwarded headers, which Keycloak trusts.
    """

    def __init__(
        self,
        client: httpx.Client,
        token_url: str,
        issuer: str,
        client_id: str,
        client_secret: str,
    ):
        self.client = client
        self.token_url = token_url
        self.issuer = issuer
        self.auth = (client_id, client_secret)
        self.headers = forwarded_headers(token_url, issuer)
        self.lock = threading.Lock()
        self.token: str | None = None
        self.expires = 0.0

    def get(self) -> str:
        with self.lock:
            if self.token and time.time() < self.expires - 30:
                return self.token
            response = self.client.post(
                self.token_url,
                data={"grant_type": "client_credentials", "scope": SCOPE},
                auth=self.auth,
                headers=self.headers,
            )
            response.raise_for_status()
            token = response.json()["access_token"]
            claims = jwt.decode(token, options={"verify_signature": False})
            if claims.get("iss") != self.issuer:
                raise ValueError(
                    f"Keycloak issued a token for {claims.get('iss')!r}, not {self.issuer!r}"
                )
            self.token, self.expires = token, float(claims["exp"])
            return token


def forwarded_headers(token_url: str, issuer: str) -> dict[str, str]:
    public, internal = urlsplit(issuer), urlsplit(token_url)
    if (public.scheme, public.netloc) == (internal.scheme, internal.netloc):
        return {}
    port = public.port or (443 if public.scheme == "https" else 80)
    return {
        "X-Forwarded-Proto": public.scheme,
        "X-Forwarded-Host": public.hostname or "",
        "X-Forwarded-Port": str(port),
    }


class Notifier:
    def __init__(self, client: httpx.Client, token: ClientToken):
        self.client = client
        self.token = token

    def send(self, server: Server, kind: str) -> bool:
        """Whether the launchpad took the notice (or had it already)."""
        try:
            response = self.client.post(
                "/api/notifications",
                json=notice(server, kind),
                headers={"Authorization": f"Bearer {self.token.get()}"},
            )
        except Exception as exc:  # one failed notice must not stop the pass
            log.warning(
                "notice_failed kind=%s reason=%s: %s", kind, type(exc).__name__, exc
            )
            return False
        if response.is_error:
            log.warning(
                "notice_refused kind=%s status=%s body=%s",
                kind,
                response.status_code,
                response.text[:200],
            )
            return False
        return True


class NoNotices:
    def send(self, server: Server, kind: str) -> bool:
        return True
