import pytest
from data_explorer_app import xnat
from data_explorer_app.app import create_app
from data_explorer_app.oidc import SESSION_COOKIE
from data_explorer_app.settings import MIB, Settings
from fastapi import HTTPException
from fastapi.testclient import TestClient


def signed_in(app, client):
    """A session cookie, which writes need before the user is looked up."""
    client.cookies.set(SESSION_COOKIE, app.state.cookies.seal({"rt": "r"}))
    return client


@pytest.fixture
def client(tmp_path):
    (tmp_path / "index.html").write_text("<p>Data Explorer</p>")
    settings = Settings(
        client_secret="x" * 32,
        session_secret="s" * 32,
        static_dir=tmp_path,
        frame_ancestors="https://demo.example.org",
    )
    return TestClient(create_app(settings), follow_redirects=False)


@pytest.mark.parametrize(
    "path",
    [
        "/data/projects",
        "/data/projects/PULM_NODULE/subjects",
        "/data/projects/201601/users",
        "/data/experiments",
        "/data/experiments/XNAT_E00001/scans",
        "/data/experiments/XNAT_E00001/scans/2/resources",
        "/data/prearchive/projects",
        "/xapi/experiments/XNAT_E00001/scan/2/thumbnail",
        "/xapi/experiments/XNAT_E00001/scan/2/snapshot/4X4",
        "/data/experiments/XNAT_E00001/scans/AXIAL CHEST,2/resources",
        "/xapi/experiments/XNAT_E00001/scan/AXIAL CHEST,2/thumbnail",
        "/data/prearchive/projects/P1/20260101_101010123/S1_MR/logs",
    ],
)
def test_allowed_paths(path):
    result = xnat.check_request(path, {})
    assert path.startswith("/xapi/") or result["format"] == "json"


@pytest.mark.parametrize(
    "path",
    [
        "/data/user",
        "/data/projects/P/subjects/S/experiments/E/scans/1/resources/DICOM/files",
        "/data/experiments/../user",
        "/xapi/users",
        "/data/services/archive",
        "/xapi/experiments/E/scan/1/snapshot/10X10",
        "/data/projects/P 1/subjects",
    ],
)
def test_refused_paths(path):
    with pytest.raises(HTTPException) as exc:
        xnat.check_request(path, {})
    assert exc.value.status_code == 404


def test_refused_params():
    with pytest.raises(HTTPException):
        xnat.check_request("/data/projects", {"XNAT_CSRF": "x"})
    with pytest.raises(HTTPException):
        xnat.check_request("/data/experiments", {"columns": "ID\nX"})
    assert xnat.check_request("/data/projects", {"owner": "true", "format": "xml"}) == {
        "owner": "true",
        "format": "json",
    }


def test_dicom_header_is_one_archived_scan():
    src = "/archive/projects/PULM_NODULE/experiments/XNAT_E00001/scans/2"
    assert xnat.check_request("/data/services/dicomdump", {"src": src}) == {
        "src": src,
        "format": "json",
    }
    for bad in (
        "",
        "/archive/projects/P/experiments/E",
        "/archive/projects/P/experiments/E/scans/2/resources/DICOM/files/a.dcm",
        "/archive/projects/../experiments/E/scans/2",
        "/prearchive/projects/P/20260101_000000/E/scans/2",
    ):
        with pytest.raises(HTTPException) as exc:
            xnat.check_request("/data/services/dicomdump", {"src": bad} if bad else {})
        assert exc.value.status_code == 400
    with pytest.raises(HTTPException):
        xnat.check_request("/data/projects", {"src": src})


def test_page_load_signs_in(client):
    response = client.get("/p/PULM_NODULE", headers={"accept": "text/html"})
    assert response.status_code == 302
    assert response.headers["location"] == "/auth/login?rd=/p/PULM_NODULE"
    assert (
        "frame-ancestors https://demo.example.org"
        in response.headers["content-security-policy"]
    )


def test_a_page_whose_last_part_has_a_dot_still_loads(client):
    page = client.get("/p/P1/e/E1/scan/1.1", headers={"accept": "text/html"})
    assert page.status_code == 200 and "Data Explorer" in page.text
    assert (
        client.get("/p/P1/e/E1/scan/1.1", headers={"accept": "image/png"}).status_code
        == 404
    )
    assert (
        client.get("/assets/gone.js", headers={"accept": "text/html"}).status_code
        == 404
    )


def test_api_needs_session_and_is_read_only(client):
    assert client.get("/api/xnat/data/projects").status_code == 440
    assert client.post("/api/xnat/data/projects").status_code == 405
    assert (
        client.put("/api/projects/P1/members/bob", json={"role": "owner"}).status_code
        == 405
    )
    assert client.delete("/api/projects/P1/members/bob").status_code == 405
    assert client.get("/api/nope").status_code == 404


def test_health(client):
    assert client.get("/healthz").json() == {"status": "ok"}


