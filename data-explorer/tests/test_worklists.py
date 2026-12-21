import asyncio
import os
from contextlib import asynccontextmanager

import psycopg
import pytest
from data_explorer_app import notices
from data_explorer_app.app import create_app
from data_explorer_app.auth import User, get_user
from data_explorer_app.db import MIGRATIONS, UNAVAILABLE, Database
from data_explorer_app.oidc import SESSION_COOKIE
from data_explorer_app.settings import Settings
from data_explorer_app.worklists import Worklists
from fakexnat import FakeXnat, install
from fakexnat import User as XnatUser
from fastapi import HTTPException
from fastapi.testclient import TestClient
from psycopg_pool import PoolTimeout

DATABASE_URL = os.environ.get("DATA_EXPLORER_TEST_DATABASE_URL")
pytestmark = pytest.mark.skipif(
    not DATABASE_URL, reason="DATA_EXPLORER_TEST_DATABASE_URL is not set"
)

ACCESS = {
    "alice": {"E1": "P1", "E2": "P1", "E3": "P2", "E4": "P2"},
    "bob": {"E1": "P1", "E2": "P1", "E4": "P2"},
    "carol": {"E1": "P1", "E2": "P1", "E3": "P2", "E4": "P2"},
}


PROJECT_ROLES = {
    "alice": {"P1": "owner"},
    "bob": {"P1": "member"},
    "carol": {"P1": "none"},
    "dave": {},
    "jane@wustl.edu": {"P1": "none"},
}
# A Keycloak username the openid plugin turns into the XNAT login jane_wustl.edu.
JANE = "jane@wustl.edu"


@pytest.fixture
def xnat_access(readable):
    return readable(ACCESS, PROJECT_ROLES)


def sees(ids):
    async def check(asked):
        return set(asked) & set(ids)

    return check


@pytest.fixture
def db():
    with psycopg.connect(DATABASE_URL, autocommit=True) as conn:
        conn.execute("DROP SCHEMA public CASCADE")
        conn.execute("CREATE SCHEMA public")
    return DATABASE_URL


@pytest.fixture
def settings():
    return {}


@pytest.fixture
def as_user(db, tmp_path, xnat_access, settings, origin):
    (tmp_path / "index.html").write_text("<p>Data Explorer</p>")
    app = create_app(
        Settings(
            client_secret="x" * 32,
            session_secret="s" * 32,
            static_dir=tmp_path,
            database_url=db,
            **settings,
        )
    )
    who = {"name": "alice"}
    app.dependency_overrides[get_user] = lambda: User(
        username=who["name"], token=who["name"]
    )
    with TestClient(app, follow_redirects=False, headers=origin) as client:
        client.cookies.set(SESSION_COOKIE, app.state.cookies.seal({"rt": "r"}))

        def switch(name):
            who["name"] = name
            return client

        yield switch


def make(client, **extra):
    body = {
        "name": "Chest CTs",
        "kind": "qc",
        "ask": "chest CT",
        "items": [{"session": s} for s in ("E1", "E2", "E3", "E4")],
        **extra,
    }
    response = client.post("/api/worklists", json=body)
    assert response.status_code == 200, response.text
    return response.json()["id"]


def test_create_and_read_back(as_user):
    alice = as_user("alice")
    wid = make(alice)
    [summary] = alice.get("/api/worklists").json()["worklists"]
    assert summary["role"] == "owner"
    assert summary["counts"] == {
        "total": 4,
        "todo": 4,
        "done": 0,
        "skipped": 0,
        "mine": 0,
    }
    w = alice.get(f"/api/worklists/{wid}").json()
    assert [i["id"] for i in w["items"]] == ["E1", "E2", "E3", "E4"]
    assert w["members"] == [{"username": "alice", "role": "owner", "name": ""}]
    assert as_user("bob").get(f"/api/worklists/{wid}").status_code == 404
    assert as_user("bob").get("/api/worklists").json()["worklists"] == []


def test_only_sessions_the_creator_can_see(as_user):
    bob = as_user("bob")
    response = bob.post(
        "/api/worklists",
        json={
            "name": "x",
            "kind": "qc",
            "items": [{"session": "E1"}, {"session": "E3"}],
        },
    )
    assert response.status_code == 404


def test_sharing_never_shares_sessions(as_user):
    wid = make(as_user("alice"))
    assert (
        as_user("alice")
        .put(f"/api/worklists/{wid}/members/bob", json={"role": "reader"})
        .status_code
        == 200
    )
    as_user("alice").put(f"/api/worklists/{wid}/items/E3", json={"state": "done"})
    w = as_user("bob").get(f"/api/worklists/{wid}").json()
    assert [i["id"] for i in w["items"]] == ["E1", "E2", "E4"]
    assert w["hidden"] == 1 and w["role"] == "reader"
    assert all(e["session"] != "E3" for e in w["activity"])
    assert (
        as_user("bob")
        .put(f"/api/worklists/{wid}/items/E3", json={"state": "done"})
        .status_code
        == 404
    )


