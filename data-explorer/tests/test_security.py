"""Who may reach what, and how much: sign-in tokens, XNAT paths, request bodies and the download
spool."""

import asyncio
from urllib.parse import parse_qs, urlsplit

import httpx
import pytest
from data_explorer_app import members, process, search, spool, worklists, xnat
from data_explorer_app.app import create_app
from data_explorer_app.auth import XNAT_SCOPE, User
from data_explorer_app.oidc import LOGIN_COOKIE, SESSION_COOKIE, OidcClient
from data_explorer_app.settings import Settings
from fakexnat import LaunchIds, mock_xnat
from fastapi import HTTPException
from fastapi.testclient import TestClient


@pytest.fixture
def xnat_calls(monkeypatch):
    calls = []

    def handler(request):
        calls.append(
            (request.method, request.url.path, request.headers.get("authorization"))
        )
        return httpx.Response(200, json={"ResultSet": {"Result": []}})

    mock_xnat(monkeypatch, handler)
    return calls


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
    assert client.get("/api/sessions/E1/scans").status_code == 200
    assert exchanged == [("app-token", XNAT_SCOPE)]
    assert xnat_calls[0][2] == "Bearer xnat-token"


def unsigned_token(claims):
    import jwt

    return jwt.encode(claims, "k" * 32, algorithm="HS256")


@pytest.mark.parametrize(
    "token, roles",
    [
        (unsigned_token({"realm_access": {"roles": ["legacy-xnat"]}}), {"legacy-xnat"}),
        (unsigned_token({}), set()),
        (unsigned_token({"realm_access": {"roles": "legacy-xnat"}}), set()),
        (unsigned_token({"realm_access": {"roles": ["a", 7]}}), {"a"}),
        ("not-a-token", set()),
    ],
)
def test_the_realm_roles_come_from_the_xnat_token(token, roles):
    from data_explorer_app.auth import realm_roles

    assert realm_roles(token) == roles


def test_the_page_offers_xnat_s_own_pages_only_to_legacy_xnat_holders(xnat_calls):
    def me(roles):
        app = create_app(Settings(session_secret="x" * 32, client_secret="c" * 32))

        async def access_token(refresh_token):
            return "app-token", None

        async def exchange_for(token, scope, refused):
            return unsigned_token({"realm_access": {"roles": roles}})

        app.state.oidc.access_token = access_token
        app.state.oidc.exchange_for = exchange_for
        app.state.verifier.verify = lambda token: User(username="alice", token=token)
        client = TestClient(app)
        client.cookies.set(SESSION_COOKIE, app.state.cookies.seal({"rt": "r"}))
        return client.get("/api/me").json()["legacyXnat"]

    assert me(["legacy-xnat"]) is True
    assert me([]) is False
    assert me(["Legacy-XNAT"]) is False


@pytest.mark.parametrize(
    "path", ["/data/projects/../users", "/data/projects/./P1/subjects"]
)
def test_xnat_reads_refuse_dot_segments(path):
    with pytest.raises(HTTPException) as exc:
        xnat.check_request(path, {})
    assert exc.value.status_code == 404


def test_an_encoded_dot_segment_never_reaches_xnat(xnat_calls, signed_in):
    client = signed_in("alice")
    assert client.get("/api/projects/%2E%2E/people").status_code == 404
    assert xnat_calls == []


def test_processing_takes_a_project_id_not_a_dot_segment():
    with pytest.raises(HTTPException) as exc:
        asyncio.run(process.runs(Settings(), "t", "..", LaunchIds()))
    assert exc.value.status_code == 400


@pytest.mark.parametrize("project", ["A.B", "P" * 65, "P 1", ""])
def test_a_project_id_xnat_could_not_have_is_refused_everywhere(project):
    with pytest.raises(HTTPException) as exc:
        members.check(project)
    assert exc.value.status_code == 404
    viewer = search.Viewer(Settings(), "alice", "t", (), (project,))
    with pytest.raises(HTTPException) as exc:
        viewer.project_scope(project)
    assert exc.value.status_code == 404
    with pytest.raises(HTTPException) as exc:
        asyncio.run(process.runs(Settings(), "t", project, LaunchIds()))
    assert exc.value.status_code == 400


def test_a_project_id_xnat_could_have_is_taken_everywhere():
    project = "PULM_Nodule-2" + "x" * 51
    members.check(project)
    viewer = search.Viewer(Settings(), "alice", "t", (), (project,))
    assert viewer.project_scope(project) == (project,)


