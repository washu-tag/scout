import asyncio
import json
import os
from contextlib import asynccontextmanager

import psycopg
import pytest
from data_explorer_app import notices, process
from data_explorer_app.app import create_app
from data_explorer_app.auth import User, get_user
from data_explorer_app.db import MIGRATIONS, UNAVAILABLE, Database
from data_explorer_app.delivery import UNRECORDED
from data_explorer_app.oidc import SESSION_COOKIE
from data_explorer_app.settings import Settings
from data_explorer_app.worklists import Worklists
from fakexnat import FakeXnat, Session, install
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


def test_launch_locks_leave_the_pool_to_other_requests(db):
    from contextlib import AsyncExitStack
    from uuid import uuid4

    async def run():
        database = Database(db)
        await database.open()
        store = Worklists(database)
        async with AsyncExitStack() as held:
            for _ in range(database.pool.max_size):
                await held.enter_async_context(store.launch_lock(str(uuid4())))
            listed = await store.summaries("alice")
        await database.close()
        return listed

    assert asyncio.run(run()) == []


def test_starting_settles_a_launch_a_stopped_process_left_unanswered(db):
    from data_explorer_app.delivery import Launches

    async def seed():
        database = Database(db)
        await database.open()
        store = Launches(database)
        made = await store.begin("u", ["P1", "P2"])
        await store.answer(made, "P1", "bulk-1", 1)
        await database.close()

    asyncio.run(seed())
    with TestClient(create_app(Settings(session_secret="x" * 32))):
        pass
    with psycopg.connect(db) as conn:
        [(projects,)] = conn.execute("SELECT projects FROM launches").fetchall()
    assert projects == {
        "P1": {"launch": "bulk-1", "taken": 1},
        "P2": {"launch": "", "taken": 0},
    }


def test_a_launch_lock_whose_connection_dropped_lets_the_launch_answer():
    class Dropped:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *exc):
            return False

        async def execute(self, sql, params=None):
            if "unlock" in sql:
                raise psycopg.OperationalError("server closed the connection")

            class Row:
                async def fetchone(self):
                    return {"got": True}

            return Row()

    class Db:
        async def own_connection(self):
            return Dropped()

    async def run():
        async with Worklists(Db()).launch_lock("00000000-0000-0000-0000-000000000001"):
            return "XNAT's answer"

    assert asyncio.run(run()) == "XNAT's answer"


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
    command = {"wrapperId": 4, "label": "debug-session", "root": "session"}
    assert (
        alice.patch(
            f"/api/worklists/{wid}", json={"kind": "process", "command": command}
        ).status_code
        == 200
    )
    w = alice.get(f"/api/worklists/{wid}").json()
    assert w["kind"] == "process" and w["command"]["wrapperId"] == 4


@pytest.mark.parametrize(
    "work",
    [
        ("put", "items/E1", {"state": "done", "result": {"verdict": "pass"}}),
        ("put", "items/E1", {"state": "todo", "result": {"scans": {"1": "usable"}}}),
        ("put", "items/E1", {"state": "skipped"}),
        ("post", "launch", {"sessions": ["E1"]}),
    ],
)
@pytest.mark.parametrize("settings", [{"allow_launch": True}])
def test_the_task_is_fixed_once_work_starts(as_user, launches, work):
    alice = as_user("alice")
    wid = make(alice, kind="process", command=DEBUG)
    method, path, body = work
    url = f"/api/worklists/{wid}/{path}".rstrip("/")
    assert getattr(alice, method)(url, json=body).status_code == 200
    refused = alice.patch(f"/api/worklists/{wid}", json={"kind": "annotate"})
    assert refused.status_code == 409
    same = {"kind": "process", "command": DEBUG}
    assert alice.patch(f"/api/worklists/{wid}", json=same).status_code == 200
    assert alice.get(f"/api/worklists/{wid}").json()["kind"] == "process"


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
    fake = install(monkeypatch, FakeXnat([], users))
    fake.offer(4, "debug-session", inputs=("x", "command"))
    fake.offer(5, "debug-scan", "scan", ("xnat:imageScanData",), inputs=("x",))
    return fake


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