def test_readers_work_items_but_do_not_manage(as_user):
    wid = make(as_user("alice"))
    as_user("alice").put(f"/api/worklists/{wid}/members/bob", json={"role": "reader"})
    bob = as_user("bob")
    assert bob.patch(f"/api/worklists/{wid}", json={"name": "Mine"}).status_code == 403
    assert (
        bob.put(
            f"/api/worklists/{wid}/members/carol", json={"role": "owner"}
        ).status_code
        == 403
    )
    assert bob.delete(f"/api/worklists/{wid}").status_code == 403
    done = bob.put(
        f"/api/worklists/{wid}/items/E1",
        json={
            "state": "done",
            "result": {"verdict": "fail", "scans": {"2": "unusable"}, "note": "x"},
        },
    )
    assert done.json()["doneBy"] == "bob" and done.json()["assignee"] == "bob"
    assert (
        bob.put(
            f"/api/worklists/{wid}/items/E2",
            json={"state": "done", "result": {"verdict": "maybe"}},
        ).status_code
        == 400
    )


def test_assigned_items_belong_to_their_assignee(as_user):
    wid = make(as_user("alice"))
    for name in ("bob", "carol"):
        as_user("alice").put(
            f"/api/worklists/{wid}/members/{name}", json={"role": "reader"}
        )
    split = as_user("alice").post(f"/api/worklists/{wid}/assign", json={"split": True})
    assert split.json() == {"assigned": 4}
    items = {
        i["id"]: i["assignee"]
        for i in as_user("alice").get(f"/api/worklists/{wid}").json()["items"]
    }
    assert items == {"E1": "bob", "E2": "carol", "E3": "bob", "E4": "carol"}
    assert (
        as_user("bob")
        .put(f"/api/worklists/{wid}/items/E2", json={"state": "done"})
        .status_code
        == 409
    )
    assert (
        as_user("alice")
        .put(f"/api/worklists/{wid}/items/E2", json={"state": "done"})
        .status_code
        == 200
    )
    # Bob cannot see E3, so his next session skips it.
    assert as_user("bob").post(f"/api/worklists/{wid}/next", json={}).json() == {
        "session": "E1"
    }
    as_user("bob").put(f"/api/worklists/{wid}/items/E1", json={"state": "done"})
    assert as_user("bob").post(
        f"/api/worklists/{wid}/next", json={"after": "E1"}
    ).json() == {"session": None}
    mine = (
        as_user("carol").get("/api/worklists").json()["worklists"][0]["counts"]["mine"]
    )
    assert mine == 1


def test_assign_to_members_only(as_user):
    wid = make(as_user("alice"))
    response = as_user("alice").post(
        f"/api/worklists/{wid}/assign", json={"sessions": ["E1"], "assignee": "bob"}
    )
    assert response.status_code == 400


def test_next_wraps_after_the_current_session(as_user):
    wid = make(as_user("alice"))
    alice = as_user("alice")
    assert (
        alice.post(f"/api/worklists/{wid}/next", json={"after": "E3"}).json()["session"]
        == "E4"
    )
    alice.put(f"/api/worklists/{wid}/items/E4", json={"state": "skipped"})
    assert (
        alice.post(f"/api/worklists/{wid}/next", json={"after": "E4"}).json()["session"]
        == "E1"
    )


def test_two_readers_never_claim_the_same_session(db):
    async def run():
        database = Database(db)
        await database.open()
        store = Worklists(database)
        wid = await store.create(
            "alice",
            {
                "name": "x",
                "kind": "qc",
                "items": [{"session": f"E{n}"} for n in range(20)],
            },
            {f"E{n}": "P" for n in range(20)},
        )
        readers = [f"reader{n}" for n in range(10)]
        for name in readers:
            await store.share("alice", wid, name, "reader")
        everyone = {f"E{n}" for n in range(20)}
        picks = await asyncio.gather(
            *(store.take_next(n, wid, sees(everyone), None) for n in readers)
        )
        assert await store.take_next("reader0", wid, sees(everyone), None) == picks[0]
        await database.close()
        return picks

    picks = asyncio.run(run())
    assert len(set(picks)) == len(picks) == 10


def test_next_rechecks_membership_after_the_visibility_lookup(db):
    async def run():
        database = Database(db)
        await database.open()
        store = Worklists(database)
        try:
            wid = await store.create(
                "alice",
                {"name": "x", "kind": "qc", "items": [{"session": "E1"}]},
                {"E1": "P1"},
            )
            await store.share("alice", wid, "bob", "reader")

            async def visible(ids):
                await store.unshare("alice", wid, "bob")
                return set(ids)

            with pytest.raises(HTTPException) as exc:
                await store.take_next("bob", wid, visible, None)
            assert exc.value.status_code == 404
            detail = await store.detail("alice", wid, sees(["E1"]))
            assert detail["items"][0]["assignee"] is None
        finally:
            await database.close()

    asyncio.run(run())


