"""Who may reach what, and how much: sign-in tokens, XNAT paths, request bodies, reports and the
download spool."""

import asyncio
from urllib.parse import parse_qs, urlsplit

import httpx
import pytest
from data_explorer_app import process, projects, report, search, spool, xnat
from data_explorer_app.app import create_app
from data_explorer_app.auth import XNAT_SCOPE, TokenVerifier, User, get_user
from data_explorer_app.oidc import LOGIN_COOKIE, SESSION_COOKIE, OidcClient
from data_explorer_app.settings import Settings
from fastapi import HTTPException
from fastapi.testclient import TestClient

ORIGIN = {"origin": "https://data-explorer.localtest.me:9443"}


def session(sid="E1", project="P1", accession="A1", date="2016-03-04"):
    return {
        "id": sid,
        "label": "S1_CT",
        "project": project,
        "subjectId": "SUBJ1",
        "subjectLabel": "S1",
        "date": date,
        "modality": "CT",
        "accession": accession,
        "type": "",
        "inserted": "",
        "xsiType": "xnat:ctSessionData",
    }


@pytest.fixture
def fake_lookup(monkeypatch):
    """alice can read E1 in P1, and nothing else."""

    async def listed(settings, token):
        return [{"id": "P1", "name": "P1", "role": "owner"}]

    async def types(settings, token):
        return ["xnat:ctSessionData"]

    async def lookup(viewer, ids):
        return [session(i) for i in search.session_ids(ids) if i == "E1"]

    monkeypatch.setattr(projects, "projects", listed)
    monkeypatch.setattr(search, "session_types", types)
    monkeypatch.setattr(search, "lookup", lookup)


@pytest.fixture
def xnat_calls(monkeypatch):
    calls = []

    def handler(request):
        calls.append(
            (request.method, request.url.path, request.headers.get("authorization"))
        )
        return httpx.Response(200, json={"ResultSet": {"Result": []}})

    monkeypatch.setattr(
        xnat,
        "_client",
        lambda settings, token, timeout=None: httpx.AsyncClient(
            base_url="http://xnat",
            headers={"Authorization": f"Bearer {token}"},
            transport=httpx.MockTransport(handler),
        ),
    )
    return calls


def as_alice(settings=None):
    app = create_app(settings or Settings(session_secret="x" * 32))
    app.dependency_overrides[get_user] = lambda: User(
        username="alice", token="xnat-token", app_token="app-token"
    )
    client = TestClient(app, follow_redirects=False)
    client.cookies.set(SESSION_COOKIE, app.state.cookies.seal({"rt": "r"}))
    return app, client


def test_sign_in_asks_for_the_app_alone():
    url = OidcClient(Settings(client_secret="c" * 32), None).login_url(
        state="s", nonce="n", verifier="v" * 43
    )
    assert XNAT_SCOPE not in parse_qs(urlsplit(url).query)["scope"][0].split()


def test_xnat_calls_carry_a_token_exchanged_for_xnat(xnat_calls):
    app = create_app(Settings(session_secret="x" * 32, client_secret="c" * 32))
    exchanged = []

    async def access_token(refresh_token):
        return "app-token", None

    async def exchange_for(token, scope, refused):
        exchanged.append((token, scope))
        return "xnat-token"

    app.state.oidc.access_token = access_token
    app.state.oidc.exchange_for = exchange_for
    app.state.verifier.verify = lambda token: User(username="alice", token=token)
    client = TestClient(app)
    client.cookies.set(SESSION_COOKIE, app.state.cookies.seal({"rt": "r"}))
    assert client.get("/api/xnat/data/projects").status_code == 200
    assert exchanged == [("app-token", XNAT_SCOPE)]
    assert xnat_calls[0][2] == "Bearer xnat-token"