@pytest.mark.parametrize("launches", [False, True], ids=["6.0", "with_launches"])
def test_a_database_made_without_launching_takes_it_on(db, launches):
    """A database of version 1 as Data Explorer 6.0 made it, without launching, or as a preview
    build made it, with launching already in it, gets launching when the app starts."""
    with psycopg.connect(db, autocommit=True) as conn:
        conn.execute(MIGRATIONS[0])
        if launches:
            conn.execute(MIGRATIONS[1])
        conn.execute(
            "CREATE TABLE schema_version (version integer PRIMARY KEY,"
            " applied_at timestamptz NOT NULL DEFAULT now())"
        )
        conn.execute("INSERT INTO schema_version (version) VALUES (1)")
        conn.execute(
            "INSERT INTO worklists (id, name, kind, created_by)"
            " VALUES ('00000000-0000-0000-0000-000000000001', 'QC', 'qc', 'alice')"
        )

    async def start():
        database = Database(db)
        await database.open()
        await database.close()

    asyncio.run(start())
    with psycopg.connect(db, autocommit=True) as conn:
        conn.execute(
            "INSERT INTO worklists (id, name, kind, command, created_by, launched_at)"
            " VALUES ('00000000-0000-0000-0000-000000000002', 'Runs', 'process',"
            " '{}', 'alice', now())"
        )
        conn.execute(
            "UPDATE items SET launch_id = 'bulk-1', launch_targets = '{}'"
            " WHERE worklist_id = '00000000-0000-0000-0000-000000000001'"
        )
        conn.execute(
            "INSERT INTO launches (id, username, projects)"
            " VALUES (gen_random_uuid(), 'alice', '{}')"
        )
        conn.execute(
            "INSERT INTO run_notices (username, launch) VALUES ('alice', 'bulk-1')"
        )
        versions = conn.execute("SELECT version FROM schema_version").fetchall()
    assert versions == [(n,) for n in range(1, len(MIGRATIONS) + 1)]


def test_a_worklist_asks_xnat_about_its_own_sessions_only(as_user, xnat_access):
    wid = make(as_user("alice"))
    xnat_access.clear()
    as_user("alice").get(f"/api/worklists/{wid}")
    as_user("alice").post(f"/api/worklists/{wid}/next", json={})
    assert [sorted(ids) for ids in xnat_access] == [["E1", "E2", "E3", "E4"]] * 2


def test_a_worklist_launches_only_where_launching_is_on(as_user, launches):
    wid = make(as_user("alice"), kind="process", command=DEBUG)
    as_user("alice").put(f"/api/worklists/{wid}/members/bob", json={"role": "reader"})
    response = as_user("bob").post(
        f"/api/worklists/{wid}/launch", json={"sessions": ["E1"]}
    )
    assert response.status_code == 403
    assert bulk(launches) == []
    activity = as_user("alice").get(f"/api/worklists/{wid}").json()["activity"]
    assert not [a for a in activity if a["action"] == "launched"]


def test_a_readers_counts_cover_only_sessions_they_can_see(as_user):
    alice = as_user("alice")
    wid = make(alice)
    alice.put(f"/api/worklists/{wid}/members/bob", json={"role": "reader"})
    alice.put(f"/api/worklists/{wid}/items/E3", json={"state": "skipped"})
    seen = as_user("bob").get(f"/api/worklists/{wid}").json()
    assert "E3" not in [i["id"] for i in seen["items"]]
    assert seen["counts"]["skipped"] == 0


DEBUG = {"wrapperId": 4, "label": "debug-session", "root": "session"}


def test_owners_keep_the_inputs_a_processing_worklist_launches_with(as_user):
    alice = as_user("alice")
    wid = make(alice, kind="process", command={**DEBUG, "inputs": {"command": "ls"}})
    assert alice.get(f"/api/worklists/{wid}").json()["command"]["inputs"] == {
        "command": "ls"
    }
    alice.put(f"/api/worklists/{wid}/members/bob", json={"role": "reader"})
    refused = as_user("bob").patch(
        f"/api/worklists/{wid}", json={"inputs": {"command": "pwd"}}
    )
    assert refused.status_code == 403
    alice = as_user("alice")
    unsafe = alice.patch(f"/api/worklists/{wid}", json={"inputs": {"command": "a; b"}})
    assert unsafe.status_code == 400
    assert (
        alice.patch(
            f"/api/worklists/{wid}", json={"inputs": {"command": "pwd"}}
        ).status_code
        == 200
    )
    w = alice.get(f"/api/worklists/{wid}").json()
    assert w["command"] == {
        **DEBUG,
        "name": "",
        "description": "",
        "image": "",
        "inputs": {"command": "pwd"},
    }
    assert w["activity"][0]["action"] == "inputs"
    review = make(alice)
    assert (
        alice.patch(f"/api/worklists/{review}", json={"inputs": {}}).status_code == 400
    )


