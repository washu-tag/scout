import httpx2 as httpx
import jwt
import pytest

from conftest import ISSUER, NOW, ago
from scout_jupyter_server_lifetime.deadline import Server
from scout_jupyter_server_lifetime.notices import ClientToken, Notifier, notice


def server(started) -> Server:
    return Server("alice", "", started, True, None, {"stop_after": "8h"})


def test_one_session_collapses_into_one_notice_with_a_key_per_kind():
    first = server(ago(hours=7))
    bodies = [notice(first, kind) for kind in ("1h", "15m", "stop")]
    assert len({b["collapseKey"] for b in bodies}) == 1
    assert len({b["idempotencyKey"] for b in bodies}) == 3
    assert bodies[0]["expiresAt"] == "2026-12-21T13:00:00Z"
    assert bodies[0]["link"] == "/hub/"
    assert "expiresAt" not in bodies[2]
    assert bodies[2]["title"] == "Your Code server stopped"
    assert not any("detail" in b for b in bodies)
    restarted = notice(server(NOW), "1h")
    assert restarted["collapseKey"] != bodies[0]["collapseKey"]


@pytest.mark.parametrize(
    ("iss", "ok"),
    [(ISSUER, True), ("http://keycloak.scout.test:8080/realms/scout", False)],
)
def test_the_sender_token_must_name_the_public_issuer(iss, ok):
    seen = {}

    def keycloak(request: httpx.Request) -> httpx.Response:
        seen.update(request.headers)
        access = jwt.encode(
            {"iss": iss, "exp": 2_000_000_000}, "k" * 32, algorithm="HS256"
        )
        return httpx.Response(200, json={"access_token": access})

    client = httpx.Client(transport=httpx.MockTransport(keycloak))
    tokens = ClientToken(
        client,
        "http://keycloak-service.scout-core:8080/realms/scout/protocol/openid-connect/token",
        ISSUER,
        "jupyter-server-lifetime",
        "secret",
    )
    if ok:
        assert tokens.get() == tokens.get()
    else:
        with pytest.raises(ValueError):
            tokens.get()
    assert seen["x-forwarded-host"] == "keycloak.scout.test"
    assert seen["x-forwarded-proto"] == "https"


def test_a_token_that_wont_decode_fails_only_that_notice():
    class BadToken:
        def get(self):
            raise jwt.DecodeError("not a JWT")

    client = httpx.Client(base_url="http://launchpad")
    assert Notifier(client, BadToken()).send(server(ago(hours=7)), "1h") is False
