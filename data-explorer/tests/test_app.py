import json

import pytest
from data_explorer_app import xnat
from data_explorer_app.app import create_app
from data_explorer_app.settings import MIB, Settings
from fakexnat import FakeXnat, Session, install, mock_xnat
from fakexnat import User as XnatUser
from fastapi import HTTPException
from fastapi.testclient import TestClient


@pytest.fixture
def fake(monkeypatch):
    """XNAT where `t` owns P1 and P2, jsmith owns P1 and member P2, and cara collaborates on P1,
    with E1 in P1 and E2 in P2, offering the debug-session command."""
    fake = install(
        monkeypatch,
        FakeXnat(
            [
                Session("E1", "xnat:ctSessionData", "P1", "S1_CT_1", "S1", "S1"),
                Session("E2", "xnat:mrSessionData", "P2", "S2_MR", "S2", "S2"),
            ],
            {
                "t": XnatUser(
                    readable={"P1", "P2"}, roles={"P1": "Owners", "P2": "Owners"}
                ),
                "jsmith": XnatUser(
                    readable={"P1", "P2"}, roles={"P1": "Owners", "P2": "Members"}
                ),
                "cara": XnatUser(readable={"P1"}, roles={"P1": "Collaborators"}),
            },
        ),
    )
    fake.offer(4, "debug-session")
    return fake