def test_next_takes_own_items_then_unassigned_ones_after_the_current_session(db):
    async def run():
        database = Database(db)
        await database.open()
        store = Worklists(database)
        ids = [f"E{n}" for n in range(8)]
        everyone = set(ids)
        wid = await store.create(
            "alice",
            {"name": "x", "kind": "qc", "items": [{"session": s} for s in ids]},
            {s: "P" for s in ids},
        )
        for name in ("bob", "carol"):
            await store.share("alice", wid, name, "reader")
        await store.assign(
            "alice", wid, {"sessions": ["E5", "E1"], "assignee": "bob"}, sees(everyone)
        )
        await store.assign(
            "alice", wid, {"sessions": ["E2"], "assignee": "carol"}, sees(everyone)
        )
        bob_sees = (everyone - {"E6"}) | {f"X{n}" for n in range(5000)}
        picks, after = [], "E3"
        while after := await store.take_next("bob", wid, sees(bob_sees), after):
            picks.append(after)
            await store.set_item("bob", wid, after, {"state": "done"}, sees(bob_sees))
        await database.close()
        return picks

    assert asyncio.run(run()) == ["E5", "E1", "E3", "E4", "E7", "E0"]


def test_the_task_changes_until_work_starts(as_user):
    alice = as_user("alice")
    wid = make(alice)
    assert (
        alice.patch(f"/api/worklists/{wid}", json={"kind": "process"}).status_code
        == 400
    )
    assert (
        alice.patch(f"/api/worklists/{wid}", json={"kind": "annotate"}).status_code
        == 200
    )
    assert alice.get(f"/api/worklists/{wid}").json()["kind"] == "annotate"


@pytest.mark.parametrize(
    "work",
    [
        ("put", "items/E1", {"state": "done", "result": {"verdict": "pass"}}),
        ("put", "items/E1", {"state": "todo", "result": {"scans": {"1": "usable"}}}),
        ("put", "items/E1", {"state": "skipped"}),
    ],
)
def test_the_task_is_fixed_once_work_starts(as_user, work):
    alice = as_user("alice")
    wid = make(alice)
    method, path, body = work
    url = f"/api/worklists/{wid}/{path}"
    assert getattr(alice, method)(url, json=body).status_code == 200
    refused = alice.patch(f"/api/worklists/{wid}", json={"kind": "annotate"})
    assert refused.status_code == 409
    assert alice.patch(f"/api/worklists/{wid}", json={"kind": "qc"}).status_code == 200
    assert alice.get(f"/api/worklists/{wid}").json()["kind"] == "qc"


def test_a_worklist_keeps_an_owner(as_user):
    wid = make(as_user("alice"))
    alice = as_user("alice")
    assert alice.delete(f"/api/worklists/{wid}/members/alice").status_code == 409
    alice.put(f"/api/worklists/{wid}/members/bob", json={"role": "reader"})
    alice.post(
        f"/api/worklists/{wid}/assign", json={"sessions": ["E1"], "assignee": "bob"}
    )
    assert as_user("bob").delete(f"/api/worklists/{wid}/members/bob").status_code == 200
    w = as_user("alice").get(f"/api/worklists/{wid}").json()
    assert w["items"][0]["assignee"] is None
    assert [m["username"] for m in w["members"]] == ["alice"]


def test_owner_deletes(as_user):
    wid = make(as_user("alice"))
    assert as_user("alice").delete(f"/api/worklists/{wid}").status_code == 200
    assert as_user("alice").get(f"/api/worklists/{wid}").status_code == 404


def test_people_directory(as_user):
    alice = as_user("alice")
    alice.get("/api/me")
    as_user("bob").get("/api/me")
    found = as_user("alice").get("/api/people?q=bo").json()["people"]
    assert found == [{"username": "bob", "login": "bob", "name": "bob", "xnat": False}]
    as_user("bob").get("/api/projects")
    assert alice.get("/api/people?q=bo").json()["people"][0]["xnat"] is True
    as_user(JANE).get("/api/me")
    [jane] = alice.get("/api/people?q=jane@").json()["people"]
    assert (jane["username"], jane["login"]) == (JANE, "jane_wustl.edu")


def test_owners_add_sessions_without_duplicates(as_user):
    alice = as_user("alice")
    response = alice.post(
        "/api/worklists", json={"name": "x", "kind": "qc", "items": [{"session": "E1"}]}
    )
    wid = response.json()["id"]
    added = alice.post(
        f"/api/worklists/{wid}/items", json={"sessions": ["E1", "E2", "E3", "E2"]}
    )
    assert added.json() == {"added": 2}
    items = alice.get(f"/api/worklists/{wid}").json()["items"]
    assert [i["id"] for i in items] == ["E1", "E2", "E3"]
    alice.put(f"/api/worklists/{wid}/members/bob", json={"role": "reader"})
    assert (
        as_user("bob")
        .post(f"/api/worklists/{wid}/items", json={"sessions": ["E4"]})
        .status_code
        == 403
    )
    assert (
        as_user("alice")
        .post(f"/api/worklists/{wid}/items", json={"sessions": ["NOPE"]})
        .status_code
        == 404
    )