def test_report_needs_trino_and_a_real_accession():
    from data_explorer_app import report

    with pytest.raises(HTTPException) as exc:
        report.lookup(Settings(), "t", "272490269", 2016)
    assert exc.value.status_code == 404
    for accession in ("A1\nB", "A1\\B", "x" * 65, ""):
        with pytest.raises(HTTPException) as exc:
            report.lookup(Settings(trino_host="trino"), "t", accession, None)
        assert exc.value.status_code == 400
    # DICOM allows spaces and slashes, and the query binds the value as a parameter.
    assert report.ACCESSION.match("CT 24/0001")


def test_report_reads_only_the_text_and_its_sections(monkeypatch):
    from data_explorer_app import report

    queries = []

    def run(settings, token, sql, params, many=False):
        queries.append(sql)
        return ("text", "findings", "impression")

    monkeypatch.setattr(report, "_run", run)
    found = report.lookup(Settings(trino_host="trino"), "t", "272490269", 2016)
    assert found == {
        "report_text": "text",
        "report_section_findings": "findings",
        "report_section_impression": "impression",
    }
    selected = queries[0].split(" FROM ")[0]
    assert (
        selected
        == "SELECT report_text, report_section_findings, report_section_impression"
    )


def test_project_roles_come_from_the_accessible_listing(monkeypatch, caplog):
    import asyncio

    from data_explorer_app import projects as index

    listings = {
        # XNAT's plain listing names the protected project P5 too, though it can't be opened.
        ("columns",): [
            {"ID": p, "name": p, "XNAT:projectData/active": "0" if p == "P4" else "1"}
            for p in ("P1", "P2", "P3", "P4", "P5")
        ],
        ("permissions", "dataType"): [
            {"id": p, "secondary_id": p} for p in ("P1", "P2", "P3", "P4")
        ],
        ("accessible",): [
            {"id": "P1", "user_role_7": "Owners", "project_access": "private"},
            {"id": "P2", "user_role_7": "Members"},
            {"id": "P3", "user_role_7": "Collaborators"},
            {"id": "P4", "user_role_7": ""},
            {
                "id": "P5",
                "name": "Protected",
                "user_role_7": "",
                "project_access": "protected",
            },
        ],
    }

    async def fake_rows(settings, token, path, params):
        if "columns" in params:
            assert "xnat:projectData/active" in params["columns"].split(",")
        if "permissions" in params:
            assert params == {"permissions": "read", "dataType": "xnat:subjectData"}
        return listings[tuple(params)]

    groups = []

    async def fake_json(settings, token, path, query):
        assert path == "/xapi/access/projects"
        return [{"group_id": g} for g in groups]

    monkeypatch.setattr(xnat, "rows", fake_rows)
    monkeypatch.setattr(xnat, "json_get", fake_json)
    projects = asyncio.run(index.projects(Settings(), "t"))
    assert {p["id"]: p["role"] for p in projects} == {
        "P1": "owner",
        "P2": "member",
        "P3": "collaborator",
        "P4": "viewer",
        "P5": "none",
    }
    assert projects[-1]["name"] == "Protected"
    assert [p["access"] for p in projects] == ["private", None, None, None, "protected"]
    assert [p["id"] for p in projects if p.get("inactive")] == ["P4"]
    folded = index.fold(projects)
    assert [p["id"] for p in folded] == ["P1", "P2", "P3", "P5", "~inactive"]
    assert folded[-1]["parts"] == [{"id": "P4", "name": "P4", "role": "viewer"}]

    # XNAT's read listing leaves out what a site-wide group opens.
    groups.append("ALL_DATA_ACCESS")
    projects = asyncio.run(index.projects(Settings(), "t"))
    assert projects[-1]["id"] == "P5" and projects[-1]["role"] == "viewer"

    for row in listings[("columns",)]:
        del row["XNAT:projectData/active"]
    with caplog.at_level("WARNING", logger="data_explorer_app.projects"):
        projects = asyncio.run(index.projects(Settings(), "t"))
    assert not [p for p in projects if p.get("inactive")]
    assert "no project's active flag" in caplog.text


def test_memo_reuses_a_value_while_fresh_and_builds_one_at_a_time(monkeypatch):
    import asyncio

    from data_explorer_app import search

    clock = [0.0]
    monkeypatch.setattr(search.time, "monotonic", lambda: clock[0])
    calls = []

    async def build():
        calls.append(1)
        await asyncio.sleep(0)
        return len(calls)

    async def scenario():
        memo = search.Memo(fresh=60, size=2)
        first, again = await asyncio.gather(memo.get("a", build), memo.get("a", build))
        clock[0] = 59
        kept = await memo.get("a", build)
        renewed = await memo.get("a", build, renew=True)
        clock[0] = 200
        stale = await memo.get("a", build)
        memo.drop("a")
        dropped = await memo.get("a", build)
        await memo.get("b", build)
        await memo.get("c", build)
        return first, again, kept, renewed, stale, dropped, list(memo._values)

    first, again, kept, renewed, stale, dropped, keys = asyncio.run(scenario())
    assert (first, again, kept, renewed, stale, dropped) == (1, 1, 1, 2, 3, 4)
    assert keys == ["b", "c"]


