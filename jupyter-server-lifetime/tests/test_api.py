from datetime import timedelta

import httpx2 as httpx

from conftest import ago, token
from scout_jupyter_server_lifetime import api
from scout_jupyter_server_lifetime.api import Api


def bearer(user: str) -> str:
    return f"Bearer {token(preferred_username=user)}"


def test_status_of_the_callers_own_server(hub, verifier):
    started = ago(hours=1)
    hub.add(
        "alice",
        started=started,
        user_options={
            "profile": "cpu",
            "scout_profile": "CPU only",
            "scout_size": "4 CPU, 16 GiB",
            "scout_research_projects": 12,
            "zone": "research",
            "interface": "terminal",
            "stop_after": "48h",
        },
    )
    hub.add("bob", started=started, user_options={"stop_after": "8h"})
    code, body = Api(hub.client(), verifier).handle(
        "GET", "/api/server", bearer("alice")
    )
    assert code == 200
    assert body == {
        "state": "running",
        "startedAt": "2026-12-21T11:00:00Z",
        "stopAt": "2026-12-23T11:00:00Z",
        "stopAfter": "48h",
        "profile": "CPU only",
        "size": "4 CPU, 16 GiB",
        "researchProjects": 12,
        "zone": "research",
        "interface": "terminal",
    }


def test_status_without_a_stop_time_or_a_server(hub, verifier):
    hub.add(
        "alice",
        started=ago(hours=1),
        ready=False,
        pending="spawn",
        user_options={"profile": "gpu"},
    )
    service = Api(hub.client(), verifier)
    _, alice = service.handle("GET", "/api/server", bearer("alice"))
    assert (alice["state"], alice["stopAt"], alice["stopAfter"], alice["profile"]) == (
        "starting",
        None,
        None,
        "gpu",
    )
    assert service.handle("GET", "/api/server", bearer("carol")) == (200, api.STOPPED)


def test_stop_touches_only_the_callers_default_server(hub, verifier):
    hub.add("alice", started=ago(hours=1), user_options={"stop_after": "8h"})
    hub.add("alice", "gpu", started=ago(hours=1), user_options={"stop_after": "8h"})
    hub.add("bob", started=ago(hours=1), user_options={"stop_after": "8h"})
    service = Api(hub.client(), verifier)

    assert service.handle("POST", "/api/server/stop", bearer("alice")) == (
        202,
        {"state": "stopping"},
    )
    assert service.handle("POST", "/api/server/stop", bearer("alice")) == (
        202,
        {"state": "stopping"},
    )
    assert service.handle("POST", "/api/server/stop", bearer("carol"))[0] == 404
    assert hub.deleted == ["alice/"]


def test_no_token_no_answer(hub, verifier):
    hub.add("alice", started=ago(hours=1))
    service = Api(hub.client(), verifier)
    assert service.handle("POST", "/api/server/stop", None)[0] == 401
    assert service.handle("GET", "/api/server", "Bearer nonsense")[0] == 401
    assert hub.deleted == []


def test_over_http(hub, verifier):
    hub.add("alice", started=ago(minutes=5), user_options={"stop_after": "8h"})
    server = api.serve(0, Api(hub.client(), verifier))
    base = f"http://127.0.0.1:{server.server_address[1]}"
    try:
        assert httpx.get(f"{base}/healthz").status_code == 200
        response = httpx.get(
            f"{base}/api/server", headers={"Authorization": bearer("alice")}
        )
        assert response.json()["stopAt"] == "2026-12-21T19:55:00Z"
        refused = httpx.post(f"{base}/api/server/stop")
        assert refused.status_code == 401
        assert refused.headers["WWW-Authenticate"].startswith("Bearer")
    finally:
        server.shutdown()