def signed_token(claims):
    """An access token for Data Explorer signed by a throwaway key, and a verifier holding it."""
    import time

    import jwt
    from cryptography.hazmat.primitives.asymmetric import rsa

    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    settings = Settings()
    now = int(time.time())
    token = jwt.encode(
        {
            "iss": settings.oidc_issuer,
            "exp": now + 60,
            "sub": "u1",
            "azp": settings.client_id,
            "typ": "Bearer",
            "preferred_username": "alice",
            **claims,
        },
        key,
        algorithm="RS256",
    )
    verifier = TokenVerifier(settings)
    verifier.jwks = type(
        "Keys",
        (),
        {
            "get_signing_key_from_jwt": lambda self, t: type(
                "K", (), {"key": key.public_key()}
            )()
        },
    )()
    return token, verifier


@pytest.mark.parametrize(
    "claims, roles",
    [
        ({"realm_access": {"roles": ["legacy-xnat"]}}, {"legacy-xnat"}),
        ({}, set()),
        ({"realm_access": {"roles": "legacy-xnat"}}, set()),
        ({"realm_access": {"roles": ["a", 7]}}, {"a"}),
    ],
)
def test_the_signed_in_user_carries_the_realm_roles_in_the_token(claims, roles):
    token, verifier = signed_token(claims)
    assert verifier.verify(token).roles == roles


def test_the_page_offers_xnat_s_own_pages_only_to_legacy_xnat_holders(xnat_calls):
    def me(roles):
        app = create_app(Settings(session_secret="x" * 32, client_secret="c" * 32))

        async def access_token(refresh_token):
            return "app-token", None

        async def exchange_for(token, scope, refused):
            return "xnat-token"

        app.state.oidc.access_token = access_token
        app.state.oidc.exchange_for = exchange_for
        app.state.verifier.verify = lambda token: User(
            username="alice", token=token, roles=frozenset(roles)
        )
        client = TestClient(app)
        client.cookies.set(SESSION_COOKIE, app.state.cookies.seal({"rt": "r"}))
        return client.get("/api/me").json()["legacyXnat"]

    assert me({"legacy-xnat"}) is True
    assert me(set()) is False
    assert me({"Legacy-XNAT"}) is False


@pytest.mark.parametrize(
    "path", ["/data/projects/../users", "/data/projects/./P1/subjects"]
)
def test_the_xnat_proxy_refuses_dot_segments(path):
    with pytest.raises(HTTPException) as exc:
        xnat.check_request(path, {})
    assert exc.value.status_code == 404


def test_an_encoded_dot_segment_never_reaches_xnat(xnat_calls):
    _, client = as_alice()
    assert client.get("/api/xnat/data/projects/%2E%2E/users").status_code == 404
    assert xnat_calls == []


def test_processing_takes_a_project_id_not_a_dot_segment():
    with pytest.raises(HTTPException) as exc:
        asyncio.run(process.runs(Settings(), "t", "..", "alice"))
    assert exc.value.status_code == 400


def test_a_write_without_a_session_is_refused_before_its_body_is_read():
    client = TestClient(create_app(Settings(session_secret="x" * 32)))
    response = client.post(
        "/api/worklists",
        content=b'{"name": ',
        headers={**ORIGIN, "content-type": "application/json"},
    )
    assert response.status_code == 440


def test_an_oversized_body_is_refused():
    _, client = as_alice()
    body = b'{"name": "' + b"x" * (2 * 1024 * 1024) + b'"}'
    response = client.post(
        "/api/worklists",
        content=body,
        headers={**ORIGIN, "content-type": "application/json"},
    )
    assert response.status_code == 413


def test_proxied_images_are_not_cached(monkeypatch):
    async def fetch(settings, token, path, query, limit):
        return b"\x89PNG", "image/png"

    monkeypatch.setattr(xnat, "fetch", fetch)
    _, client = as_alice()
    response = client.get("/api/xnat/xapi/experiments/E1/scan/2/snapshot/4X4")
    assert response.status_code == 200
    assert response.headers["cache-control"] == "no-store"


def run_report(monkeypatch, session):
    asked = []

    def lookup(settings, token, accession, year):
        asked.append((token, accession, year))
        return {"report_text": "text"}

    monkeypatch.setattr(report, "lookup", lookup)
    app, client = as_alice(Settings(session_secret="x" * 32, trino_host="trino"))

    async def exchange_for(token, scope, refused):
        assert (token, scope) == ("app-token", report.SCOPE)
        return "trino-token"

    app.state.oidc.exchange_for = exchange_for
    return client.get("/api/report", params={"session": session}), asked


