"""Runs across projects from the batch launch plugin's workflow listing, and the notice a user
gets once a launch of theirs has ended."""

import asyncio
import json
import os

import httpx
import pytest
from data_explorer_app import notices, process
from data_explorer_app.settings import Settings
from data_explorer_app.worklists import Store
from fakexnat import LaunchIds, mock_xnat
from fastapi import HTTPException


def flow(wfid, project="P1", session="E1", user="jsmith", status="Complete", **more):
    return {
        "wfid": wfid,
        "id": session,
        "externalId": project,
        "pipelineName": "dcm2niix",
        "justification": "Container launch",
        "status": status,
        "createUser": user,
        **more,
    }


def container(cid, workflow, session="E1", user="jsmith", status="Complete"):
    return {
        "id": cid,
        "workflow-id": str(workflow),
        "wrapper-id": 4,
        "user-id": user,
        "status": status,
        "inputs": [
            {
                "type": "wrapper-external",
                "name": "session",
                "value": f"/archive/experiments/{session}",
            }
        ],
    }


def xnat_with(monkeypatch, flows, containers=None, jobs=None, workflows_status=200):
    """A fake XNAT: the plugin's listing answers `flows` (a list per page), each project lists
    `containers[project]`, and each workflow's launch ID comes from `jobs`, where None fails
    the read."""
    seen = []
    pages = flows if flows and isinstance(flows[0], list) else [flows]

    def handle(request):
        path = request.url.path
        if request.method == "POST" and path == "/xapi/workflows":
            body = json.loads(request.content)
            seen.append(body)
            if workflows_status != 200:
                return httpx.Response(workflows_status)
            page = body["page"] - 1
            return httpx.Response(200, json=pages[page] if page < len(pages) else [])
        if path.startswith("/xapi/projects/") and path.endswith("/containers"):
            project = path.split("/")[3]
            seen.append(project)
            return httpx.Response(200, json=(containers or {}).get(project, []))
        if path.startswith("/data/workflows/"):
            wfid = path.rsplit("/", 1)[-1]
            seen.append(f"workflow {wfid}")
            job = (jobs or {}).get(wfid, "")
            if job is None:
                return httpx.Response(500)
            return httpx.Response(
                200, json={"items": [{"data_fields": {"jobID": job}}]}
            )
        return httpx.Response(404)

    mock_xnat(monkeypatch, handle)
    return seen


def test_the_runs_page_asks_the_plugin_for_the_users_container_workflows(monkeypatch):
    seen = xnat_with(monkeypatch, [flow(1)])
    asyncio.run(process.workflows(Settings(), "t", "jsmith", True, 90))
    assert seen[0] == {
        "data_type": "xdat:user",
        "sortable": True,
        "days": 90,
        "page": 1,
        "size": process.WORKFLOW_PAGE,
        "sort_col": "wfid",
        "sort_dir": "desc",
        "filters": {
            "justification": {"backend": "sql_string", "like": "Container launch"},
            "createUser": {"backend": "sql_string", "like": "jsmith"},
        },
    }
    asyncio.run(process.workflows(Settings(), "t", "jsmith", False, 90))
    assert "createUser" not in seen[1]["filters"]


def test_only_the_users_own_container_workflows_are_kept(monkeypatch):
    xnat_with(
        monkeypatch,
        [
            flow(1),
            flow(2, user="jsmith2"),
            flow(3, justification="Upload"),
            flow("x"),
        ],
    )
    found = asyncio.run(process.workflows(Settings(), "t", "jsmith", True, 90))
    assert [w["wfid"] for w in found] == [1]


def test_the_listing_is_read_page_by_page_until_a_short_page(monkeypatch):
    monkeypatch.setattr(process, "WORKFLOW_PAGE", 2)
    seen = xnat_with(monkeypatch, [[flow(1), flow(2)], [flow(3)]])
    found = asyncio.run(process.workflows(Settings(), "t", "jsmith", True, 90))
    assert [w["wfid"] for w in found] == [1, 2, 3]
    assert [b["page"] for b in seen] == [1, 2]


