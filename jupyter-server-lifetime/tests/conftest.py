"""A fake JupyterHub behind `httpx.MockTransport`, a recording sender, and a signer for
Keycloak-shaped tokens."""

from __future__ import annotations

import time
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from urllib.parse import unquote

import httpx2 as httpx
import jwt
import pytest
from cryptography.hazmat.primitives.asymmetric import rsa

from scout_jupyter_server_lifetime.auth import TokenVerifier
from scout_jupyter_server_lifetime.hub import Hub

NOW = datetime(2026, 12, 21, 12, 0, tzinfo=timezone.utc)
ISSUER = "https://keycloak.scout.test/realms/scout"
AUDIENCE = "jupyter-server-lifetime"
KEY = rsa.generate_private_key(public_exponent=65537, key_size=2048)
OTHER_KEY = rsa.generate_private_key(public_exponent=65537, key_size=2048)


def iso(value: datetime) -> str:
    return value.isoformat().replace("+00:00", "Z")


@dataclass
class FakeHub:
    """Users and their active servers, as the hub's REST API shows them."""

    users: dict[str, dict[str, dict]] = field(default_factory=dict)
    page_size: int = 2
    deleted: list[str] = field(default_factory=list)

    def add(self, user: str, name: str = "", started: datetime | None = None, **model):
        options = model.pop("user_options", {})
        self.users.setdefault(user, {})[name] = {
            "name": name,
            "started": iso(started) if started else None,
            "ready": True,
            "pending": None,
            "user_options": options,
            **model,
        }

    def handle(self, request: httpx.Request) -> httpx.Response:
        assert request.headers["Authorization"] == "token hub-secret"
        parts = [unquote(p) for p in request.url.path.split("/")[3:]]
        if request.method == "GET" and parts == ["users"]:
            assert request.url.params["state"] == "active"
            offset = int(request.url.params["offset"])
            names = sorted(u for u, servers in self.users.items() if servers)
            page = names[offset : offset + self.page_size]
            more = offset + self.page_size < len(names)
            return httpx.Response(
                200,
                json={
                    "items": [{"name": u, "servers": self.users[u]} for u in page],
                    "_pagination": {
                        "next": {"offset": offset + self.page_size} if more else None
                    },
                },
            )
        if request.method == "GET" and len(parts) == 2:
            if parts[1] not in self.users:
                return httpx.Response(404, json={"status": 404})
            return httpx.Response(
                200, json={"name": parts[1], "servers": self.users[parts[1]]}
            )
        if request.method == "DELETE" and parts[0] == "users":
            user = parts[1]
            name = parts[3] if parts[2:3] == ["servers"] else ""
            self.deleted.append(f"{user}/{name}")
            self.users[user][name]["pending"] = "stop"
            return httpx.Response(202)
        return httpx.Response(500, json={"unexpected": str(request.url)})

    def client(self) -> Hub:
        return Hub.connect(
            "http://hub:8081/hub/api", "hub-secret", httpx.MockTransport(self.handle)
        )


@dataclass
class Recorder:
    """Stands in for the launchpad sender; `fail` refuses every notice."""

    sent: list[tuple[str, str, str]] = field(default_factory=list)
    fail: bool = False

    def send(self, server, kind: str) -> bool:
        if self.fail:
            return False
        self.sent.append((server.user, server.name, kind))
        return True


@pytest.fixture
def hub() -> FakeHub:
    return FakeHub()


def token(key=KEY, **changes) -> str:
    claims = {
        "iss": ISSUER,
        "aud": ["jupyter-server-lifetime", "scout-users-api"],
        "exp": int(time.time()) + 300,
        "typ": "Bearer",
        "azp": "launchpad",
        "preferred_username": "alice",
        **changes,
    }
    return jwt.encode(
        {k: v for k, v in claims.items() if v is not None}, key, algorithm="RS256"
    )


class Keys:
    def get_signing_key_from_jwt(self, _token):
        return SimpleNamespace(key=KEY.public_key())


@pytest.fixture
def verifier() -> TokenVerifier:
    return TokenVerifier(ISSUER, AUDIENCE, Keys())


def ago(**kwargs) -> datetime:
    return NOW - timedelta(**kwargs)