def test_saved_searches_are_kept_per_user_within_bounds(monkeypatch):
    from data_explorer_app import search

    clock = [0.0]
    monkeypatch.setattr(search.time, "monotonic", lambda: clock[0])
    searches = search.Searches(size=2, idle=100)

    def put(user, view):
        saved = searches.put((user, view), search.Saved(user, None))
        saved.used_at = clock[0]
        return saved

    put("a", 1)
    token = searches.token("a", ("a", 1))
    other = searches.token("a", ("a", 1))
    assert other != token
    assert searches.by_token("a", token) is searches.get(("a", 1))
    assert searches.by_token("a", other) is searches.get(("a", 1))
    assert searches.by_token("b", token) is None
    searches.token("a", ("a", 1))
    assert searches.by_token("a", token) is None
    assert searches.by_token("a", other) is searches.get(("a", 1))
    put("b", 1)
    put("b", 2)
    assert searches.get(("a", 1)) is None and searches.by_token("a", token) is None
    clock[0] = 150
    assert searches.get(("b", 1)) is None
    put("c", 1)
    searches.drop_user("c")
    assert searches.get(("c", 1)) is None


def test_an_xnat_answer_over_the_size_cap_is_refused(monkeypatch):
    import asyncio

    import httpx

    def handler(request):
        return httpx.Response(200, content=b'{"ResultSet": {}}' + b" " * MIB)

    monkeypatch.setattr(
        xnat,
        "_client",
        lambda settings, token, timeout: httpx.AsyncClient(
            base_url="http://xnat", transport=httpx.MockTransport(handler)
        ),
    )
    with pytest.raises(HTTPException) as caught:
        asyncio.run(xnat.search(Settings(max_json_bytes=MIB), "t", "<x/>", {}))
    assert caught.value.status_code == 502
    assert caught.value.detail == "The XNAT response is too large."


def test_rest_sessions_fall_back_to_fewer_columns_only_when_xnat_refuses_them(
    monkeypatch,
):
    import asyncio

    from data_explorer_app import search, views

    asked = []

    async def json_get(settings, token, path, params):
        asked.append(params["columns"])
        if "modality" in params["columns"]:
            raise HTTPException(502, "XNAT answered 400.")
        return {
            "ResultSet": {
                "Result": [
                    {
                        "ID": "E1",
                        "label": "S1",
                        "project": "P1",
                        "xsiType": "xnat:ctSessionData",
                    },
                    {
                        "ID": "A1",
                        "label": "QC",
                        "project": "P1",
                        "xsiType": "xnat:qcAssessmentData",
                    },
                ]
            }
        }

    monkeypatch.setattr(xnat, "json_get", json_get)
    viewer = search.Viewer(Settings(), "u", "t", (), ("P1",))
    found = asyncio.run(views._experiments(viewer, "/data/experiments", {}))
    assert asked == [
        views.REST_COLUMNS + views.EXTRA_COLUMNS,
        views.REST_COLUMNS,
    ]
    assert [(s["id"], s["modality"]) for s in found] == [("E1", "CT")]


def run_download(monkeypatch, path, params=None, upstream=None):
    import asyncio

    import httpx

    seen = {}

    def handler(request):
        seen["url"] = str(request.url)
        return upstream or httpx.Response(
            200, content=b"PK..", headers={"content-length": "4"}
        )

    def fake_client(settings, token, timeout):
        return httpx.AsyncClient(
            base_url="http://xnat", transport=httpx.MockTransport(handler)
        )

    monkeypatch.setattr(xnat, "_client", fake_client)

    async def scenario():
        response = await xnat.download(Settings(), "t", path, params or {})
        body = b"".join([chunk async for chunk in response.body_iterator])
        return response, body

    response, body = asyncio.run(scenario())
    return response, body, seen.get("url")


def test_download_streams_an_attachment(monkeypatch):
    response, body, url = run_download(
        monkeypatch,
        "/data/experiments/E1/scans/AXIAL CHEST,2/resources/DICOM/files",
        {"format": "zip"},
    )
    assert (
        url
        == "http://xnat/data/experiments/E1/scans/AXIAL%20CHEST,2/resources/DICOM/files?format=zip"
    )
    assert response.media_type == "application/zip"
    assert response.headers["content-disposition"] == (
        "attachment; filename*=UTF-8''E1_AXIAL_CHEST_2_DICOM.zip"
    )
    assert response.headers["content-security-policy"] == "sandbox"
    assert body == b"PK.."

    response, _, url = run_download(
        monkeypatch, "/data/experiments/E1/scans/2/resources/123/files/sub/IM 1.dcm"
    )
    assert (
        url
        == "http://xnat/data/experiments/E1/scans/2/resources/123/files/sub/IM%201.dcm"
    )
    assert response.media_type == "application/octet-stream"


@pytest.mark.parametrize(
    ("path", "params", "status"),
    [
        (
            "/data/experiments/E1/scans/2/resources/DICOM/files/../../../../../xapi/users",
            {},
            404,
        ),
        ("/data/experiments/E1/scans/../resources/DICOM/files", {}, 404),
        ("/data/projects/P/resources/R/files", {}, 404),
        ("/data/experiments/E1/resources/R/files", {"format": "html"}, 400),
        ("/data/experiments/E1/resources/R/files", {"locator": "absolutePath"}, 400),
    ],
)
def test_download_refuses(monkeypatch, path, params, status):
    with pytest.raises(HTTPException) as exc:
        run_download(monkeypatch, path, params)
    assert exc.value.status_code == status