def test_download_jobs_are_the_owners_and_logged(as_user, db):
    alice = as_user("alice")
    body = {
        "sessions": ["E1", "E3"],
        "scanTypes": ["CT CHEST"],
        "formats": ["DICOM"],
        "layout": "project",
        "simplified": True,
        "mode": "folder",
    }
    did = alice.post("/api/downloads", json=body).json()["id"]
    job = alice.get(f"/api/downloads/{did}").json()
    assert job["sessions"] == ["E1", "E3"] and job["mode"] == "folder"
    assert job["layout"] == "project" and job["formats"] == ["DICOM"]
    assert as_user("bob").get(f"/api/downloads/{did}").status_code == 404
    assert as_user("bob").post("/api/downloads", json=body).status_code == 404
    with psycopg.connect(db) as conn:
        assert conn.execute("SELECT username, mode FROM downloads").fetchall() == [
            ("alice", "folder")
        ]


def test_the_page_may_name_a_download(as_user):
    body = {
        "id": "3b0c8f1e-7a8f-4a41-9a52-7f1f0d3e2a10",
        "sessions": ["E1"],
        "scanTypes": ["CT"],
        "formats": ["DICOM"],
    }
    alice = as_user("alice")
    assert alice.post("/api/downloads", json=body).json() == {"id": body["id"]}
    assert alice.post("/api/downloads", json=body).json() == {"id": body["id"]}
    assert as_user("bob").post("/api/downloads", json=body).status_code == 409
    assert alice.post("/api/downloads", json={**body, "id": "nope"}).status_code == 400


def test_download_records_show_progress_to_their_owner(as_user):
    alice = as_user("alice")
    did = alice.post(
        "/api/downloads",
        json={"sessions": ["E1", "E2"], "scanTypes": ["CT"], "formats": ["DICOM"]},
    ).json()["id"]
    assert (
        alice.patch(
            f"/api/downloads/{did}",
            json={
                "status": "running",
                "filesTotal": 10,
                "filesDone": 4,
                "bytesTotal": 1000,
                "bytesDone": 400,
            },
        ).status_code
        == 200
    )
    assert (
        alice.patch(f"/api/downloads/{did}", json={"status": "paused"}).status_code
        == 200
    )
    [row] = alice.get("/api/downloads").json()["downloads"]
    assert (row["status"], row["filesDone"], row["bytesDone"]) == ("paused", 4, 400)
    assert as_user("bob").get("/api/downloads").json()["downloads"] == []
    assert (
        as_user("bob")
        .patch(f"/api/downloads/{did}", json={"status": "done"})
        .status_code
        == 404
    )
    assert (
        alice.patch(f"/api/downloads/{did}", json={"status": "hacked"}).status_code
        == 400
    )
    assert (
        alice.patch(
            f"/api/downloads/{did}", json={"status": "done", "filesDone": -1}
        ).status_code
        == 400
    )


@pytest.fixture
def groups(monkeypatch):
    """XNAT's accounts behind the lookups `xnat_access` answers: alice owns P1, bob is a member,
    and carol, dave, erin and jane_wustl.edu have no role there."""
    users = {
        login: XnatUser(readable=set(ACCESS.get(login, {}).values()))
        for login in ("alice", "bob", "carol", "dave", "erin", "jane_wustl.edu")
    }
    users["alice"].roles["P1"] = "Owners"
    users["bob"].roles["P1"] = "Members"
    return install(monkeypatch, FakeXnat([], users))


def changes(fake) -> list[tuple[str, str, str]]:
    """Each change to a project's groups: the method, the group and the login."""
    return [
        (method, *path.rsplit("/", 2)[1:])
        for method, path, *_ in fake.calls
        if method in ("PUT", "DELETE") and "/users/" in path
    ]


def test_owners_change_roles_and_a_project_keeps_an_owner(as_user, groups):
    alice = as_user("alice")
    response = alice.put("/api/projects/P1/members/bob", json={"role": "collaborator"})
    assert response.status_code == 200, response.text
    assert groups.held("P1")["bob"] == {"collaborator"}
    assert changes(groups) == [
        ("PUT", "P1_collaborator", "bob"),
        ("DELETE", "P1_member", "bob"),
    ]
    assert (
        alice.put("/api/projects/P1/members/alice", json={"role": "member"}).status_code
        == 409
    )
    assert alice.delete("/api/projects/P1/members/alice").status_code == 409
    assert (
        alice.put("/api/projects/P1/members/bob", json={"role": "admin"}).status_code
        == 400
    )
    assert alice.delete("/api/projects/P1/members/bob").status_code == 200
    assert "bob" not in groups.held("P1")
    assert alice.delete("/api/projects/P1/members/bob").status_code == 404


def test_only_people_with_an_xnat_account_are_added(as_user, groups):
    assert (
        as_user("alice")
        .put("/api/projects/P1/members/dave", json={"role": "member"})
        .status_code
        == 409
    )
    assert changes(groups) == []
    as_user("dave").get("/api/projects")
    response = as_user("alice").put(
        "/api/projects/P1/members/dave", json={"role": "member"}
    )
    assert response.status_code == 200, response.text
    assert groups.held("P1")["dave"] == {"member"}