def test_a_report_is_read_for_the_users_own_session(fake_lookup, monkeypatch):
    response, asked = run_report(monkeypatch, "E1")
    assert response.status_code == 200
    assert asked == [("trino-token", "A1", 2016)]


def test_a_report_is_never_read_for_a_session_the_user_cannot_read(
    fake_lookup, monkeypatch
):
    for sid in ("E9", "E1' OR", "../E1"):
        response, asked = run_report(monkeypatch, sid)
        assert response.status_code == 404
        assert asked == []


def test_saved_search_reads_take_only_names_xnat_gave(xnat_calls):
    for search_id, column in (("..", None), ("_a_b_1/..", None), ("_a_b_1", "../x")):
        with pytest.raises(HTTPException):
            asyncio.run(
                xnat.saved_search(Settings(), "t", search_id, column, {"limit": "1"})
            )
    assert xnat_calls == []


def test_downloads_together_stay_within_the_spool_budget(tmp_path):
    async def scenario():
        budget = spool.Budget(100_000)
        go = asyncio.Event()

        async def source():
            for _ in range(20):
                yield b"x" * 10_000

        async def download():
            relay = spool.relay(source(), 1_000_000, str(tmp_path), budget=budget)
            got = len(await anext(relay))
            await go.wait()
            async for chunk in relay:
                got += len(chunk)
            return got

        tasks = [asyncio.create_task(download()) for _ in range(2)]
        await asyncio.sleep(0.2)
        held = budget.used
        go.set()
        sizes = await asyncio.gather(*tasks)
        return held, sizes, budget.used

    held, sizes, left = asyncio.run(scenario())
    # Both browsers have stopped taking, so the two downloads read ahead until the budget is
    # spent, at most one chunk past it, and no further.
    assert 100_000 <= held <= 110_000
    assert sizes == [200_000, 200_000]
    assert left == 0


def test_a_sign_in_state_of_the_wrong_shape_never_names_a_cookie():
    client = TestClient(
        create_app(Settings(session_secret="x" * 32, client_secret="c" * 32)),
        follow_redirects=False,
    )
    response = client.get(
        "/auth/callback", params={"state": "x=1; Path=/", "code": "c"}
    )
    assert response.status_code == 400
    assert "x=1" not in response.headers.get("set-cookie", "")


SENDS = {
    "fetch": lambda s: xnat.fetch(s, "t", "/data/experiments/E1/scans/..", {}, 100),
    "put_fields": lambda s: xnat.put_fields(
        s, "t", "/data/experiments/E1/scans/..", {"xsiType": "xnat:ctScanData"}
    ),
    "post_json": lambda s: xnat.post_json(s, "t", "/xapi/projects/./P1", {}),
    "send": lambda s: xnat._send(s, "t", "DELETE", "/data/projects/P1/users/../x"),
    "viewer": lambda s: xnat.prepare_viewer(s, "t", "P1", ".."),
    "zip": lambda s: xnat.stream_zip(
        s, "t", "/data/experiments/E1/resources/../files?format=zip", "x.zip"
    ),
    "text": lambda s: xnat.text(
        s, "t", "/data/experiments/E1/resources/R/files/../../../../../xapi/users"
    ),
}


@pytest.mark.parametrize("send", SENDS.values(), ids=SENDS.keys())
def test_no_request_to_xnat_has_a_dot_segment(xnat_calls, send):
    with pytest.raises(HTTPException) as exc:
        asyncio.run(send(Settings(session_secret="x" * 32)))
    assert exc.value.status_code == 404
    assert xnat_calls == []


def test_a_browser_keeps_at_most_a_few_sign_ins_under_way():
    app = create_app(Settings(session_secret="x" * 32, client_secret="c" * 32))
    client = TestClient(app, follow_redirects=False)
    sealed = [f"{LOGIN_COOKIE}_{i:016d}" for i in range(5)]
    for i, name in enumerate(sealed):
        value = app.state.cookies.fernet.encrypt_at_time(b"{}", 1_700_000_000 + i)
        client.cookies.set(name, value.decode())
    forged = f"{LOGIN_COOKIE}_forgedforgedforg"
    client.cookies.set(forged, "not-sealed-here")
    response = client.get("/auth/login")
    assert response.status_code == 302
    deleted = {
        c.split("=", 1)[0]
        for c in response.headers.get_list("set-cookie")
        if "max-age=0" in c.lower()
    }
    assert deleted == {forged, sealed[0], sealed[1]}