@pytest.mark.parametrize("status", [404, 405])
def test_without_the_batch_launch_plugin_the_runs_page_says_so(monkeypatch, status):
    xnat_with(monkeypatch, [], workflows_status=status)
    with pytest.raises(HTTPException) as exc:
        asyncio.run(process.workflows(Settings(), "t", "jsmith", True, 90))
    assert exc.value.status_code == 501
    assert exc.value.detail == process.NEEDS_PLUGIN


def test_runs_are_read_only_in_the_projects_the_workflows_name(monkeypatch):
    seen = xnat_with(
        monkeypatch,
        [flow(11, "P1"), flow(12, "P2", session="E2")],
        {
            "P1": [container(1, 11), container(2, 99)],
            "P2": [container(3, 12, session="E2")],
            "P3": [container(4, 13)],
        },
        {"11": "job-a", "12": "job-b"},
    )
    found = asyncio.run(process.all_runs(Settings(), "t", "jsmith", True, LaunchIds()))
    assert [(r["id"], r["project"], r["launch"]) for r in found["runs"]] == [
        (1, "P1", "job-a"),
        (3, "P2", "job-b"),
    ]
    assert found["failed"] == []
    assert sorted(p for p in seen if p in ("P1", "P2", "P3")) == ["P1", "P2"]


def test_a_project_xnat_does_not_list_is_named(monkeypatch):
    xnat_with(monkeypatch, [flow(11, "P1"), flow(12, "P2")], {"P1": [container(1, 11)]})
    real = process.runs

    async def runs(settings, token, project, launches, only=None):
        if project == "P2":
            raise HTTPException(502, "XNAT answered 500.")
        return await real(settings, token, project, launches, only)

    monkeypatch.setattr(process, "runs", runs)
    found = asyncio.run(process.all_runs(Settings(), "t", "jsmith", True, LaunchIds()))
    assert [r["id"] for r in found["runs"]] == [1]
    assert found["failed"] == ["P2"]


def test_a_launch_ends_when_every_run_has(monkeypatch):
    xnat_with(
        monkeypatch,
        [
            flow(1, session="E1", status="Complete"),
            flow(2, session="E2", status="Failed"),
            flow(3, session="E3", status="Killed"),
            flow(4, session="E4", status="Running"),
            flow(5, session="E5", status="Complete"),
        ],
        jobs={"1": "A", "2": "A", "3": "A", "4": "B", "5": "B"},
    )
    done, going = asyncio.run(
        process.finished_launches(Settings(), "t", "jsmith", 7, LaunchIds())
    )
    assert going == 1
    assert [(d["launch"], d["sessions"], dict(d["outcomes"])) for d in done] == [
        ("A", 3, {"complete": 1, "failed": 1, "cancelled": 1})
    ]
    assert done[0]["command"] == "dcm2niix"


def test_a_run_without_a_launch_id_is_its_own_launch(monkeypatch):
    xnat_with(monkeypatch, [flow(7)])
    done, going = asyncio.run(
        process.finished_launches(Settings(), "t", "jsmith", 7, LaunchIds())
    )
    assert (going, [d["launch"] for d in done]) == (0, ["wf-7"])


def test_a_launch_is_going_until_every_run_of_it_is_placed(monkeypatch):
    monkeypatch.setattr(process, "WORKFLOW_READS", 1)
    flows = [flow(n, session=f"E{n}") for n in (3, 2, 1)] + [
        flow(9, project="P2", session="E9")
    ]
    seen = xnat_with(monkeypatch, flows, jobs={"1": "A", "2": "A", "3": "A", "9": None})
    launches = LaunchIds()

    def poll():
        done, going = asyncio.run(
            process.finished_launches(Settings(), "t", "jsmith", 7, launches)
        )
        return [(d["launch"], d["sessions"]) for d in done], going

    assert poll() == ([], 2)
    assert poll() == ([], 2)
    assert poll() == ([("A", 3)], 1)
    assert poll() == ([("A", 3), ("wf-9", 1)], 0)
    assert poll() == ([("A", 3), ("wf-9", 1)], 0)
    reads = [s for s in seen if isinstance(s, str) and s.startswith("workflow")]
    assert sorted(reads) == ["workflow 1", "workflow 2", "workflow 3", "workflow 9"]