def test_access_requests_wait_for_an_owner(as_user, groups):
    carol = as_user("carol")
    carol.get("/api/projects")
    asked = carol.post(
        "/api/projects/P1/access", json={"role": "member", "note": "QC study"}
    )
    assert asked.status_code == 200, asked.text
    mine = as_user("carol").get("/api/projects/P1/access").json()["requests"]
    assert [(r["username"], r["role"], r["note"]) for r in mine] == [
        ("carol", "member", "QC study")
    ]
    assert as_user("dave").post("/api/projects/P1/access", json={}).status_code == 404
    assert as_user("bob").post("/api/projects/P1/access", json={}).status_code == 409
    assert as_user("bob").get("/api/projects/P1/access").json()["requests"] == []
    assert (
        as_user("bob")
        .post("/api/projects/P1/access/carol", json={"approve": True})
        .status_code
        == 403
    )
    waiting = as_user("alice").get("/api/projects/P1/access").json()["requests"]
    assert [r["username"] for r in waiting] == ["carol"]
    approved = as_user("alice").post(
        "/api/projects/P1/access/carol", json={"approve": True, "role": "collaborator"}
    )
    assert approved.status_code == 200, approved.text
    assert groups.held("P1")["carol"] == {"collaborator"}
    assert as_user("alice").get("/api/projects/P1/access").json()["requests"] == []
    assert (
        as_user("alice")
        .post("/api/projects/P1/access/carol", json={"approve": False})
        .status_code
        == 404
    )
    as_user("carol").post("/api/projects/P1/access", json={})
    assert (
        as_user("alice")
        .post("/api/projects/P1/access/carol", json={"approve": False})
        .status_code
        == 200
    )
    assert groups.held("P1")["carol"] == {"collaborator"}
    assert as_user("alice").get("/api/projects/P1/access").json()["requests"] == []


def test_owners_are_told_of_a_request_until_one_answers(as_user, groups, monkeypatch):
    sent = []

    async def send(settings, oidc, method, **request):
        sent.append((method, request))

    monkeypatch.setattr(notices, "_send", send)
    groups.give("jane_wustl.edu", "P1", "owner")
    groups.give("erin", "P1", "owner")
    for owner in ("alice", JANE):
        as_user(owner).get("/api/me")
    carol = as_user("carol")
    carol.app.state.settings.notifications_url = "http://launchpad"
    carol.cookies.set(
        SESSION_COOKIE,
        carol.app.state.cookies.seal({"rt": "r", "name": "Carol Chen"}),
    )
    asked = carol.post("/api/projects/P1/access", json={"note": "QC study"})
    assert asked.status_code == 200, asked.text
    key = notices.collapse_key("P1", "carol")
    assert sent == [
        (
            "POST",
            {
                "json": {
                    "recipients": {"users": ["alice", JANE]},
                    "category": "access-request",
                    "title": "Carol Chen asked to join P1",
                    "detail": "Asked to be a collaborator. Approve or decline under People.",
                    "link": "/p/P1/people",
                    "collapseKey": key,
                }
            },
        )
    ]
    answered = as_user("alice").post(
        "/api/projects/P1/access/carol", json={"approve": False}
    )
    assert answered.status_code == 200, answered.text
    assert sent[1] == ("DELETE", {"params": {"collapseKey": key}})
    assert sent[2][1]["json"]["title"] == "Your request to join P1 was declined"

    as_user("carol").get("/api/projects")
    assert as_user("carol").post("/api/projects/P1/access", json={}).status_code == 200
    approved = as_user("alice").post(
        "/api/projects/P1/access/carol", json={"approve": True, "role": "member"}
    )
    assert approved.status_code == 200, approved.text
    told = sent[-1][1]["json"]
    assert (told["recipients"], told["title"], told["detail"]) == (
        {"users": ["carol"]},
        "You can now open P1",
        "You were added as a member.",
    )


def test_someone_an_owner_adds_is_told_and_a_new_role_tells_nobody(
    as_user, groups, monkeypatch
):
    sent = []

    async def send(settings, oidc, method, **request):
        sent.append((method, request))

    monkeypatch.setattr(notices, "_send", send)
    as_user("carol").get("/api/projects")
    alice = as_user("alice")
    alice.app.state.settings.notifications_url = "http://launchpad"
    for login, role in [
        ("carol", "member"),
        ("carol", "collaborator"),
        ("bob", "owner"),
    ]:
        response = alice.put(f"/api/projects/P1/members/{login}", json={"role": role})
        assert response.status_code == 200, response.text
    assert [(m, r["json"]["recipients"], r["json"]["title"]) for m, r in sent] == [
        ("POST", {"users": ["carol"]}, "You can now open P1")
    ]


def test_a_change_of_access_drops_that_persons_cached_projects_and_searches(
    as_user, groups
):
    as_user("carol").get("/api/projects")
    alice = as_user("alice")
    state = alice.app.state
    dropped = []
    state.projects.drop = lambda key: dropped.append(("projects", key))
    state.types.drop = lambda key: dropped.append(("types", key))
    state.searches.drop_user = lambda key: dropped.append(("searches", key))
    added = alice.put("/api/projects/P1/members/carol", json={"role": "member"})
    removed = alice.delete("/api/projects/P1/members/carol")
    assert (added.status_code, removed.status_code) == (200, 200)
    for key in [
        ("projects", "alice"),
        ("projects", "carol"),
        ("types", "carol"),
        ("searches", "carol"),
    ]:
        assert dropped.count(key) == 2