def launches(fake) -> list[tuple[str, dict]]:
    return [
        (c[1], json.loads(c[3])) for c in fake.calls if c[1].endswith("/bulklaunch")
    ]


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
        "/data/projects/201601/users",
        "/data/experiments/XNAT_E00001/scans",
        "/data/experiments/XNAT_E00001/scans/2/resources",
        "/data/prearchive/projects",
        "/xapi/experiments/XNAT_E00001/scan/2/thumbnail",
        "/data/experiments/XNAT_E00001/scans/AXIAL CHEST,2/resources",
        "/data/experiments/XNAT_E00001/scans/2/resources/DICOM/files",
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
        "/xapi/experiments/E/scan/1/snapshot/4X4",
        "/data/experiments/E/scans/1/resources/DICOM/files/1.dcm",
        "/data/projects/P1/subjects",
        "/data/projects/P1/subjects/S1/experiments",
        "/data/experiments",
        "/data/projects/P 1/users",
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
        xnat.check_request("/data/experiments/E1/scans", {"columns": "ID\nX"})
    with pytest.raises(HTTPException):
        xnat.check_request("/data/projects", {"owner": "true"})
    assert xnat.check_request(
        "/data/projects", {"accessible": "true", "format": "xml"}
    ) == {
        "accessible": "true",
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
    assert client.get("/api/sessions/E1/scans/2/thumbnail").status_code == 440
    assert client.post("/api/sessions/E1/scans/2/thumbnail").status_code == 405
    assert (
        client.put("/api/projects/P1/members/bob", json={"role": "owner"}).status_code
        == 405
    )
    assert client.delete("/api/projects/P1/members/bob").status_code == 405
    assert client.get("/api/nope").status_code == 404


def test_health(client):
    assert client.get("/healthz").json() == {"status": "ok"}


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

    groups = []

    def handler(request):
        import httpx

        params = dict(request.url.params)
        if request.url.path == "/xapi/access/projects":
            return httpx.Response(200, json=[{"group_id": g} for g in groups])
        assert request.url.path == "/data/projects"
        params.pop("format", None)
        if "columns" in params:
            assert "xnat:projectData/active" in params["columns"].split(",")
        if "permissions" in params:
            assert params == {"permissions": "read", "dataType": "xnat:subjectData"}
        rows = listings[tuple(params)]
        return httpx.Response(200, json={"ResultSet": {"Result": rows}})

    mock_xnat(monkeypatch, handler)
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

    def by_token(user, token):
        found = searches.find_token(user, token)
        return found[0] if found else None

    put("a", 1)
    token = searches.token("a", ("a", 1))
    other = searches.token("a", ("a", 1))
    assert other != token
    assert by_token("a", token) is searches.get(("a", 1))
    assert by_token("a", other) is searches.get(("a", 1))
    assert by_token("b", token) is None
    searches.token("a", ("a", 1))
    assert by_token("a", token) is None
    assert by_token("a", other) is searches.get(("a", 1))
    put("b", 1)
    put("b", 2)
    assert searches.get(("a", 1)) is None and by_token("a", token) is None
    clock[0] = 150
    assert searches.get(("b", 1)) is None
    put("c", 1)
    searches.drop_user("c")
    assert searches.get(("c", 1)) is None


@pytest.mark.parametrize(
    "call",
    [
        lambda s: xnat.search(s, "t", "<x/>", {}),
        lambda s: xnat.post_json(s, "t", "/xapi/archive/downloadwithsize", {}),
    ],
    ids=["search", "post_json"],
)
def test_an_xnat_answer_over_the_size_cap_is_refused(monkeypatch, call):
    import asyncio

    import httpx

    def handler(request):
        return httpx.Response(200, content=b'{"ResultSet": {}}' + b" " * MIB)

    mock_xnat(monkeypatch, handler)
    with pytest.raises(HTTPException) as caught:
        asyncio.run(call(Settings(max_json_bytes=MIB)))
    assert caught.value.status_code == 502
    assert caught.value.detail == "The XNAT response is too large."


WRITES = {
    "post_json": lambda s: xnat.post_json(s, "t", "/xapi/archive/downloadwithsize", {}),
    "put_fields": lambda s: xnat.put_fields(s, "t", "/data/experiments/E1/scans/2", {}),
    "post": lambda s: xnat.post(s, "t", "/xapi/projects/P1/containers/12/kill"),
    "change_member": lambda s: xnat.change_member(
        s, "t", "PUT", "P1", "P1_member", "bob"
    ),
    "archive": lambda s: xnat.archive(s, "t", "P1", "20260101_1", "S1", False, None),
    "delete_incoming": lambda s: xnat.delete_incoming(s, "t", "P1", "20260101_1", "S1"),
}


@pytest.mark.parametrize("write", WRITES.values(), ids=WRITES.keys())
def test_xnat_refusing_a_write_as_a_conflict_is_a_conflict(monkeypatch, write):
    import asyncio

    import httpx

    mock_xnat(monkeypatch, lambda request: httpx.Response(409, text="conflict"))
    with pytest.raises(HTTPException) as caught:
        asyncio.run(write(Settings()))
    assert (caught.value.status_code, caught.value.detail) == (409, xnat.CONFLICT)


@pytest.mark.parametrize("name", WRITES.keys())
def test_only_an_archive_takes_xnats_redirect_as_done(monkeypatch, name):
    import asyncio

    import httpx

    mock_xnat(monkeypatch, lambda request: httpx.Response(303, text="/data/E1"))
    if name == "archive":
        assert asyncio.run(WRITES[name](Settings())) is None
    else:
        with pytest.raises(HTTPException) as caught:
            asyncio.run(WRITES[name](Settings()))
        assert caught.value.status_code == 502


def test_rest_sessions_fall_back_to_fewer_columns_only_when_xnat_refuses_them(
    monkeypatch,
):
    import asyncio

    import httpx
    from data_explorer_app import search, views

    asked = []

    def handler(request):
        columns = request.url.params["columns"]
        asked.append(columns)
        if "modality" in columns:
            return httpx.Response(400, text="Unknown column")
        return httpx.Response(
            200,
            json={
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
            },
        )

    mock_xnat(monkeypatch, handler)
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

    mock_xnat(monkeypatch, handler)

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
        "scanAll": False,
        "unmapped": ["with contrast"],
    }
    both = {"scan_terms": ["T1", "flair"], "scan_all": True}
    assert llm.clean(both, vocab)["scanAll"] is True
    assert llm.clean({**both, "scan_terms": ["t1", "x'"]}, vocab)["scanAll"] is False
    assert llm.clean({**both, "scan_all": "yes"}, vocab)["scanAll"] is False
    assert "scan_all" in llm.schema(vocab)["required"]


def test_xnat_reads_take_no_scan_type_filter():
    # XNAT's REST scan-type filter reads every session's scans: tens of seconds at scale.
    for value in ("*t1 post*", "*a,b*"):
        with pytest.raises(HTTPException):
            xnat.check_request(
                "/data/experiments/E1/scans",
                {"xnat:imageSessionData/scans/scan/type": value},
            )


def test_launch_needs_same_origin_json(client, origin):
    url = "/api/process/launch"
    body = {"wrapperId": 4, "root": "session", "sessions": ["E1"]}
    assert client.post(url, json=body).status_code == 405
    evil = {"origin": "https://evil.example"}
    assert client.post(url, json=body, headers=evil).status_code == 405
    assert (
        client.post(
            url,
            content="wrapperId=4",
            headers={**origin, "content-type": "application/x-www-form-urlencoded"},
        ).status_code
        == 405
    )
    assert client.post(url, json=body, headers=origin).status_code == 440