def test_download_maps_upstream_errors(monkeypatch):
    import httpx

    with pytest.raises(HTTPException) as exc:
        run_download(
            monkeypatch,
            "/data/experiments/E1/resources/R/files",
            upstream=httpx.Response(403, content=b"denied"),
        )
    assert exc.value.status_code == 403


def test_interpreted_filters_keep_only_known_values():
    from data_explorer_app import llm

    vocab = llm.vocabulary([{"id": "P1", "name": "Pulmonary"}], {"CT", ""})
    assert vocab == {
        "projects": [("P1", "Pulmonary")],
        "modalities": ["CT"],
        "years": None,
    }
    months = [{"id": m, "name": m, "inactive": True} for m in ("202609", "202610")]
    folded = llm.vocabulary([*months, {"id": "P1", "name": "Pulmonary"}], ["CT"])
    assert folded["projects"] == [
        ("P1", "Pulmonary"),
        ("~inactive", "Inactive projects"),
    ]
    assert "P1: Pulmonary" in llm.prompt(
        vocab, __import__("datetime").date(2026, 11, 18)
    )
    cleaned = llm.clean(
        {
            "projects": ["P1", "SECRET"],
            "roles": ["owner", "admin"],
            "modalities": ["CT", "XX"],
            "types": ["CT CHEST"],
            "year_from": 2023,
            "year_to": 99999,
            "added_within_days": 0,
            "accession": "maybe",
            "scan_terms": ["Chest", "x'; DROP", "a" * 80],
            "unmapped": ["with contrast\n"],
        },
        vocab,
    )
    assert cleaned == {
        "projects": ["P1"],
        "roles": ["owner"],
        "modalities": ["CT"],
        "yearFrom": 2023,
        "yearTo": None,
        "addedWithinDays": None,
        "accession": None,
        "scanTerms": ["chest"],
        "unmapped": ["with contrast"],
    }


def test_the_xnat_proxy_takes_no_scan_type_filter():
    # XNAT's REST scan-type filter reads every session's scans: tens of seconds at scale.
    for value in ("*t1 post*", "*a,b*"):
        with pytest.raises(HTTPException):
            xnat.check_request(
                "/data/experiments", {"xnat:imageSessionData/scans/scan/type": value}
            )


def test_launch_needs_same_origin_json(client):
    url = "/api/process/launch"
    body = {"wrapperId": 4, "root": "session", "sessions": ["E1"]}
    assert client.post(url, json=body).status_code == 405
    evil = {"origin": "https://evil.example"}
    assert client.post(url, json=body, headers=evil).status_code == 405
    assert (
        client.post(
            url,
            content="wrapperId=4",
            headers={
                "origin": "https://data-explorer.localtest.me:9443",
                "content-type": "application/x-www-form-urlencoded",
            },
        ).status_code
        == 405
    )
    same = client.post(
        url, json=body, headers={"origin": "https://data-explorer.localtest.me:9443"}
    )
    assert same.status_code == 440


def run_launch(monkeypatch, settings, sessions, project_of):
    import asyncio

    from data_explorer_app import process

    calls = []

    async def fake_post(settings, token, path, body):
        calls.append((path, body))
        return {
            "successes": [{}] * len(__import__("json").loads(body["session"])),
            "failures": [],
        }

    monkeypatch.setattr(xnat, "post_json", fake_post)
    result = asyncio.run(
        process.launch(
            settings, "t", 4, "session", [(s, None) for s in sessions], project_of
        )
    )
    return result, calls


def test_launch_is_off_unless_allowed(monkeypatch):
    with pytest.raises(HTTPException) as exc:
        run_launch(monkeypatch, Settings(), ["E1"], {"E1": "P1"})
    assert exc.value.status_code == 403


def test_launch_groups_by_the_users_own_projects(monkeypatch):
    result, calls = run_launch(
        monkeypatch,
        Settings(allow_launch=True),
        ["E1", "E2", "E3", "E1"],
        {"E1": "P1", "E2": "P2", "E3": "P1"},
    )
    assert result == {"launched": 3, "failed": 0, "messages": [], "sessions": []}
    assert calls == [
        (
            "/xapi/projects/P1/wrappers/4/root/session/bulklaunch",
            {"session": '["/archive/experiments/E1", "/archive/experiments/E3"]'},
        ),
        (
            "/xapi/projects/P2/wrappers/4/root/session/bulklaunch",
            {"session": '["/archive/experiments/E2"]'},
        ),
    ]
    with pytest.raises(HTTPException) as exc:
        run_launch(monkeypatch, Settings(allow_launch=True), ["E9"], {"E1": "P1"})
    assert exc.value.status_code == 404


def test_the_page_shows_downloads_unless_the_site_hides_them(monkeypatch):
    from data_explorer_app.auth import User, get_user

    def me():
        app = create_app(Settings(session_secret="x" * 32))
        app.dependency_overrides[get_user] = lambda: User(username="jsmith", token="t")
        return TestClient(app).get("/api/me").json()

    assert me()["showDownloads"] is True
    monkeypatch.setenv("DATA_EXPLORER_SHOW_DOWNLOADS", "false")
    assert me()["showDownloads"] is False