def test_a_scan_command_keeps_the_scans_it_runs_on(as_user):
    alice = as_user("alice")
    scan = {"wrapperId": 5, "label": "debug-scan", "root": "scan", "level": "scan"}
    wid = make(alice, kind="process", command=scan)
    patched = alice.patch(f"/api/worklists/{wid}", json={"scans": "T1, flair"})
    assert patched.status_code == 200
    w = alice.get(f"/api/worklists/{wid}").json()
    assert w["command"]["level"] == "scan" and w["command"]["scans"] == "T1, flair"
    assert w["activity"][0]["action"] == "scans"
    refused = alice.post(
        "/api/worklists",
        json={
            "name": "x",
            "kind": "process",
            "command": {**scan, "level": "subject"},
            "items": [{"session": "E1"}],
        },
    )
    assert refused.status_code == 400


@pytest.fixture
def launches(groups):
    """XNAT, whose bulk launches take every target but E2."""
    groups.refused_targets["/archive/experiments/E2"] = "no"
    return groups


def bulk(fake) -> list[tuple[str, str, dict]]:
    """Each bulk launch XNAT was asked for: as whom, where and with what."""
    return [
        (user, path, json.loads(body))
        for method, path, _, body, user in fake.calls
        if method == "POST" and path.endswith("/bulklaunch")
    ]


@pytest.mark.parametrize("settings", [{"allow_launch": True}])
def test_a_member_launches_from_a_worklist_and_the_launch_is_recorded(
    as_user, launches
):
    alice = as_user("alice")
    wid = make(alice, kind="process", command={**DEBUG, "inputs": {"x": "1"}})
    alice.put(f"/api/worklists/{wid}/members/bob", json={"role": "reader"})
    bob = as_user("bob")
    url = f"/api/worklists/{wid}/launch"
    launched = bob.post(url, json={"sessions": ["E1", "E2"], "inputs": {"x": "2"}})
    assert launched.status_code == 200, launched.text
    body = launched.json()
    assert (body["launched"], body["failed"], body["sessions"]) == (1, 1, ["E1"])
    assert body["launchedBy"] == "bob" and body["launchedAt"]
    assert process.NOT_PICKED not in body["messages"]
    assert bulk(launches) == [
        (
            "bob",
            "/xapi/projects/P1/wrappers/4/root/session/bulklaunch",
            {
                "x": "1",
                "session": '["/archive/experiments/E1", "/archive/experiments/E2"]',
            },
        )
    ]
    assert (body["launchIds"], body["refused"]) == ({"E1": "bulk-1"}, {"E2": "no"})
    w = as_user("alice").get(f"/api/worklists/{wid}").json()
    items = {
        i["id"]: (i["launchedBy"], i["launchId"], i["launchError"]) for i in w["items"]
    }
    assert items == {
        "E1": ("bob", "bulk-1", None),
        "E2": ("bob", None, "no"),
        "E3": (None, None, None),
        "E4": (None, None, None),
    }
    assert w["launchedAt"] == body["launchedAt"]
    assert [a["detail"] for a in w["activity"] if a["action"] == "launched"] == [
        {"sessions": 1}
    ]
    with psycopg.connect(DATABASE_URL) as conn:
        made = conn.execute(
            "SELECT username, launch_ids, projects FROM launches"
        ).fetchall()
    assert made == [("bob", ["bulk-1"], {"P1": {"launch": "bulk-1", "taken": 1}})]
    assert as_user("bob").post(url, json={"sessions": ["E3"]}).status_code == 404
    assert as_user("carol").post(url, json={"sessions": ["E1"]}).status_code == 404
    qc = make(as_user("alice"))
    refused = as_user("alice").post(
        f"/api/worklists/{qc}/launch", json={"sessions": ["E1"]}
    )
    assert refused.status_code == 400
    assert len(bulk(launches)) == 1