def run_launch(fake, settings, sessions, project_of, user="t"):
    import asyncio

    from data_explorer_app import process

    result = asyncio.run(
        process.launch(
            settings, user, 4, "session", [(s, None) for s in sessions], project_of
        )
    )
    return result, launches(fake)


def test_launch_is_off_unless_allowed(fake):
    with pytest.raises(HTTPException) as exc:
        run_launch(fake, Settings(), ["E1"], {"E1": "P1"})
    assert exc.value.status_code == 403
    assert fake.calls == []


def test_launch_groups_by_the_users_own_projects(fake):
    result, calls = run_launch(
        fake,
        Settings(allow_launch=True),
        ["E1", "E2", "E3", "E1"],
        {"E1": "P1", "E2": "P2", "E3": "P1"},
    )
    assert result == {
        "launched": 3,
        "failed": 0,
        "messages": [],
        "sessions": ["E1", "E3", "E2"],
        "launchIds": {"E1": "bulk-1", "E3": "bulk-1", "E2": "bulk-2"},
        "refused": {},
        "scans": {},
    }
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
        run_launch(fake, Settings(allow_launch=True), ["E9"], {"E1": "P1"})
    assert exc.value.status_code == 404


def test_a_launch_sends_each_projects_targets_in_one_request(fake):
    sessions = [f"E{n}" for n in range(350)] + ["F1"]
    project_of = {s: "P1" for s in sessions} | {"F1": "P2"}
    result, calls = run_launch(fake, Settings(allow_launch=True), sessions, project_of)
    assert result["launched"] == 351
    assert [len(json.loads(body["session"])) for _, body in calls] == [350, 1]
    assert set(result["launchIds"].values()) == {"bulk-1", "bulk-2"}
    many = [f"E{n}" for n in range(1001)]
    with pytest.raises(HTTPException) as exc:
        run_launch(fake, Settings(allow_launch=True), many, {s: "P1" for s in many})
    assert exc.value.status_code == 400
    assert len(calls) == 2


def test_each_projects_launch_is_told_as_soon_as_xnat_answers(fake):
    import asyncio

    from data_explorer_app import process

    told = []

    class Record:
        async def start(self, projects):
            told.append(("start", projects, len(launches(fake))))

        async def answered(self, project, launch, taken):
            told.append((project, launch, taken, len(launches(fake))))

    fake.users["t"].readable.discard("P3")
    targets = [("E1", None), ("E3", None), ("E2", None), ("E4", None)]
    asyncio.run(
        process.launch(
            Settings(allow_launch=True),
            "t",
            4,
            "session",
            targets,
            {"E1": "P1", "E2": "P2", "E3": "P1", "E4": "P3"},
            record=Record(),
        )
    )
    assert told == [
        ("start", ["P1", "P2", "P3"], 0),
        ("P1", "bulk-1", 2, 1),
        ("P2", "bulk-2", 1, 2),
        ("P3", "", 0, 2),
    ]


def test_a_project_refusing_a_launch_keeps_the_other_projects_runs(fake):
    import asyncio

    from data_explorer_app import process

    fake.users["t"].readable.discard("P2")
    del fake.users["t"].roles["P2"]
    targets = [("E1", None), ("E2", None), ("E3", None)]
    project_of = {"E1": "P1", "E2": "P2", "E3": "P1"}
    result = asyncio.run(
        process.launch(
            Settings(allow_launch=True), "t", 4, "session", targets, project_of
        )
    )
    assert result["launched"] == 2
    assert result["failed"] == 1
    assert result["messages"] == ["P2: XNAT did not allow this request."]
    assert result["launchIds"] == {"E1": "bulk-1", "E3": "bulk-1"}
    assert result["refused"] == {"E2": "P2: XNAT did not allow this request."}
    with pytest.raises(HTTPException) as exc:
        asyncio.run(
            process.launch(
                Settings(allow_launch=True),
                "t",
                4,
                "session",
                [("E2", None)],
                project_of,
            )
        )
    assert exc.value.status_code == 403