def test_subjects_in_inactive_projects_merge_only_when_the_site_says_so(monkeypatch):
    from data_explorer_app.auth import User, get_user

    def me():
        app = create_app(Settings(session_secret="x" * 32))
        app.dependency_overrides[get_user] = lambda: User(username="jsmith", token="t")
        return TestClient(app).get("/api/me").json()

    assert me()["mergeInactiveSubjects"] is False
    monkeypatch.setenv("DATA_EXPLORER_MERGE_INACTIVE_SUBJECTS", "true")
    assert me()["mergeInactiveSubjects"] is True


def test_runs_keep_who_launched_them_the_session_and_status(monkeypatch):
    import asyncio

    from data_explorer_app import process

    async def fake_fetch(settings, token, path, query, limit):
        assert path == "/xapi/projects/P1/containers"
        run = (
            b'{"id": %d, "user-id": "%s", "wrapper-id": 4, "status": "Complete",'
            b' "status-time": 1700000000000, "env": {"XNAT_PASS": "secret"}, "inputs":'
            b' [{"type": "wrapper-external", "name": "session",'
            b' "value": "/archive/experiments/E1"}]}'
        )
        return b"[" + run % (7, b"jsmith") + b"," + run % (8, b"alice") + b"]", (
            "application/json"
        )

    monkeypatch.setattr(xnat, "fetch", fake_fetch)
    assert asyncio.run(process.runs(Settings(), "t", "P1")) == [
        {
            "id": n,
            "session": "E1",
            "scan": None,
            "wrapperId": 4,
            "commandId": None,
            "root": "session",
            "image": "",
            "status": "Complete",
            "at": 1700000000000,
            "launched": None,
            "user": user,
            "backend": "",
        }
        for n, user in ((7, "jsmith"), (8, "alice"))
    ]


def test_worklist_writes_need_same_origin(client):
    same = {"origin": "https://data-explorer.localtest.me:9443"}
    assert client.post("/api/worklists", json={}).status_code == 405
    assert (
        client.patch(
            "/api/worklists/x", json={}, headers={"origin": "https://evil.example"}
        ).status_code
        == 405
    )
    assert (
        client.post(
            "/api/worklists",
            content="name=x",
            headers={**same, "content-type": "application/x-www-form-urlencoded"},
        ).status_code
        == 405
    )
    assert client.delete("/api/worklists/x", headers=same).status_code == 440
    assert (
        client.put("/api/worklists/x/items/E1", json={}, headers=same).status_code
        == 440
    )
    assert client.delete("/api/xnat/data/projects", headers=same).status_code == 405


def test_openai_style_model_gets_a_json_schema_and_the_key(monkeypatch):
    import asyncio
    import json

    import httpx
    from data_explorer_app import llm

    seen = {}

    def handler(request):
        seen["url"], seen["auth"] = str(request.url), request.headers.get(
            "authorization"
        )
        seen["body"] = json.loads(request.content)
        answer = {"projects": ["P1"], "modalities": ["CT"], "year_from": 2024}
        return httpx.Response(
            200, json={"choices": [{"message": {"content": json.dumps(answer)}}]}
        )

    real = httpx.AsyncClient
    monkeypatch.setattr(
        llm.httpx,
        "AsyncClient",
        lambda **kw: real(transport=httpx.MockTransport(handler)),
    )
    settings = Settings(
        llm_url="http://litellm:4000/v1",
        llm_model="claude-haiku-4-5",
        llm_api="openai",
        llm_api_key="k",
    )
    vocab = {
        "projects": [("P1", "Pulmonary")],
        "modalities": ["CT"],
        "years": (2024, 2024),
    }
    result = asyncio.run(llm.interpret(settings, "chest CT in 2024", vocab))
    assert seen["url"] == "http://litellm:4000/v1/chat/completions"
    assert seen["auth"] == "Bearer k"
    assert seen["body"]["response_format"]["type"] == "json_schema"
    assert (
        result["filter"]["projects"] == ["P1"] and result["filter"]["yearFrom"] == 2024
    )


def test_csp_lets_the_page_frame_xnat_and_its_keycloak_sign_in_only(client):
    csp = client.get("/healthz").headers["content-security-policy"]
    assert (
        "frame-src https://xnat.localtest.me:9443 https://keycloak.localtest.me:9443;"
        in csp
    )
    assert "frame-ancestors https://demo.example.org" in csp
    from data_explorer_app.app import content_security_policy

    same = Settings(
        xnat_url="https://scout.example.org",
        oidc_issuer="https://scout.example.org/realms/s",
    )
    assert "frame-src https://scout.example.org;" in content_security_policy(same)