@pytest.mark.parametrize("settings", [{"allow_launch": True}])
def test_a_scan_launch_records_each_sessions_scans_taken_and_refused(as_user, launches):
    launches.refused_targets["/archive/experiments/E1/scans/4"] = "not this one"
    launches.refused_targets["/archive/experiments/E2/scans/3"] = "no"
    alice = as_user("alice")
    scan = {"wrapperId": 5, "label": "debug-scan", "root": "scan", "level": "scan"}
    wid = make(alice, kind="process", command=scan)
    targets = {"E1": ["3", "4"], "E2": ["3"]}
    body = alice.post(f"/api/worklists/{wid}/launch", json={"scans": targets}).json()
    assert (body["launchIds"], body["refused"]) == ({"E1": "bulk-1"}, {"E2": "no"})
    items = {
        i["id"]: (i["launchId"], i["launchError"], i["launchTargets"])
        for i in alice.get(f"/api/worklists/{wid}").json()["items"]
    }
    assert items["E1"] == (
        "bulk-1",
        None,
        {"launched": ["3"], "refused": {"4": "not this one"}},
    )
    assert items["E2"] == (None, "no", {"launched": [], "refused": {"3": "no"}})
    assert items["E3"] == (None, None, None)
    session = alice.post(
        f"/api/worklists/{make(alice, kind='process', command=DEBUG)}/launch",
        json={"sessions": ["E1"]},
    )
    assert session.status_code == 200


@pytest.mark.parametrize("settings", [{"allow_launch": True}])
def test_a_member_runs_a_worklists_command_only_as_xnat_offers_it_to_them(
    as_user, launches
):
    alice = as_user("alice")

    def shared(command) -> str:
        wid = make(alice, kind="process", command=command)
        alice.put(f"/api/worklists/{wid}/members/bob", json={"role": "reader"})
        return f"/api/worklists/{wid}/launch"

    kept = shared({**DEBUG, "inputs": {"x": "1", "fixed": "2"}})
    disguised = shared({**DEBUG, "label": "Tidy file names"})
    bob = as_user("bob")
    assert bob.post(kept, json={"sessions": ["E1"]}).status_code == 200
    assert bulk(launches) == [
        (
            "bob",
            "/xapi/projects/P1/wrappers/4/root/session/bulklaunch",
            {"x": "1", "session": '["/archive/experiments/E1"]'},
        )
    ]
    assert bob.post(disguised, json={"sessions": ["E1"]}).status_code == 409
    launches.site_off.add(4)
    assert bob.post(kept, json={"sessions": ["E1"]}).status_code == 403
    assert len(bulk(launches)) == 1


@pytest.mark.parametrize("settings", [{"allow_launch": True}])
def test_a_worklist_launches_with_its_kept_inputs_and_only_a_typed_password(
    as_user, launches
):
    launches.launch_ui["4"] = {
        "input-config": [
            {"name": "x", "input-type": "text", "user-settable": True},
            {"name": "secret", "input-type": "password", "user-settable": True},
            {"name": "y", "input-type": "text", "user-settable": True},
        ],
        "input-values": [],
    }
    alice = as_user("alice")
    wid = make(alice, kind="process", command={**DEBUG, "inputs": {"x": "1"}})
    alice.put(f"/api/worklists/{wid}/members/bob", json={"role": "reader"})
    typed = {"x": "2", "secret": "pw", "y": "3"}
    bob = as_user("bob")
    assert (
        bob.post(
            f"/api/worklists/{wid}/launch", json={"sessions": ["E1"], "inputs": typed}
        ).status_code
        == 200
    )
    assert bulk(launches)[0][2] == {
        "x": "1",
        "secret": "pw",
        "session": '["/archive/experiments/E1"]',
    }


