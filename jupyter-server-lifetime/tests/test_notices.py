import httpx2 as httpx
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


@pytest.mark.parametrize(("expires_in", "fetches"), [(300, 1), (10, 2)])
def test_the_sender_token_is_reused_until_shortly_before_it_expires(
    expires_in, fetches
):
    seen = {}
    calls = []

    def keycloak(request: httpx.Request) -> httpx.Response:
        seen.update(request.headers)
        calls.append(request)
        return httpx.Response(
            200, json={"access_token": f"token-{len(calls)}", "expires_in": expires_in}
        )

    client = httpx.Client(transport=httpx.MockTransport(keycloak))
    tokens = ClientToken(
        client,
        "http://keycloak-service.scout-core:8080/realms/scout/protocol/openid-connect/token",
        ISSUER,
        "jupyter-server-lifetime",
        "secret",
    )
    tokens.get()
    tokens.get()
    assert len(calls) == fetches
    assert seen["x-forwarded-host"] == "keycloak.scout.test"
    assert seen["x-forwarded-proto"] == "https"


def test_a_failed_token_fails_only_that_notice():
    class BadToken:
        def get(self):
            raise RuntimeError("Keycloak is down")

    client = httpx.Client(base_url="http://launchpad")
    assert Notifier(client, BadToken()).send(server(ago(hours=7)), "1h") is False