@pytest.mark.parametrize(
    ("login", "valid"),
    [
        ("jsmith", True),
        ("j.smith@wustl.edu", True),
        ("o'brien", True),
        ("j" * 64, True),
        ("j" * 65, False),
        (".jsmith", False),
        ("1jsmith", False),
        ("_jsmith", False),
        ("j smith", False),
        ("j/smith", False),
    ],
)
def test_project_members_and_worklist_shares_take_one_username_rule(login, valid):
    for check in (
        lambda: members.check("P1", login),
        lambda: worklists._username(login),
    ):
        if valid:
            check()
        else:
            with pytest.raises(HTTPException) as exc:
                check()
            assert exc.value.status_code == 400


@pytest.mark.parametrize(
    ("username", "login"),
    [
        ("jsmith", "jsmith"),
        ("jane@wustl.edu", "jane_wustl.edu"),
        ("o'brien-2_x.y", "o'brien-2_x.y"),
        ("a+b c/d", "a_b_c_d"),
        ("zoë", "zo_"),
    ],
)
def test_a_scout_username_maps_to_the_xnat_login_the_openid_plugin_makes(
    username, login
):
    assert xnat.login(username) == login
    assert xnat.login(login) == login


def test_a_write_without_a_session_is_refused_before_its_body_is_read(origin):
    client = TestClient(create_app(Settings(session_secret="x" * 32)))
    response = client.post(
        "/api/worklists",
        content=b'{"name": ',
        headers={**origin, "content-type": "application/json"},
    )
    assert response.status_code == 440


def test_an_oversized_body_is_refused(signed_in):
    body = b'{"name": "' + b"x" * (2 * 1024 * 1024) + b'"}'
    response = signed_in("alice").post(
        "/api/worklists",
        content=body,
        headers={"content-type": "application/json"},
    )
    assert response.status_code == 413


def test_a_scan_thumbnail_is_read_as_the_user_and_not_cached(monkeypatch, signed_in):
    asked = []

    async def fetch(settings, token, path, query, limit):
        asked.append(path)
        return b"\x89PNG", "image/png"

    monkeypatch.setattr(xnat, "fetch", fetch)
    client = signed_in("alice")
    response = client.get("/api/sessions/E1/scans/AXIAL%20CHEST,2/thumbnail")
    assert response.status_code == 200
    assert response.headers["content-type"] == "image/png"
    assert response.headers["cache-control"] == "no-store"
    assert asked == ["/xapi/experiments/E1/scan/AXIAL CHEST,2/thumbnail"]
    assert client.get("/api/sessions/E1/scans/..%2Fx/thumbnail").status_code == 404
    assert len(asked) == 1


def test_xnat_is_not_open_to_the_page_beyond_the_app_s_own_reads(xnat_calls, signed_in):
    client = signed_in("alice")
    assert client.get("/api/xnat/data/projects").status_code == 404
    assert xnat_calls == []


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
    "write": lambda s: xnat._write(s, "t", "DELETE", "/data/projects/P1/users/../x"),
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

    mock_xnat(monkeypatch, handler)
    return served


def test_a_text_preview_is_the_users_file_as_json_text(xnat_file, signed_in):
    xnat_file["body"] = b"<script>alert(1)</script>\n"
    client = signed_in("alice")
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
    assert sent.headers["authorization"] == "Bearer alice"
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
def test_a_text_preview_takes_only_a_path_a_download_could(xnat_file, signed_in, path):
    assert signed_in("alice").get("/api/text" + path).status_code == 404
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


def test_every_write_route_takes_only_same_origin_json(signed_in):
    from data_explorer_app import routes

    client = signed_in()
    areas = (
        "auth",
        "browse",
        "downloads",
        "incoming",
        "members",
        "process",
        "worklists",
    )
    writes = [
        (method, route.path.replace("{", "").replace("}", "").replace(":path", ""))
        for area in areas
        for route in getattr(routes, area).router.routes
        if route.path.startswith("/api/")
        for method in route.methods - {"GET", "HEAD"}
    ]
    assert len(writes) > 25
    for method, path in writes:
        for headers in (
            {"origin": "https://evil.example"},
            {"origin": "null"},
            {"origin": ""},
        ):
            sent = client.request(method, path, json={}, headers=headers)
            assert sent.status_code == 405, (method, path, headers)
        if method != "DELETE":
            form = client.request(
                method,
                path,
                content="a=b",
                headers={"content-type": "application/x-www-form-urlencoded"},
            )
            assert form.status_code == 405, (method, path)
    for method in ("POST", "PUT", "PATCH", "DELETE"):
        assert (
            client.request(
                method, "/api/sessions/E1/scans/2/thumbnail", json={}
            ).status_code
            == 405
        )