def test_the_finished_notice_counts_the_runs_and_links_to_the_launch(monkeypatch):
    sent = []

    async def send(settings, oidc, method, **request):
        sent.append((method, request["json"]))
        return True

    monkeypatch.setattr(notices, "_send", send)
    launch = {
        "launch": "job/1",
        "command": "dcm2niix",
        "project": "P1",
        "sessions": 12,
        "outcomes": {"complete": 11, "failed": 1},
    }
    assert asyncio.run(notices.runs_finished(Settings(), None, "jsmith", launch))
    method, body = sent[0]
    assert method == "POST"
    assert body["recipients"] == {"users": ["jsmith"]}
    assert body["category"] == notices.RUNS
    assert body["title"] == "dcm2niix finished on 12 sessions: 11 complete, 1 failed"
    assert body["link"] == "/runs?launch=job%2F1"
    assert body["detail"] == "In P1."
    asyncio.run(
        notices.runs_finished(
            Settings(), None, "jsmith", {**launch, "launch": "wf-9", "sessions": 1}
        )
    )
    assert sent[1][1]["link"] == "/runs"
    assert sent[1][1]["title"].startswith("dcm2niix finished on 1 session:")


class FakeNotices:
    """The run_notices table, as Store keeps it: each claimed notice, and whether it was sent."""

    def __init__(self):
        self.rows = {}

    async def run_notices(self, username, launches):
        return {
            launch
            for (user, launch), sent in self.rows.items()
            if user == username and launch in launches and sent
        }

    async def claim_run_notice(self, username, launch):
        if (username, launch) in self.rows:
            return False
        self.rows[(username, launch)] = False
        return True

    async def sent_run_notice(self, username, launch):
        self.rows[(username, launch)] = True

    async def release_run_notice(self, username, launch):
        if not self.rows.get((username, launch)):
            self.rows.pop((username, launch), None)


@pytest.fixture
def notify(monkeypatch, signed_in):
    """POSTs /api/process/notify for jsmith, whose launches A and B ended and one is going."""
    told = []
    delivers = [True]

    async def finished(settings, token, login, days, launches):
        assert (token, login, days) == ("jsmith", "jsmith", 7)
        return [{"launch": "A"}, {"launch": "B"}], 1

    async def runs_finished(settings, oidc, username, launch):
        told.append((username, launch["launch"]))
        return delivers[0]

    monkeypatch.setattr(process, "finished_launches", finished)
    monkeypatch.setattr(notices, "runs_finished", runs_finished)
    client = signed_in("jsmith", notifications_url="http://launchpad")
    client.app.state.lists = FakeNotices()

    def post():
        return client.post("/api/process/notify", json={}).json()

    return post, told, delivers, client


def test_each_ended_launch_is_told_once(notify):
    post, told, _, client = notify
    assert post() == {"pending": 1, "sent": 2}
    assert post() == {"pending": 1, "sent": 0}
    assert told == [("jsmith", "A"), ("jsmith", "B")]
    assert set(client.app.state.lists.rows.values()) == {True}


def test_a_notice_the_launchpad_refused_is_sent_again(notify):
    post, told, delivers, _ = notify
    delivers[0] = False
    assert post()["sent"] == 0
    delivers[0] = True
    assert post()["sent"] == 2
    assert len(told) == 4