TEXT_PATH = "/data/experiments/E1/scans/2/resources/debug/files/run 1/out.txt"
CHUNK = 64 * 1024


@pytest.fixture
def xnat_file(monkeypatch):
    """An XNAT that sends `served["body"]` for every file, in chunks it counts."""
    served = {"body": b"", "status": 200, "chunks": 0, "requests": []}

    def handler(request):
        served["requests"].append(request)

        async def chunks():
            body = served["body"]
            for i in range(0, len(body), CHUNK):
                served["chunks"] += 1
                yield body[i : i + CHUNK]

        return httpx.Response(served["status"], content=chunks())

    monkeypatch.setattr(
        xnat,
        "_client",
        lambda settings, token, timeout=None: httpx.AsyncClient(
            base_url="http://xnat",
            headers={"Authorization": f"Bearer {token}"},
            transport=httpx.MockTransport(handler),
        ),
    )
    return served


def test_a_text_preview_is_the_users_file_as_json_text(xnat_file):
    xnat_file["body"] = b"<script>alert(1)</script>\n"
    _, client = as_alice()
    response = client.get("/api/text" + TEXT_PATH, params={"format": "zip"})
    assert response.status_code == 200
    assert response.json() == {
        "text": "<script>alert(1)</script>\n",
        "tooLarge": False,
    }
    assert response.headers["content-type"] == "application/json"
    assert response.headers["cache-control"] == "no-store"
    assert response.headers["x-content-type-options"] == "nosniff"
    [sent] = xnat_file["requests"]
    assert sent.headers["authorization"] == "Bearer xnat-token"
    assert sent.url.raw_path == (
        b"/data/experiments/E1/scans/2/resources/debug/files/run%201/out.txt"
    )


@pytest.mark.parametrize(
    "path",
    [
        "/data/experiments/E1/resources/R/files/%2E%2E/%2E%2E/%2E%2E/%2E%2E/xapi/users",
        "/data/experiments/E1/scans/%2E%2E/resources/R/files/out.txt",
        "/data/projects/P1/resources/R/files/out.txt",
        "/data/experiments/E1/files",
        "/xapi/users",
    ],
)
def test_a_text_preview_takes_only_a_path_a_download_could(xnat_file, path):
    _, client = as_alice()
    assert client.get("/api/text" + path).status_code == 404
    assert xnat_file["requests"] == []


@pytest.mark.parametrize(
    ("size", "too_large"),
    [(xnat.TEXT_BYTES, False), (xnat.TEXT_BYTES + 1, True)],
)
def test_a_text_preview_is_capped(xnat_file, size, too_large):
    xnat_file["body"] = b"a" * size
    found = asyncio.run(xnat.text(Settings(), "t", TEXT_PATH))
    assert found == {"text": "" if too_large else "a" * size, "tooLarge": too_large}


def test_a_large_file_is_read_no_further_than_the_cap(xnat_file):
    xnat_file["body"] = b"a" * (8 * xnat.TEXT_BYTES)
    assert asyncio.run(xnat.text(Settings(), "t", TEXT_PATH))["tooLarge"]
    assert xnat_file["chunks"] == xnat.TEXT_BYTES // CHUNK + 1


def test_a_text_preview_replaces_bytes_that_are_not_utf8(xnat_file):
    xnat_file["body"] = b"ok \xff\xfe\xc3\n"
    found = asyncio.run(xnat.text(Settings(), "t", TEXT_PATH))
    assert found == {"text": "ok ���\n", "tooLarge": False}


def test_a_text_preview_passes_on_xnats_refusal(xnat_file):
    xnat_file["status"] = 403
    with pytest.raises(HTTPException) as exc:
        asyncio.run(xnat.text(Settings(), "t", TEXT_PATH))
    assert exc.value.status_code == 403