def test_prepare_names_sessions_from_the_users_index(monkeypatch):
    import asyncio

    from data_explorer_app import downloads

    sent = {}

    async def fake_post(settings, token, path, body):
        sent["path"], sent["body"] = path, body
        return {"id": "jsmith-20261120_101010123", "size": "4096"}

    monkeypatch.setattr(xnat, "post_json", fake_post)
    index = {"E1": ("P1", "S1", "S1_CT_1", "E1"), "E2": ("P2", "S2", "S2_MR", "E2")}
    body = {
        "sessions": ["E1", "E2", "E1"],
        "scanTypes": ["CT CHEST"],
        "formats": ["DICOM"],
        "layout": "project",
        "simplified": True,
    }
    plan = downloads.check(body, index)
    assert plan["sessions"] == ["E1", "E2"] and plan["layout"] == "project"
    result = asyncio.run(downloads.prepare(Settings(), "t", plan, index))
    assert result == {"id": "jsmith-20261120_101010123", "size": 4096}
    assert sent["path"] == "/xapi/archive/downloadwithsize"
    assert sent["body"] == {
        "projectIds": ["P1", "P2"],
        "sessions": ["P1:S1:S1_CT_1:E1", "P2:S2:S2_MR:E2"],
        "scan_types": ["CT CHEST"],
        "scan_formats": ["DICOM"],
        "options": ["projectIncludedInPath", "subjectIncludedInPath", "simplified"],
    }
    for bad, status in (
        ({**body, "sessions": ["E9"]}, 404),
        ({**body, "formats": []}, 400),
        ({**body, "formats": ["../x"]}, 400),
        ({**body, "sessions": []}, 400),
    ):
        with pytest.raises(HTTPException) as exc:
            downloads.check(bad, index)
        assert exc.value.status_code == status


def test_archive_streams_one_zip_with_a_safe_name(monkeypatch):
    import asyncio

    from data_explorer_app import downloads

    seen = {}

    async def fake_stream(settings, token, url, name):
        seen["url"], seen["name"] = url, name
        return "streamed"

    monkeypatch.setattr(xnat, "stream_zip", fake_stream)
    assert (
        asyncio.run(downloads.archive(Settings(), "t", "jsmith-1", "a b.zip"))
        == "streamed"
    )
    assert seen == {"url": "/xapi/archive/download/jsmith-1/zip", "name": "a b.zip"}
    with pytest.raises(HTTPException) as exc:
        asyncio.run(downloads.archive(Settings(), "t", "../etc", "x.zip"))
    assert exc.value.status_code == 404


def test_prepare_needs_same_origin_json(client):
    url = "/api/archive/prepare"
    assert client.post(url, json={}).status_code == 405
    assert (
        client.post(
            url, json={}, headers={"origin": "https://data-explorer.localtest.me:9443"}
        ).status_code
        == 440
    )


@pytest.mark.parametrize(
    "path",
    [
        "/downloads/650ceba8-4545-4713-a8a8-ae607ded38a0",
        "/p/PULM",
        "/w/abc/e/E1",
        "/find",
    ],
)
def test_app_routes_serve_the_page(client, path):
    response = client.get(path)
    assert response.status_code == 200 and response.text == "<p>Data Explorer</p>"


def test_missing_files_stay_missing(client):
    assert client.get("/nope.js").status_code == 404


def test_hashed_bundles_cache_and_the_page_does_not(client, tmp_path):
    (tmp_path / "assets").mkdir()
    (tmp_path / "assets" / "index-abc123.js").write_text("export {};")
    bundle = client.get("/assets/index-abc123.js")
    assert bundle.headers["cache-control"] == "public, max-age=31536000, immutable"
    assert client.get("/p/PULM").headers["cache-control"] == "no-cache"
    assert client.get("/").headers["cache-control"] == "no-cache"


def test_download_progress_needs_same_origin(client):
    same = {"origin": "https://data-explorer.localtest.me:9443"}
    assert client.patch("/api/downloads/x", json={}).status_code == 405
    assert client.patch("/api/downloads/x", json={}, headers=same).status_code == 440
    assert client.post("/api/archive/size", json={}, headers=same).status_code == 440
    assert client.put("/api/downloads/x", json={}, headers=same).status_code == 405


def fake_xnat(monkeypatch, routes):
    import httpx

    calls = []

    def handler(request):
        calls.append(f"{request.method} {request.url.path}")
        status, body = routes[f"{request.method} {request.url.path}"]
        return httpx.Response(status, json=body)

    def fake_client(settings, token, timeout):
        return httpx.AsyncClient(
            base_url="http://xnat", transport=httpx.MockTransport(handler)
        )

    monkeypatch.setattr(xnat, "_client", fake_client)
    return calls


def test_the_viewer_gets_its_session_description_written_first(monkeypatch):
    import asyncio

    base = "/xapi/viewer/projects/P1/experiments/E1"
    calls = fake_xnat(
        monkeypatch,
        {
            f"GET {base}/exists": (404, None),
            f"POST {base}": (201, None),
            f"GET {base}": (
                200,
                {"studies": [{"series": [{"instances": [{"url": "x"}]}]}]},
            ),
        },
    )
    assert asyncio.run(xnat.prepare_viewer(Settings(), "t", "P1", "E1")) == {
        "viewable": True
    }
    assert calls == [f"GET {base}/exists", f"POST {base}", f"GET {base}"]