def test_nothing_is_sent_without_notifications(monkeypatch, signed_in):
    called = []

    async def finished(*args):
        called.append(args)
        return [], 0

    monkeypatch.setattr(process, "finished_launches", finished)
    client = signed_in("jsmith")
    client.app.state.lists = FakeNotices()
    assert client.post("/api/process/notify", json={}).json() == {
        "pending": 0,
        "sent": 0,
    }
    assert called == []


def test_all_runs_answer_for_the_users_own_launches_by_default(monkeypatch, signed_in):
    asked = []

    async def all_runs(settings, token, login, mine, launches):
        asked.append((login, mine))
        return {"runs": [], "failed": []}

    monkeypatch.setattr(process, "all_runs", all_runs)
    client = signed_in("jane@wustl.edu")
    assert client.get("/api/process/runs").json() == {"runs": [], "failed": []}
    client.get("/api/process/runs", params={"mine": "false"})
    assert asked == [("jane_wustl.edu", True), ("jane_wustl.edu", False)]


DATABASE_URL = os.environ.get("DATA_EXPLORER_TEST_DATABASE_URL")


@pytest.mark.skipif(
    not DATABASE_URL, reason="DATA_EXPLORER_TEST_DATABASE_URL is not set"
)
def test_a_notice_is_claimed_once_until_sent_or_its_claim_runs_out():
    import psycopg

    with psycopg.connect(DATABASE_URL, autocommit=True) as conn:
        conn.execute("DROP SCHEMA public CASCADE")
        conn.execute("CREATE SCHEMA public")

    async def run():
        store = Store(DATABASE_URL)
        await store.open()
        out = {
            "first": await asyncio.gather(
                *(store.claim_run_notice("u", "L") for _ in range(5))
            )
        }
        out["told while claimed"] = await store.run_notices("u", ["L"])
        out["claimed again"] = await store.claim_run_notice("u", "L")
        async with store.connection() as conn:
            await conn.execute(
                "UPDATE run_notices SET claimed_at = now() - interval '1 hour'"
            )
        out["after a lost claim"] = await store.claim_run_notice("u", "L")
        await store.sent_run_notice("u", "L")
        out["told"] = await store.run_notices("u", ["L", "M"])
        async with store.connection() as conn:
            await conn.execute(
                "UPDATE run_notices SET claimed_at = now() - interval '1 hour'"
            )
        out["after sending"] = await store.claim_run_notice("u", "L")
        await store.release_run_notice("u", "L")
        out["after a release of a sent one"] = await store.run_notices("u", ["L"])
        out["other user"] = await store.claim_run_notice("v", "L")
        await store.release_run_notice("v", "L")
        out["after a release"] = await store.claim_run_notice("v", "L")
        await store.close()
        return out

    out = asyncio.run(run())
    assert sorted(out["first"]) == [False, False, False, False, True]
    assert out["told while claimed"] == set()
    assert out["claimed again"] is False
    assert out["after a lost claim"] is True
    assert out["told"] == {"L"}
    assert out["after sending"] is False
    assert out["after a release of a sent one"] == {"L"}
    assert out["other user"] and out["after a release"]


@pytest.mark.skipif(
    not DATABASE_URL, reason="DATA_EXPLORER_TEST_DATABASE_URL is not set"
)
def test_launch_ids_outlive_the_process_in_postgres(monkeypatch):
    import psycopg

    with psycopg.connect(DATABASE_URL, autocommit=True) as conn:
        conn.execute("DROP SCHEMA public CASCADE")
        conn.execute("CREATE SCHEMA public")
    seen = xnat_with(monkeypatch, [flow(1), flow(2)], jobs={"1": "A", "2": "A"})

    async def poll():
        store = Store(DATABASE_URL)
        await store.open()
        try:
            return await process.finished_launches(Settings(), "t", "jsmith", 7, store)
        finally:
            await store.close()

    for _ in range(2):
        done, going = asyncio.run(poll())
        assert ([d["launch"] for d in done], going) == (["A"], 0)
    assert [s for s in seen if str(s).startswith("workflow")] == [
        "workflow 1",
        "workflow 2",
    ]