def test_an_email_username_is_added_approved_and_changed_as_its_xnat_login(
    as_user, groups
):
    me = as_user(JANE).get("/api/me").json()
    assert (me["username"], me["xnatLogin"]) == (JANE, "jane_wustl.edu")
    as_user(JANE).get("/api/projects")
    asked = as_user(JANE).post("/api/projects/P1/access", json={"role": "member"})
    assert asked.status_code == 200, asked.text
    alice = as_user("alice")
    waiting = alice.get("/api/projects/P1/access").json()["requests"]
    assert [r["username"] for r in waiting] == [JANE]
    approved = alice.post(f"/api/projects/P1/access/{JANE}", json={"approve": True})
    assert approved.status_code == 200, approved.text
    held = groups.held("P1")
    assert held["jane_wustl.edu"] == {"member"} and JANE not in held
    assert alice.get("/api/projects/P1/access").json()["requests"] == []

    again = alice.put(f"/api/projects/P1/members/{JANE}", json={"role": "owner"})
    assert again.status_code == 200, again.text
    listed = alice.put(
        "/api/projects/P1/members/jane_wustl.edu", json={"role": "collaborator"}
    )
    assert listed.status_code == 200, listed.text
    assert groups.held("P1")["jane_wustl.edu"] == {"collaborator"}
    assert alice.delete("/api/projects/P1/members/jane_wustl.edu").status_code == 200
    assert "jane_wustl.edu" not in groups.held("P1")

    groups.calls.clear()
    added = as_user("alice").put(
        f"/api/projects/P1/members/{JANE}", json={"role": "member"}
    )
    assert added.status_code == 200, added.text
    assert changes(groups) == [("PUT", "P1_member", "jane_wustl.edu")]


def test_a_change_to_an_xnat_login_drops_the_scout_users_caches(as_user, groups):
    groups.give("jane_wustl.edu", "P1", "member")
    as_user(JANE).get("/api/projects")
    state = as_user("alice").app.state
    dropped = []
    state.types.drop = lambda key: dropped.append(("types", key))
    state.searches.drop_user = lambda key: dropped.append(("searches", key))
    changed = as_user("alice").put(
        "/api/projects/P1/members/jane_wustl.edu", json={"role": "collaborator"}
    )
    assert changed.status_code == 200, changed.text
    assert ("types", JANE) in dropped and ("searches", JANE) in dropped
    assert JANE not in state.projects.keys()


def test_a_split_hands_out_only_sessions_the_owner_can_see(as_user):
    wid = make(as_user("alice"))
    for name, role in (("bob", "owner"), ("carol", "reader")):
        as_user("alice").put(
            f"/api/worklists/{wid}/members/{name}", json={"role": role}
        )
    split = as_user("bob").post(f"/api/worklists/{wid}/assign", json={"split": True})
    assert split.json() == {"assigned": 3}
    items = {
        i["id"]: i["assignee"]
        for i in as_user("alice").get(f"/api/worklists/{wid}").json()["items"]
    }
    assert items == {"E1": "carol", "E2": "carol", "E3": None, "E4": "carol"}
    refused = as_user("bob").post(
        f"/api/worklists/{wid}/assign", json={"sessions": ["E3"], "assignee": "carol"}
    )
    assert refused.status_code == 400


def test_a_worklists_task_is_one_of_its_kinds(as_user):
    alice = as_user("alice")
    body = {"name": "Old", "items": [{"session": "E1"}]}
    assert alice.post("/api/worklists", json=body).status_code == 400
    assert alice.post("/api/worklists", json={**body, "kind": "x"}).status_code == 400
    wid = alice.post("/api/worklists", json={**body, "kind": "qc"}).json()["id"]
    assert alice.patch(f"/api/worklists/{wid}", json={"kind": "x"}).status_code == 400


def test_the_schema_is_created_once_and_its_version_recorded(db):
    async def start():
        database = Database(db)
        await database.open()
        await database.close()

    asyncio.run(start())
    asyncio.run(start())
    with psycopg.connect(db, autocommit=True) as conn:
        versions = conn.execute("SELECT version FROM schema_version").fetchall()
    assert versions == [(n,) for n in range(1, len(MIGRATIONS) + 1)]


def test_a_worklist_asks_xnat_about_its_own_sessions_only(as_user, xnat_access):
    wid = make(as_user("alice"))
    xnat_access.clear()
    as_user("alice").get(f"/api/worklists/{wid}")
    as_user("alice").post(f"/api/worklists/{wid}/next", json={})
    assert [sorted(ids) for ids in xnat_access] == [["E1", "E2", "E3", "E4"]] * 2


def test_a_readers_counts_cover_only_sessions_they_can_see(as_user):
    alice = as_user("alice")
    wid = make(alice)
    alice.put(f"/api/worklists/{wid}/members/bob", json={"role": "reader"})
    alice.put(f"/api/worklists/{wid}/items/E3", json={"state": "skipped"})
    seen = as_user("bob").get(f"/api/worklists/{wid}").json()
    assert "E3" not in [i["id"] for i in seen["items"]]
    assert seen["counts"]["skipped"] == 0