@pytest.mark.parametrize(
    "allowed, plugin, job_ids, can",
    [
        (True, True, True, True),
        (True, True, False, False),
        (True, False, True, False),
        (False, True, True, False),
    ],
)
def test_launching_needs_the_plugins_launch_ids(
    fake, signed_in, allowed, plugin, job_ids, can
):
    fake.plugin, fake.job_ids = plugin, job_ids
    client = signed_in(allow_launch=allowed)
    assert client.get("/api/me").json()["canLaunch"] is can
    asked = [c for c in fake.calls if c[1] == "/xapi/workflows"]
    assert len(asked) == (1 if allowed else 0)
    client.get("/api/me")
    assert len([c for c in fake.calls if c[1] == "/xapi/workflows"]) == len(asked)


def test_a_passing_xnat_failure_doesnt_hide_launching(fake, signed_in):
    client = signed_in(allow_launch=True)
    fake.workflows_down = True
    assert client.get("/api/me").json()["canLaunch"] is False
    fake.workflows_down = False
    assert client.get("/api/me").json()["canLaunch"] is True


def test_a_passing_failure_that_names_the_jobid_column_isnt_kept(fake, signed_in):
    client = signed_in(allow_launch=True)
    fake.workflows_down = "Temporary database outage while reading column jobId"
    assert client.get("/api/me").json()["canLaunch"] is False
    fake.workflows_down = False
    assert client.get("/api/me").json()["canLaunch"] is True


@pytest.mark.parametrize(
    "answer, kept",
    [
        ("No column corresponding to jobId", True),
        ("SortOrFilterException: No column corresponding to jobid", True),
        ("SortOrFilterException: Filtering on column jobId is not allowed", True),
        ("Filtering on column wfid is not allowed", False),
        ("No column corresponding to jobIdentity", False),
        ("Column jobId could not be read: connection reset", False),
    ],
)
def test_only_xnats_unknown_jobid_filter_answer_is_kept_as_no(
    fake, signed_in, answer, kept
):
    client = signed_in(allow_launch=True)
    fake.workflows_down = answer
    assert client.get("/api/me").json()["canLaunch"] is False
    fake.workflows_down = False
    assert client.get("/api/me").json()["canLaunch"] is not kept


def test_the_page_shows_downloads_unless_the_site_hides_them(monkeypatch, signed_in):
    assert signed_in().get("/api/me").json()["showDownloads"] is True
    monkeypatch.setenv("DATA_EXPLORER_SHOW_DOWNLOADS", "false")
    assert signed_in().get("/api/me").json()["showDownloads"] is False


def test_subjects_in_inactive_projects_merge_only_when_the_site_says_so(
    monkeypatch, signed_in
):
    assert signed_in().get("/api/me").json()["mergeInactiveSubjects"] is False
    monkeypatch.setenv("DATA_EXPLORER_MERGE_INACTIVE_SUBJECTS", "true")
    assert signed_in().get("/api/me").json()["mergeInactiveSubjects"] is True


def test_runs_keep_who_launched_them_the_session_and_status(fake):
    import asyncio

    from data_explorer_app import process

    fake.containers["P1"] = [
        {
            "id": n,
            "user-id": user,
            "wrapper-id": 4,
            "status": "Complete",
            "status-time": 1700000000000,
            "env": {"XNAT_PASS": "secret"},
            "inputs": [
                {
                    "type": "wrapper-external",
                    "name": "session",
                    "value": "/archive/experiments/E1",
                }
            ],
        }
        for n, user in ((7, "jsmith"), (8, "alice"))
    ]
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
            "phase": "final",
            "outcome": "complete",
            "at": 1700000000000,
            "launched": None,
            "launch": "",
            "workflow": "",
            "user": user,
            "backend": "",
        }
        for n, user in ((7, "jsmith"), (8, "alice"))
    ]
    assert [c[1] for c in fake.calls] == [
        "/xapi/projects/P1/containers",
        "/xapi/workflows",
    ]
    mine = asyncio.run(process.runs(Settings(), "cara", "P1"))
    assert mine == []


def test_worklist_writes_need_same_origin(client, origin):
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
            headers={**origin, "content-type": "application/x-www-form-urlencoded"},
        ).status_code
        == 405
    )
    assert client.delete("/api/worklists/x", headers=origin).status_code == 440
    assert (
        client.put("/api/worklists/x/items/E1", json={}, headers=origin).status_code
        == 440
    )
    assert (
        client.delete("/api/sessions/E1/scans/2/thumbnail", headers=origin).status_code
        == 440
    )