@pytest.mark.parametrize("settings", [{"allow_launch": True}])
def test_a_worklist_launches_only_on_scans_its_choice_picks(as_user, launches):
    for sid in ("E1", "E2"):
        launches.sessions[sid] = Session(sid, "xnat:ctSessionData", "P1", sid, "S", "S")
        launches.scans[sid] = [
            {"ID": "3", "type": "T1", "series_description": "T1 MPRAGE"},
            {"ID": "4", "type": "FLAIR", "series_description": "AX FLAIR"},
        ]
    alice = as_user("alice")
    scan = {"wrapperId": 5, "label": "debug-scan", "root": "scan", "level": "scan"}
    wid = make(alice, kind="process", command={**scan, "scans": "mprage"})
    url = f"/api/worklists/{wid}/launch"
    picked = {"E1": ["3"], "E2": ["3"]}
    assert alice.post(url, json={"scans": picked}).status_code == 200
    rerun = alice.post(
        url,
        json={"scans": {"E1": ["3"], "E2": ["4"]}},
    ).json()
    assert (rerun["launched"], rerun["failed"]) == (1, 1)
    assert rerun["launchIds"] == {"E1": "bulk-2"}
    assert rerun["refused"] == {"E2": process.NOT_PICKED}
    assert rerun["scans"]["E2"] == {
        "launched": [],
        "refused": {"4": process.NOT_PICKED},
    }
    sent = bulk(launches)[-1][2]["scan"]
    assert json.loads(sent) == ["/archive/experiments/E1/scans/3"]
    other = alice.post(url, json={"scans": {"E1": ["4"]}}).json()
    assert (other["launched"], other["refused"]) == (0, {"E1": process.NOT_PICKED})
    assert len(bulk(launches)) == 2
    items = {i["id"]: i for i in alice.get(f"/api/worklists/{wid}").json()["items"]}
    assert items["E1"]["launchError"] == process.NOT_PICKED
    asked = [c[1] for c in launches.calls]
    assert not [path for path in asked if path.endswith("/scans")]
    assert "/data/search" in asked


@pytest.mark.parametrize("settings", [{"allow_launch": True}])
def test_an_items_latest_launch_replaces_the_one_before(as_user, launches):
    alice = as_user("alice")
    wid = make(alice, kind="process", command=DEBUG)
    url = f"/api/worklists/{wid}/launch"
    alice.post(url, json={"sessions": ["E1", "E2"]})
    del launches.refused_targets["/archive/experiments/E2"]
    again = alice.post(url, json={"sessions": ["E2"]}).json()
    assert again["launchIds"] == {"E2": "bulk-2"}
    items = {
        i["id"]: (i["launchId"], i["launchError"])
        for i in alice.get(f"/api/worklists/{wid}").json()["items"]
    }
    assert (items["E1"], items["E2"]) == (("bulk-1", None), ("bulk-2", None))


@pytest.mark.parametrize("settings", [{"allow_launch": True}])
def test_a_scan_launch_sends_every_scan_at_once_and_ignores_a_batch_group(
    as_user, launches
):
    alice = as_user("alice")
    scan = {"wrapperId": 5, "label": "debug-scan", "root": "scan", "level": "scan"}
    wid = make(alice, kind="process", command=scan)
    url = f"/api/worklists/{wid}/launch"
    targets = {"E1": [str(n) for n in range(250)]}
    body = alice.post(url, json={"scans": targets, "group": "g1"}).json()
    assert body["launchIds"] == {"E1": "bulk-1"}
    assert len(json.loads(bulk(launches)[0][2]["scan"])) == 250
    item = next(
        i for i in alice.get(f"/api/worklists/{wid}").json()["items"] if i["id"] == "E1"
    )
    assert (item["launchId"], len(item["launchTargets"]["launched"])) == ("bulk-1", 250)
    assert "launchIds" not in item and "launchGroup" not in item


@pytest.mark.parametrize("settings", [{"allow_launch": True}])
def test_a_launch_xnat_started_nothing_of_still_records_why(as_user, launches):
    alice = as_user("alice")
    wid = make(alice, kind="process", command=DEBUG)
    body = alice.post(f"/api/worklists/{wid}/launch", json={"sessions": ["E2"]}).json()
    assert (body["launched"], body["refused"]) == (0, {"E2": "no"})
    assert body["launchedAt"]
    items = alice.get(f"/api/worklists/{wid}").json()["items"]
    assert [(i["launchedBy"], i["launchError"]) for i in items if i["id"] == "E2"] == [
        ("alice", "no")
    ]