def test_the_viewer_uses_dicomweb_when_xnat_says_so(monkeypatch):
    import asyncio

    base = "/projects/P1/experiments/E1"
    calls = fake_xnat(
        monkeypatch,
        {
            f"GET /xapi/viewer{base}/exists": (200, None),
            f"GET /xapi/viewer{base}": (200, {"isDicomWeb": True, "studies": []}),
            f"GET /xapi/viewerDicomweb{base}/exists": (404, None),
            f"POST /xapi/viewerDicomweb{base}": (200, None),
        },
    )
    assert asyncio.run(xnat.prepare_viewer(Settings(), "t", "P1", "E1")) == {
        "viewable": True
    }
    assert calls[-1] == f"POST /xapi/viewerDicomweb{base}"


def only_these_sessions(monkeypatch, readable: dict[str, str]) -> list[list[str]]:
    """The signed-in user can read exactly these sessions ({id: project}); returns the ID
    lists each lookup asked XNAT about."""
    from data_explorer_app import projects, search

    asked = []

    async def listed(settings, token):
        return [
            {"id": p, "name": p, "role": "owner"}
            for p in sorted(set(readable.values()))
        ]

    async def types(settings, token):
        return ["xnat:ctSessionData"]

    async def lookup(viewer, ids):
        ids = search.session_ids(ids)
        asked.append(ids)
        return [
            {
                "id": i,
                "label": f"{i}_CT",
                "project": readable[i],
                "subjectId": f"S{i}",
                "subjectLabel": f"SUBJ_{i}",
                "date": "2020-01-01",
                "modality": "CT",
                "accession": f"A{i}",
                "type": "",
                "inserted": "",
                "xsiType": "xnat:ctSessionData",
            }
            for i in ids
            if i in readable
        ]

    monkeypatch.setattr(projects, "projects", listed)
    monkeypatch.setattr(search, "session_types", types)
    monkeypatch.setattr(search, "lookup", lookup)
    return asked


def as_jsmith():
    from data_explorer_app.auth import User, get_user

    app = create_app(Settings(session_secret="x" * 32, allow_launch=True))
    app.dependency_overrides[get_user] = lambda: User(username="jsmith", token="t")
    client = signed_in(app, TestClient(app))
    client.headers.update({"origin": "https://data-explorer.localtest.me:9443"})
    return client


def test_downloads_name_sessions_from_a_lookup_of_only_those_asked(monkeypatch):
    asked = only_these_sessions(monkeypatch, {"E1": "P1", "E2": "P2"})
    sent = []

    async def fake_post(settings, token, path, body):
        sent.append(body)
        return {"id": "jsmith-1", "size": 10}

    monkeypatch.setattr(xnat, "post_json", fake_post)
    client = as_jsmith()
    body = {"sessions": ["E1", "E2"], "scanTypes": ["CT"], "formats": ["DICOM"]}
    assert client.post("/api/archive/size", json=body).json() == {"size": 10}
    assert sent[0]["sessions"] == ["P1:SUBJ_E1:E1_CT:E1", "P2:SUBJ_E2:E2_CT:E2"]
    assert asked == [["E1", "E2"]]
    for path in ("/api/archive/size", "/api/archive/prepare"):
        refused = client.post(path, json={**body, "sessions": ["E1", "E3"]})
        assert refused.status_code == 404
    assert (
        client.post("/api/archive/size", json={**body, "sessions": "E1"}).status_code
        == 400
    )


def test_the_viewer_and_a_launch_are_only_for_sessions_the_user_can_read(monkeypatch):
    only_these_sessions(monkeypatch, {"E1": "P1", "E2": "P2"})
    readied, launched = [], []

    async def prepare_viewer(settings, token, project, session):
        readied.append((project, session))
        return {"viewable": True}

    async def fake_post(settings, token, path, body):
        launched.append(path)
        return {"successes": [{}], "failures": []}

    monkeypatch.setattr(xnat, "prepare_viewer", prepare_viewer)
    monkeypatch.setattr(xnat, "post_json", fake_post)
    client = as_jsmith()
    assert client.post("/api/viewer/E2", json={}).json() == {"viewable": True}
    assert client.post("/api/viewer/E9", json={}).status_code == 404
    assert client.post("/api/viewer/E1'x", json={}).status_code == 404
    assert readied == [("P2", "E2")]
    body = {"wrapperId": 4, "root": "session", "sessions": ["E1", "E2"]}
    assert client.post("/api/process/launch", json=body).json()["launched"] == 2
    assert sorted(launched) == [
        "/xapi/projects/P1/wrappers/4/root/session/bulklaunch",
        "/xapi/projects/P2/wrappers/4/root/session/bulklaunch",
    ]
    refused = client.post(
        "/api/process/launch", json={**body, "sessions": ["E1", "E9"]}
    )
    assert refused.status_code == 404