def test_openai_style_model_gets_a_json_schema_and_the_key(monkeypatch):
    import asyncio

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


def test_csp_frames_nothing_and_lets_the_viewer_decode_with_webassembly(client):
    csp = client.get("/healthz").headers["content-security-policy"]
    assert "frame-src 'none';" in csp
    assert "script-src 'self' 'wasm-unsafe-eval';" in csp
    assert "worker-src 'self';" in csp
    assert "unsafe-eval'" not in csp.replace("'wasm-unsafe-eval'", "")
    assert "frame-ancestors https://demo.example.org" in csp
    assert "style-src 'self'; font-src 'self';" in csp
    assert "https:" not in csp.replace("https://demo.example.org", "")


def test_prepare_names_sessions_from_the_users_index(fake):
    import asyncio

    from data_explorer_app import downloads

    fake.files["/data/experiments/E1/scans/1/resources/DICOM/files/1.dcm"] = b"x" * 4096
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
    assert result == {"id": "t-1", "size": 4096}
    assert [c[:2] for c in fake.calls] == [("POST", "/xapi/archive/downloadwithsize")]
    assert fake.catalogs["t-1"][1] == {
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


def test_archive_streams_one_zip_with_a_safe_name(fake):
    import asyncio

    from data_explorer_app import downloads

    fake.catalogs["jsmith-1"] = ("jsmith", {})

    async def fetch(user, catalog, name):
        response = await downloads.archive(Settings(), user, catalog, name)
        return response, b"".join([chunk async for chunk in response.body_iterator])

    response, body = asyncio.run(fetch("jsmith", "jsmith-1", "a b.zip"))
    assert [c[1] for c in fake.calls] == ["/xapi/archive/download/jsmith-1/zip"]
    assert response.headers["content-disposition"] == (
        "attachment; filename*=UTF-8''a_b.zip"
    )
    assert response.media_type == "application/zip" and body == b"PKjsmith-1"
    with pytest.raises(HTTPException) as exc:
        asyncio.run(fetch("t", "jsmith-1", "x.zip"))
    assert exc.value.status_code == 404
    with pytest.raises(HTTPException) as exc:
        asyncio.run(downloads.archive(Settings(), "jsmith", "../etc", "x.zip"))
    assert exc.value.status_code == 404
    assert len(fake.calls) == 2


def test_prepare_needs_same_origin_json(client, origin):
    url = "/api/archive/prepare"
    assert client.post(url, json={}).status_code == 405
    assert client.post(url, json={}, headers=origin).status_code == 440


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


def test_download_progress_needs_same_origin(client, origin):
    assert client.patch("/api/downloads/x", json={}).status_code == 405
    assert client.patch("/api/downloads/x", json={}, headers=origin).status_code == 440
    assert client.post("/api/archive/size", json={}, headers=origin).status_code == 440
    assert client.put("/api/downloads/x", json={}, headers=origin).status_code == 440


def test_downloads_name_sessions_from_a_lookup_of_only_those_asked(
    fake, signed_in, readable
):
    asked = readable({"jsmith": {"E1": "P1", "E2": "P2"}})
    fake.files["/data/experiments/E1/resources/R/files/a"] = b"1234"
    fake.files["/data/experiments/E2/resources/R/files/b"] = b"123456"
    client = signed_in()
    body = {"sessions": ["E1", "E2"], "scanTypes": ["CT"], "formats": ["DICOM"]}
    assert client.post("/api/archive/size", json=body).json() == {"size": 10}
    assert fake.catalogs["jsmith-1"][1]["sessions"] == [
        "P1:SUBJ_E1:E1_CT:E1",
        "P2:SUBJ_E2:E2_CT:E2",
    ]
    assert asked == [["E1", "E2"]]
    for path in ("/api/archive/size", "/api/archive/prepare"):
        refused = client.post(path, json={**body, "sessions": ["E1", "E3"]})
        assert refused.status_code == 404
    assert (
        client.post("/api/archive/size", json={**body, "sessions": "E1"}).status_code
        == 400
    )


def test_a_launch_is_only_for_sessions_the_user_can_read(fake, signed_in, readable):
    readable({"jsmith": {"E1": "P1", "E2": "P2"}})
    client = signed_in(allow_launch=True)
    body = {"wrapperId": 4, "root": "session", "sessions": ["E1", "E2"]}
    assert client.post("/api/process/launch", json=body).json()["launched"] == 2
    assert sorted(path for path, _ in launches(fake)) == [
        "/xapi/projects/P1/wrappers/4/root/session/bulklaunch",
        "/xapi/projects/P2/wrappers/4/root/session/bulklaunch",
    ]
    refused = client.post(
        "/api/process/launch", json={**body, "sessions": ["E1", "E9"]}
    )
    assert refused.status_code == 404


def test_scan_quality_is_written_to_xnat_as_the_user(fake, signed_in, readable):
    readable({"jsmith": {"E1": "P1"}, "cara": {"E1": "P1"}})
    fake.scans["E1"] = [{"ID": "2", "xsiType": "xnat:ctScanData", "quality": ""}]
    client = signed_in()
    url = "/api/scans/E1/2/quality"
    assert client.put(url, json={"quality": "usable"}).json() == {"quality": "usable"}
    [listed, written] = fake.calls
    assert listed[:2] == ("GET", "/data/experiments/E1/scans")
    assert (written[0], written[1], written[2], written[4]) == (
        "PUT",
        "/data/experiments/E1/scans/2",
        {"xsiType": "xnat:ctScanData", "xnat:ctScanData/quality": "usable"},
        "jsmith",
    )
    assert fake.scans["E1"][0]["quality"] == "usable"
    refused = signed_in("cara").put(url, json={"quality": "unusable"})
    assert refused.status_code == 403
    assert fake.scans["E1"][0]["quality"] == "usable"
    assert client.put(url, json={"quality": "great"}).status_code == 400
    assert (
        client.put("/api/scans/E9/2/quality", json={"quality": "usable"}).status_code
        == 404
    )
    assert (
        client.put("/api/scans/E1/7/quality", json={"quality": "usable"}).status_code
        == 404
    )
    assert client.post(url, json={"quality": "usable"}).status_code == 405
    client.headers.pop("origin")
    assert client.put(url, json={"quality": "usable"}).status_code == 405


def test_incoming_sessions_are_archived_and_deleted_in_xnat_as_the_user(
    monkeypatch, signed_in
):
    import httpx

    calls = []

    def handler(request):
        assert request.headers["authorization"] == "Bearer jsmith"
        calls.append((request.method, request.url.path, dict(request.url.params)))
        if request.url.params.get("src", "").endswith("/BAD"):
            return httpx.Response(409, text="conflict")
        return httpx.Response(200, text="/data/experiments/E1\r\n")

    mock_xnat(monkeypatch, handler)
    client = signed_in()
    base = "/api/incoming/P1/20260101_101010123/S1_MR"
    assert client.post(base + "/archive", json={}).status_code == 200
    assert client.post(base + "/archive", json={"merge": True, "subject": "S1"}).json()
    assert client.delete(base).status_code == 200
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
    assert client.post(bad, json={}).status_code == 409
    assert client.post(base + "/archive", json={"subject": "../x"}).status_code == 400
    assert client.post("/api/incoming/P1/now/S1_MR/archive", json={}).status_code == 404
    client.headers.pop("origin")
    assert client.post(base + "/archive", json={}).status_code == 405
    assert client.delete(base).status_code == 405


def test_an_exchanged_token_is_reused_for_its_access_token():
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
        return httpx.Response(200, json={"access_token": "for-xnat", "expires_in": 300})

    oidc = OidcClient(
        Settings(client_secret="x" * 32), None, httpx.MockTransport(keycloak)
    )

    async def scenario():
        first = await oidc.exchange_for("user", "xnat-audience", "refused")
        again = await oidc.exchange_for("user", "xnat-audience", "refused")
        with pytest.raises(HTTPException) as exc:
            await oidc.exchange_for("revoked", "xnat-audience", "refused")
        return first, again, exc.value

    first, again, refused = asyncio.run(scenario())
    assert first == again == "for-xnat"
    assert (refused.status_code, refused.detail) == (502, "refused")
    assert len(seen) == 2
    auth, form = seen[0]
    assert auth == "Basic " + base64.b64encode(b"data-explorer:" + b"x" * 32).decode()
    assert form == {
        "grant_type": "urn:ietf:params:oauth:grant-type:token-exchange",
        "subject_token": "user",
        "subject_token_type": "urn:ietf:params:oauth:token-type:access_token",
        "scope": "xnat-audience",
    }