@pytest.mark.parametrize("outage", [PoolTimeout, psycopg.OperationalError])
def test_a_database_outage_answers_503_but_spares_what_is_only_recorded(
    as_user, monkeypatch, outage
):
    alice = as_user("alice")
    wid = make(alice)

    @asynccontextmanager
    async def down():
        raise outage("Postgres is out of reach")
        yield

    monkeypatch.setattr(alice.app.state.db, "connection", down)
    for method, path, body in (
        ("get", "/api/worklists", None),
        ("get", f"/api/worklists/{wid}", None),
        ("post", f"/api/worklists/{wid}/next", {}),
        ("get", "/api/people?q=b", None),
        ("get", "/api/downloads", None),
        ("get", "/api/projects/P1/access", None),
    ):
        sent = {} if body is None else {"json": body}
        response = getattr(alice, method)(path, **sent)
        assert response.status_code == 503, path
        assert response.json() == {"detail": UNAVAILABLE}
    assert alice.get("/api/me").status_code == 200
    assert alice.get("/api/projects").status_code == 200


@pytest.fixture
def told(as_user, monkeypatch):
    """The launchpad notices the app sends, with alice signed in as Alice Adams."""
    sent = []

    async def send(settings, oidc, method, **request):
        sent.append((method, request))

    monkeypatch.setattr(notices, "_send", send)
    alice = as_user("alice")
    alice.app.state.settings.notifications_url = "http://launchpad"
    alice.cookies.set(
        SESSION_COOKIE,
        alice.app.state.cookies.seal({"rt": "r", "name": "Alice Adams"}),
    )
    return sent


def posted(sent, category):
    return [
        (r["json"]["recipients"]["users"], r["json"].get("detail"))
        for m, r in sent
        if m == "POST" and r["json"]["category"] == category
    ]


def withdrawn(sent):
    return [r["params"]["collapseKey"] for m, r in sent if m == "DELETE"]


def test_people_are_told_when_a_worklist_is_shared_or_assigned_to_them(as_user, told):
    alice = as_user("alice")
    wid = make(alice)
    for who, role in [
        ("bob", "reader"),
        ("bob", "reader"),
        ("carol", "reader"),
        ("alice", "owner"),
    ]:
        shared = alice.put(f"/api/worklists/{wid}/members/{who}", json={"role": role})
        assert shared.status_code == 200, shared.text
    assert posted(told, "worklist-shared") == [
        (["bob"], "Role: reader. Shared by Alice Adams."),
        (["carol"], "Role: reader. Shared by Alice Adams."),
    ]
    [shared] = [r["json"] for m, r in told if m == "POST"][:1]
    assert (shared["title"], shared["link"]) == (
        "Worklist shared with you: Chest CTs",
        f"/w/{wid}",
    )

    def assign(**body):
        response = as_user("alice").post(f"/api/worklists/{wid}/assign", json=body)
        assert response.status_code == 200, response.text

    def key(who, kind="assigned"):
        return notices.collapse_key(wid, who, kind)

    told.clear()
    assign(sessions=["E1", "E2"], assignee="bob")
    assign(sessions=["E4"], assignee="alice")
    assign(sessions=["E2"], assignee="carol")
    assert posted(told, "worklist-assigned") == [
        (["bob"], "2 to do. Assigned by Alice Adams."),
        (["carol"], "1 to do. Assigned by Alice Adams."),
    ]
    assert withdrawn(told) == []
    told.clear()
    assign(sessions=["E1"], assignee=None)
    assign(sessions=["E4"], assignee=None)
    assert withdrawn(told) == [key("bob"), key("alice")]
    told.clear()
    assign(split=True)
    assert posted(told, "worklist-assigned") == [
        (["bob"], "2 to do. Assigned by Alice Adams."),
        (["carol"], "2 to do. Assigned by Alice Adams."),
    ]
    told.clear()
    assign(split=True)
    assert told == []

    def finish(who, session):
        response = as_user(who).put(
            f"/api/worklists/{wid}/items/{session}", json={"state": "done"}
        )
        assert response.status_code == 200, response.text

    finish("bob", "E1")
    assert told == []
    finish("bob", "E4")
    assert withdrawn(told) == [key("bob")]

    told.clear()
    alice = as_user("alice")
    assert (
        alice.delete(f"/api/worklists/{wid.upper()}/members/carol").status_code == 200
    )
    assert withdrawn(told) == [
        key("carol", k) for k in ("shared", "assigned", "complete")
    ]
    told.clear()
    assert alice.delete(f"/api/worklists/{wid}").status_code == 200
    assert set(withdrawn(told)) == {
        key(who, kind)
        for who in ("alice", "bob")
        for kind in ("shared", "assigned", "complete")
    }