def test_scan_quality_is_written_to_xnat_as_the_user(monkeypatch):
    from data_explorer_app.auth import User, get_user

    only_these_sessions(monkeypatch, {"E1": "P1"})

    async def rows(settings, token, path, params):
        assert path == "/data/experiments/E1/scans"
        return [{"ID": "2", "xsiType": "xnat:ctScanData"}]

    sent = {}

    async def put_fields(settings, token, path, fields):
        sent.update(path=path, fields=fields, token=token)

    monkeypatch.setattr(xnat, "rows", rows)
    monkeypatch.setattr(xnat, "put_fields", put_fields)
    app = create_app(Settings(session_secret="x" * 32))
    app.dependency_overrides[get_user] = lambda: User(username="jsmith", token="t")
    client = signed_in(app, TestClient(app))
    same = {"origin": "https://data-explorer.localtest.me:9443"}
    url = "/api/scans/E1/2/quality"
    assert client.put(url, json={"quality": "usable"}, headers=same).json() == {
        "quality": "usable"
    }
    assert sent == {
        "path": "/data/experiments/E1/scans/2",
        "fields": {"xsiType": "xnat:ctScanData", "xnat:ctScanData/quality": "usable"},
        "token": "t",
    }
    assert client.put(url, json={"quality": "great"}, headers=same).status_code == 400
    assert (
        client.put(
            "/api/scans/E9/2/quality", json={"quality": "usable"}, headers=same
        ).status_code
        == 404
    )
    assert (
        client.put(
            "/api/scans/E1/7/quality", json={"quality": "usable"}, headers=same
        ).status_code
        == 404
    )
    assert client.put(url, json={"quality": "usable"}).status_code == 405
    assert client.post(url, json={"quality": "usable"}, headers=same).status_code == 405
    assert client.post("/api/viewer/E1", json={}).status_code == 405


def test_incoming_sessions_are_archived_and_deleted_in_xnat_as_the_user(monkeypatch):
    import httpx
    from data_explorer_app.auth import User, get_user

    calls = []

    def handler(request):
        calls.append((request.method, request.url.path, dict(request.url.params)))
        if request.url.params.get("src", "").endswith("/BAD"):
            return httpx.Response(409, text="conflict")
        return httpx.Response(200, text="/data/experiments/E1\r\n")

    def fake_client(settings, token, timeout):
        assert token == "t"
        return httpx.AsyncClient(
            base_url="http://xnat", transport=httpx.MockTransport(handler)
        )

    monkeypatch.setattr(xnat, "_client", fake_client)
    app = create_app(Settings(session_secret="x" * 32))
    app.dependency_overrides[get_user] = lambda: User(username="jsmith", token="t")
    client = signed_in(app, TestClient(app))
    same = {"origin": "https://data-explorer.localtest.me:9443"}
    base = "/api/incoming/P1/20260101_101010123/S1_MR"
    assert client.post(base + "/archive", json={}, headers=same).status_code == 200
    assert client.post(
        base + "/archive", json={"merge": True, "subject": "S1"}, headers=same
    ).json()
    assert client.delete(base, headers=same).status_code == 200
    src = "/prearchive/projects/P1/20260101_101010123/S1_MR"
    assert calls == [
        ("POST", "/data/services/archive", {"src": src}),
        (
            "POST",
            "/data/services/archive",
            {
                "src": src,
                "overwrite": "append",
                "dest": "/archive/projects/P1/subjects/S1",
            },
        ),
        ("DELETE", "/data" + src, {}),
    ]
    bad = "/api/incoming/P1/20260101_101010123/BAD/archive"
    assert client.post(bad, json={}, headers=same).status_code == 409
    assert (
        client.post(
            base + "/archive", json={"subject": "../x"}, headers=same
        ).status_code
        == 400
    )
    assert (
        client.post(
            "/api/incoming/P1/now/S1_MR/archive", json={}, headers=same
        ).status_code
        == 404
    )
    assert client.post(base + "/archive", json={}).status_code == 405
    assert client.delete(base).status_code == 405


def test_trino_token_is_exchanged_once_per_access_token():
    import asyncio
    import base64
    from urllib.parse import parse_qs

    import httpx
    from data_explorer_app.oidc import OidcClient

    seen = []

    def keycloak(request):
        form = {k: v[0] for k, v in parse_qs(request.content.decode()).items()}
        seen.append((request.headers["authorization"], form))
        if form["subject_token"] == "revoked":
            return httpx.Response(400, json={"error": "invalid_request"})
        return httpx.Response(
            200, json={"access_token": "for-trino", "expires_in": 300}
        )

    oidc = OidcClient(
        Settings(client_secret="x" * 32), None, httpx.MockTransport(keycloak)
    )

    async def scenario():
        first = await oidc.exchange_for("user", "trino-audience", "refused")
        again = await oidc.exchange_for("user", "trino-audience", "refused")
        with pytest.raises(HTTPException) as exc:
            await oidc.exchange_for("revoked", "trino-audience", "refused")
        return first, again, exc.value

    first, again, refused = asyncio.run(scenario())
    assert first == again == "for-trino"
    assert (refused.status_code, refused.detail) == (502, "refused")
    assert len(seen) == 2
    auth, form = seen[0]
    assert auth == "Basic " + base64.b64encode(b"data-explorer:" + b"x" * 32).decode()
    assert form == {
        "grant_type": "urn:ietf:params:oauth:grant-type:token-exchange",
        "subject_token": "user",
        "subject_token_type": "urn:ietf:params:oauth:token-type:access_token",
        "scope": "trino-audience",
    }