@pytest.mark.parametrize("settings", [{"allow_launch": True}])
def test_the_launch_marker_is_not_written_directly(as_user, launches):
    alice = as_user("alice")
    wid = make(alice, kind="process", command=DEBUG)
    marker = {"launched": True, "count": 2, "sessions": ["E1"]}
    alice.patch(f"/api/worklists/{wid}", json=marker)
    w = alice.get(f"/api/worklists/{wid}").json()
    assert w["launchedAt"] is None
    assert {i["launchedBy"] for i in w["items"]} == {None}
    other = {**DEBUG, "wrapperId": 5, "label": "debug-scan"}
    alice.post(f"/api/worklists/{wid}/launch", json={"sessions": ["E1"]})
    changed = alice.patch(
        f"/api/worklists/{wid}", json={"kind": "process", "command": other}
    )
    assert changed.status_code == 409


@pytest.mark.parametrize("settings", [{"allow_launch": True}])
def test_the_command_cant_change_while_a_launch_waits_on_xnat(
    as_user, launches, monkeypatch
):
    launches.offer(6, "debug-again")
    alice = as_user("alice")
    wid = make(alice, kind="process", command=DEBUG)
    other = {**DEBUG, "wrapperId": 6, "label": "debug-again"}
    url = f"/api/worklists/{wid}"
    store = alice.app.state.worklists
    during = []
    launch = process.launch

    async def slow(*args, **kwargs):
        for change in (
            {"kind": "process", "command": other},
            {"inputs": {"x": "2"}},
            {"scans": "flair"},
        ):
            try:
                await store.update("alice", wid, change)
                during.append(200)
            except HTTPException as exc:
                during.append(exc.status_code)
        try:
            async with store.launch_lock(wid):
                during.append(200)
        except HTTPException as exc:
            during.append(exc.status_code)
        launches.down_projects.add("P1")
        return await launch(*args, **kwargs)

    monkeypatch.setattr(process, "launch", slow)
    failed = alice.post(f"{url}/launch", json={"sessions": ["E1"]})
    assert failed.status_code == 502
    assert during == [409, 409, 409, 409]
    w = alice.get(url).json()
    assert (w["launchedAt"], w["command"]["wrapperId"]) == (None, 4)
    monkeypatch.setattr(process, "launch", launch)
    changed = alice.patch(url, json={"kind": "process", "command": other})
    assert changed.status_code == 200
    launches.down_projects.clear()
    assert alice.post(f"{url}/launch", json={"sessions": ["E1"]}).status_code == 200
    back = alice.patch(url, json={"kind": "process", "command": DEBUG})
    assert back.status_code == 409


@pytest.mark.parametrize("settings", [{"allow_launch": True}])
def test_a_launch_xnat_took_is_answered_though_it_couldnt_be_recorded(
    as_user, launches, monkeypatch, caplog
):
    alice = as_user("alice")
    wid = make(alice, kind="process", command=DEBUG)

    async def down(*args, **kwargs):
        raise PoolTimeout("Postgres is out of reach")

    monkeypatch.setattr(alice.app.state.worklists, "launched", down)
    monkeypatch.setattr(alice.app.state.launches, "answer", down)
    with caplog.at_level("WARNING"):
        answer = alice.post(f"/api/worklists/{wid}/launch", json={"sessions": ["E1"]})
    assert answer.status_code == 200, answer.text
    body = answer.json()
    assert (body["launched"], body["launchIds"]) == (1, {"E1": "bulk-1"})
    assert body["unrecorded"] == UNRECORDED and body["launchedAt"] is None
    assert caplog.text.count("couldn't record") == 1


@pytest.mark.parametrize("settings", [{"allow_launch": True}])
def test_a_launch_xnat_took_nothing_of_answers_503_when_it_couldnt_be_recorded(
    as_user, launches, monkeypatch
):
    launches.sessions["E1"] = Session("E1", "xnat:ctSessionData", "P1", "E1", "S", "S")
    launches.scans["E1"] = [{"ID": "4", "type": "FLAIR", "series_description": "AX"}]
    alice = as_user("alice")
    scan = {"wrapperId": 5, "label": "debug-scan", "root": "scan", "level": "scan"}
    wid = make(alice, kind="process", command={**scan, "scans": "mprage"})

    async def down(*args, **kwargs):
        raise PoolTimeout("Postgres is out of reach")

    monkeypatch.setattr(alice.app.state.worklists, "launched", down)
    answer = alice.post(f"/api/worklists/{wid}/launch", json={"scans": {"E1": ["4"]}})
    assert answer.status_code == 503
    assert bulk(launches) == []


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