def test_owners_are_told_once_every_session_is_done_until_one_reopens(as_user, told):
    alice = as_user("alice")
    wid = make(alice, items=[{"session": s} for s in ("E1", "E2", "E3")])
    for who, role in [("carol", "owner"), ("bob", "reader"), ("dana", "owner")]:
        alice.put(f"/api/worklists/{wid}/members/{who}", json={"role": role})
    told.clear()
    key = {
        who: notices.collapse_key(wid, who, "complete")
        for who in ("alice", "carol", "dana")
    }

    def work(who, session, state):
        response = as_user(who).put(
            f"/api/worklists/{wid}/items/{session}", json={"state": state}
        )
        assert response.status_code == 200, response.text
        assert set(response.json()) == {"assignee", "doneBy", "doneAt"}

    def completion():
        return [k for k in withdrawn(told) if k in key.values()]

    work("alice", "E1", "done")
    work("alice", "E2", "skipped")
    assert posted(told, "worklist-complete") == completion() == []
    work("carol", "E3", "done")
    complete = [
        r["json"]
        for m, r in told
        if m == "POST" and r["json"]["category"] == notices.COMPLETE
    ]
    assert [
        (n["recipients"], n["title"], n["detail"], n["collapseKey"]) for n in complete
    ] == [
        (
            {"users": [who]},
            "Worklist complete: Chest CTs",
            "2 done, 1 skipped.",
            key[who],
        )
        for who in ("alice", "dana")
    ]
    told.clear()
    work("carol", "E3", "done")
    assert told == []
    work("alice", "E3", "todo")
    assert completion() == [key["alice"], key["carol"], key["dana"]]
    told.clear()
    work("alice", "E2", "todo")
    assert completion() == [key["alice"], key["carol"], key["dana"]]
    work("alice", "E2", "done")
    work("alice", "E3", "done")
    assert posted(told, "worklist-complete") == [
        (["carol"], "3 done, 0 skipped."),
        (["dana"], "3 done, 0 skipped."),
    ]

    told.clear()
    alice = as_user("alice")
    alice.put(f"/api/worklists/{wid}/members/dana", json={"role": "reader"})
    assert completion() == [key["dana"]]
    told.clear()
    alice.delete(f"/api/worklists/{wid}/members/carol")
    assert completion() == [key["carol"]]
    told.clear()
    added = alice.post(f"/api/worklists/{wid}/items", json={"sessions": ["E4"]})
    assert added.json() == {"added": 1}
    assert completion() == [key["alice"]]


def test_a_failed_read_for_notices_leaves_the_save_and_notices_off_skip_it(
    as_user, told, monkeypatch
):
    alice = as_user("alice")
    wid = make(alice)
    alice.put(f"/api/worklists/{wid}/members/bob", json={"role": "reader"})
    told.clear()
    reads = []

    async def progress(self, worklist_id):
        reads.append(worklist_id)
        raise psycopg.OperationalError("down")

    monkeypatch.setattr(Worklists, "progress", progress)
    saved = alice.put(f"/api/worklists/{wid}/items/E1", json={"state": "done"})
    assert saved.status_code == 200, saved.text
    assert reads == [wid]
    alice.app.state.settings.notifications_url = ""
    alice.put(f"/api/worklists/{wid}/items/E2", json={"state": "done"})
    alice.post(
        f"/api/worklists/{wid}/assign", json={"sessions": ["E3"], "assignee": "bob"}
    )
    assert reads == [wid]
    assert told == []


def test_an_owner_sees_the_projects_someone_may_not_be_able_to_open(as_user, groups):
    alice = as_user("alice")
    wid = make(alice)
    got = alice.get(f"/api/worklists/{wid}/access/dave")
    assert got.status_code == 200, got.text
    assert got.json() == {
        "account": False,
        "role": "member",
        "projects": [
            {"id": "P1", "name": "P1", "canAdd": True, "owners": ["Alice"]},
            {"id": "P2", "name": "P2", "canAdd": False, "owners": []},
        ],
        "unchecked": 0,
    }
    assert [
        p["id"]
        for p in alice.get(f"/api/worklists/{wid}/access/bob").json()["projects"]
    ] == ["P2"]
    other = make(alice, kind="annotate")
    assert alice.get(f"/api/worklists/{other}/access/dave").json()["role"] == (
        "collaborator"
    )
    assert alice.get(f"/api/worklists/{wid}/access/no%20one").status_code == 400

    alice.put(f"/api/worklists/{wid}/members/bob", json={"role": "reader"})
    assert as_user("bob").get(f"/api/worklists/{wid}/access/dave").status_code == 403

    as_user("dave").get("/api/projects")
    alice = as_user("alice")
    assert alice.get(f"/api/worklists/{wid}/access/dave").json()["account"] is True
    add = {"role": "member", "add": True}
    added = alice.put("/api/projects/P1/members/dave", json=add)
    assert added.status_code == 200, added.text
    assert [
        p["id"]
        for p in alice.get(f"/api/worklists/{wid}/access/dave").json()["projects"]
    ] == ["P2"]
    alice.put("/api/projects/P1/members/dave", json={"role": "owner"})
    again = alice.put("/api/projects/P1/members/dave", json=add)
    assert again.status_code == 409
    assert groups.held("P1")["dave"] == {"owner"}
