"""Runs across projects from the batch launch plugin's workflow listing, and the notice a user
gets once a launch of theirs has ended."""

import asyncio
import json
import os

import httpx
import pytest
from data_explorer_app import notices, process
from data_explorer_app.db import Database
from data_explorer_app.delivery import LaunchIds as KeptLaunchIds
from data_explorer_app.delivery import RunNotices
from data_explorer_app.settings import Settings
from fakexnat import FakeXnat, LaunchIds, install, mock_xnat
from fakexnat import User as XnatUser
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


def xnat_with(monkeypatch, flows, containers=None, jobs=None):
    """XNAT as `t`, an owner of P1, P2 and P3, sees it: the batch launch plugin lists `flows`,
    each project lists `containers[project]`, and each workflow's launch ID comes from `jobs`,
    where None fails the read."""
    owner = {p: "Owners" for p in ("P1", "P2", "P3")}
    fake = install(monkeypatch, FakeXnat([], {"t": XnatUser(set(owner), roles=owner)}))
    fake.workflows, fake.containers, fake.jobs = flows, containers or {}, jobs or {}
    return fake


def listings(fake) -> list[dict]:
    """What each request for a page of the plugin's listing asked."""
    return [json.loads(c[3]) for c in fake.calls if c[1] == "/xapi/workflows"]


def runs_read(fake) -> list[str]:
    """The projects whose runs were read, in turn."""
    return [c[1].split("/")[3] for c in fake.calls if c[1].endswith("/containers")]


def workflow_reads(fake) -> list[str]:
    return [c[1].rsplit("/", 1)[1] for c in fake.calls if "/workflows/" in c[1]]


def test_the_runs_page_asks_the_plugin_for_the_users_container_workflows(monkeypatch):
    fake = xnat_with(monkeypatch, [flow(1)])
    asyncio.run(process.workflows(Settings(), "t", "jsmith", True, 90))
    assert listings(fake)[0] == {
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
    assert "createUser" not in listings(fake)[1]["filters"]


def test_only_the_users_own_container_workflows_are_kept(monkeypatch):
    rows = [
        flow(1),
        flow(2, user="jsmith2"),
        flow(3, justification="Upload"),
        flow("x"),
    ]
    mock_xnat(
        monkeypatch,
        lambda request: httpx.Response(
            200, json=rows if json.loads(request.content)["page"] == 1 else []
        ),
    )
    found, cut = asyncio.run(process.workflows(Settings(), "t", "jsmith", True, 90))
    assert ([w["wfid"] for w in found], cut) == ([1], False)


def test_the_listing_is_read_page_by_page_until_a_short_page(monkeypatch):
    monkeypatch.setattr(process, "WORKFLOW_PAGE", 2)
    fake = xnat_with(monkeypatch, [flow(1), flow(2), flow(3)])
    found, cut = asyncio.run(process.workflows(Settings(), "t", "jsmith", True, 90))
    assert ([w["wfid"] for w in found], cut) == ([1, 2, 3], False)
    assert [b["page"] for b in listings(fake)] == [1, 2]


def test_a_listing_cut_at_its_last_page_says_so(monkeypatch):
    monkeypatch.setattr(process, "WORKFLOW_PAGE", 2)
    monkeypatch.setattr(process, "WORKFLOW_PAGES", 2)
    xnat_with(monkeypatch, [flow(n) for n in (5, 4, 3, 2, 1)])
    found, cut = asyncio.run(process.workflows(Settings(), "t", "jsmith", True, 90))
    assert ([w["wfid"] for w in found], cut) == ([5, 4, 3, 2], True)


def test_a_launch_the_listings_cut_may_split_is_still_going(monkeypatch):
    monkeypatch.setattr(process, "WORKFLOW_PAGE", 2)
    monkeypatch.setattr(process, "WORKFLOW_PAGES", 2)
    flows = [flow(5, session="E5")] + [flow(n, session=f"E{n}") for n in (4, 3, 2, 1)]
    xnat_with(
        monkeypatch,
        flows,
        {"P1": [container(c, c, session=f"E{c}") for c in (5, 4, 3, 2, 1)]},
        {"5": "B", "4": "B", "3": "A", "2": "A", "1": "A"},
    )
    done, going = asyncio.run(
        process.finished_launches(
            Settings(), "t", "jsmith", 7, LaunchIds(), nothing_told
        )
    )
    assert ([(d["launch"], d["sessions"]) for d in done], going) == ([("B", 2)], 1)
    found = asyncio.run(process.all_runs(Settings(), "t", "jsmith", True, LaunchIds()))
    assert found["truncated"] is True


@pytest.mark.parametrize("status", [404, 405])
def test_without_the_batch_launch_plugin_the_runs_page_says_so(monkeypatch, status):
    mock_xnat(monkeypatch, lambda request: httpx.Response(status))
    with pytest.raises(HTTPException) as exc:
        asyncio.run(process.workflows(Settings(), "t", "jsmith", True, 90))
    assert exc.value.status_code == 501
    assert exc.value.detail == process.NEEDS_PLUGIN


def test_runs_are_read_only_in_the_projects_the_workflows_name(monkeypatch):
    fake = xnat_with(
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
    assert sorted(runs_read(fake)) == ["P1", "P2"]
    assert sorted(workflow_reads(fake)) == ["11", "12"]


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
        process.finished_launches(
            Settings(), "t", "jsmith", 7, LaunchIds(), nothing_told
        )
    )
    assert going == 1
    assert [(d["launch"], d["sessions"], dict(d["outcomes"])) for d in done] == [
        ("A", 3, {"complete": 1, "failed": 1, "cancelled": 1})
    ]
    assert done[0]["command"] == "dcm2niix"


def test_a_run_without_a_launch_id_is_its_own_launch(monkeypatch):
    xnat_with(monkeypatch, [flow(7)])
    done, going = asyncio.run(
        process.finished_launches(
            Settings(), "t", "jsmith", 7, LaunchIds(), nothing_told
        )
    )
    assert (going, [d["launch"] for d in done]) == (0, ["wf-7"])


def test_a_launch_is_going_until_every_run_of_it_is_placed(monkeypatch):
    monkeypatch.setattr(process, "WORKFLOW_READS", 1)
    flows = [flow(n, session=f"E{n}") for n in (3, 2, 1)] + [
        flow(9, project="P2", session="E9")
    ]
    fake = xnat_with(monkeypatch, flows, jobs={"1": "A", "2": "A", "3": "A", "9": None})
    launches = LaunchIds()

    def poll():
        done, going = asyncio.run(
            process.finished_launches(
                Settings(), "t", "jsmith", 7, launches, nothing_told
            )
        )
        return [(d["launch"], d["sessions"]) for d in done], going

    assert poll() == ([], 2)
    assert poll() == ([], 2)
    assert poll() == ([("A", 3)], 1)
    polls = [poll() for _ in range(process.FAILED_READS + 1)]
    assert polls[-1] == ([("A", 3), ("wf-9", 1)], 0)
    assert all(going == 1 for _, going in polls[:-1])
    reads = workflow_reads(fake)
    assert sorted(set(reads)) == ["1", "2", "3", "9"]
    assert reads.count("9") == process.FAILED_READS


def test_a_launch_id_read_that_failed_is_read_again_before_its_notice(monkeypatch):
    fake = xnat_with(
        monkeypatch,
        [flow(2, session="E2"), flow(1, session="E1")],
        jobs={"1": "A", "2": None},
    )
    launches = LaunchIds()

    def poll():
        done, going = asyncio.run(
            process.finished_launches(
                Settings(), "t", "jsmith", 7, launches, nothing_told
            )
        )
        return [(d["launch"], d["sessions"]) for d in done], going

    assert poll() == ([], 1)
    fake.jobs["2"] = "A"
    assert poll() == ([("A", 2)], 0)
    assert workflow_reads(fake) == ["2", "1", "2"]


async def nothing_told(launches):
    return set()


def ended(
    monkeypatch, containers, flows=None, commands=None, told=nothing_told, down=None
):
    """The notices finished_launches gives for launch A, run as workflow 1 on E1 in P1, which
    the plugin lists as Failed."""
    fake = xnat_with(
        monkeypatch,
        flows or [flow(1, status="Failed", pipelineName="debug-session")],
        {"P1": containers},
        {"1": "A"},
    )
    fake.commands.update(commands or {})
    for what in down or ():
        if what == "commands":
            fake.commands_down = True
        else:
            fake.down_projects.add(what)
    done, going = asyncio.run(
        process.finished_launches(Settings(), "t", "jsmith", 7, LaunchIds(), told)
    )
    return done, going, fake


KILLED = {
    **container(11, 1, status="Failed"),
    "command-id": 7,
    "history": [
        {"status": "Created", "time-recorded": 1},
        {"status": "Running", "time-recorded": 2},
        {
            "status": "kill",
            "entity-type": "user",
            "entity-id": "jsmith",
            "time-recorded": 3,
        },
        {"status": "Failed", "time-recorded": 4},
    ],
}
DEBUG_FILE = {
    "7": {
        "id": 7,
        "xnat": [{"id": 4, "name": "debug-file-session", "label": "Debug - file"}],
    }
}


def test_a_cancelled_launchs_notice_says_cancelled_as_the_runs_page_does(monkeypatch):
    done, going, _ = ended(monkeypatch, [KILLED], commands=DEBUG_FILE)
    assert (going, [dict(d["outcomes"]) for d in done]) == (0, [{"cancelled": 1}])
    page = asyncio.run(process.all_runs(Settings(), "t", "jsmith", True, LaunchIds()))
    assert [(r["status"], r["outcome"]) for r in page["runs"]] == [
        ("Failed (Killed)", "cancelled")
    ]


def test_a_notice_names_the_command_as_the_runs_page_does(monkeypatch):
    done, _, _ = ended(monkeypatch, [KILLED], commands=DEBUG_FILE)
    assert done[0]["command"] == "Debug - file"
    without, _, _ = ended(monkeypatch, [])
    assert without[0]["command"] == "debug-session"


def test_a_notice_waits_while_xnat_fails_to_list_its_runs_or_name_its_command(
    monkeypatch,
):
    for down in (["P1"], ["commands"]):
        done, going, _ = ended(monkeypatch, [KILLED], commands=DEBUG_FILE, down=down)
        assert (done, going) == ([], 1)
    gone, _, _ = ended(monkeypatch, [KILLED])
    assert gone[0]["command"] == "debug-session"


def test_a_launch_whose_run_is_still_going_has_no_notice_yet(monkeypatch):
    finalizing = {**container(11, 1, status="Finalizing")}
    done, going, _ = ended(monkeypatch, [finalizing])
    assert (done, going) == ([], 1)


def test_runs_are_read_only_for_launches_not_told_of_yet(monkeypatch):
    async def told(launches):
        return set(launches)

    done, going, fake = ended(monkeypatch, [KILLED], told=told)
    assert (done, going, runs_read(fake)) == ([], 0, [])


def test_a_workflow_without_a_launch_id_is_read_once(monkeypatch):
    fake = xnat_with(monkeypatch, [flow(7)], {"P1": [container(11, 7)]})
    launches = LaunchIds()
    for _ in range(2):
        asyncio.run(
            process.finished_launches(
                Settings(), "t", "jsmith", 7, launches, nothing_told
            )
        )
        asyncio.run(process.runs(Settings(), "t", "P1", launches))
    assert workflow_reads(fake) == ["7"]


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
    """The run_notices table, as RunNotices keeps it: each claimed notice, and whether it was
    sent."""

    def __init__(self, checked=("jsmith",)):
        self.rows = {}
        self.checked = set(checked)

    async def first_check(self, username):
        if username in self.checked:
            return False
        self.checked.add(username)
        return True

    async def mark_told(self, username, launches):
        self.rows.update({(username, launch): True for launch in launches})

    async def told(self, username, launches):
        return {
            launch
            for (user, launch), sent in self.rows.items()
            if user == username and launch in launches and sent
        }

    async def claim(self, username, launch):
        if (username, launch) in self.rows:
            return False
        self.rows[(username, launch)] = False
        return True

    async def sent(self, username, launch):
        self.rows[(username, launch)] = True

    async def release(self, username, launch):
        if not self.rows.get((username, launch)):
            self.rows.pop((username, launch), None)


@pytest.fixture
def notify(monkeypatch, signed_in):
    """POSTs /api/process/notify for jsmith, whose launches A and B ended and one is going."""
    told = []
    delivers = [True]

    async def finished(settings, token, login, days, launches, already):
        assert (token, login, days) == ("jsmith", "jsmith", 7)
        sent = await already(["A", "B"])
        return [{"launch": k} for k in ("A", "B") if k not in sent], 1

    async def runs_finished(settings, oidc, username, launch):
        told.append((username, launch["launch"]))
        return delivers[0]

    monkeypatch.setattr(process, "finished_launches", finished)
    monkeypatch.setattr(notices, "runs_finished", runs_finished)
    client = signed_in("jsmith", notifications_url="http://launchpad")
    client.app.state.notices = FakeNotices()

    def post():
        return client.post("/api/process/notify", json={}).json()

    return post, told, delivers, client


def test_each_ended_launch_is_told_once(notify):
    post, told, _, client = notify
    assert post() == {"pending": 1, "sent": 2}
    assert post() == {"pending": 1, "sent": 0}
    assert told == [("jsmith", "A"), ("jsmith", "B")]
    assert set(client.app.state.notices.rows.values()) == {True}


def test_a_users_first_check_tells_nothing_of_launches_that_had_already_ended(notify):
    post, told, _, client = notify
    client.app.state.notices = FakeNotices(checked=())
    assert post() == {"pending": 1, "sent": 0}
    assert post() == {"pending": 1, "sent": 0}
    assert told == []
    assert client.app.state.notices.rows == {
        ("jsmith", "A"): True,
        ("jsmith", "B"): True,
    }


def test_without_the_plugin_nothing_is_pending_and_no_first_check_is_spent(
    monkeypatch, signed_in
):
    async def finished(*args):
        raise HTTPException(501, process.NEEDS_PLUGIN)

    monkeypatch.setattr(process, "finished_launches", finished)
    client = signed_in("jsmith", notifications_url="http://launchpad")
    client.app.state.notices = FakeNotices(checked=())
    answer = client.post("/api/process/notify", json={})
    assert (answer.status_code, answer.json()) == (200, {"pending": 0, "sent": 0})
    assert client.app.state.notices.checked == set()


def test_a_first_check_with_nothing_ended_is_still_the_first(monkeypatch, signed_in):
    async def finished(settings, token, login, days, launches, already):
        return [], 0

    monkeypatch.setattr(process, "finished_launches", finished)
    client = signed_in("jsmith", notifications_url="http://launchpad")
    client.app.state.notices = FakeNotices(checked=())
    client.post("/api/process/notify", json={})
    assert client.app.state.notices.checked == {"jsmith"}


def test_a_notice_the_launchpad_refused_is_sent_again(notify):
    post, told, delivers, _ = notify
    delivers[0] = False
    assert post() == {"pending": 3, "sent": 0}
    delivers[0] = True
    assert post() == {"pending": 1, "sent": 2}
    assert len(told) == 4


def test_a_notice_another_tab_is_sending_counts_as_pending(notify):
    post, told, _, client = notify
    client.app.state.notices.rows[("jsmith", "A")] = False
    assert post() == {"pending": 2, "sent": 1}
    assert told == [("jsmith", "B")]


def test_nothing_is_sent_without_notifications(monkeypatch, signed_in):
    called = []

    async def finished(*args):
        called.append(args)
        return [], 0

    monkeypatch.setattr(process, "finished_launches", finished)
    client = signed_in("jsmith")
    client.app.state.notices = FakeNotices()
    assert client.post("/api/process/notify", json={}).json() == {
        "pending": 0,
        "sent": 0,
    }
    assert called == []


def test_a_target_container_service_gave_up_on_before_a_run_is_told_with_xnats_reason(
    monkeypatch,
):
    fake = xnat_with(
        monkeypatch,
        [
            flow(11, session="E1", status="Failed (Command resolution)", details="No."),
            flow(12, session="E2", status="Failed", comments="c-12", details="Ran."),
            flow(13, session="E3", status="_Queued"),
            flow(14, session="E4", status="Failed (Staging)", details="Elsewhere."),
        ],
        jobs={"11": "bulk-1", "12": "bulk-1", "13": "bulk-1", "14": "bulk-2"},
    )
    found = asyncio.run(
        process.unstarted(Settings(), "t", "jsmith", {"bulk-1"}, LaunchIds())
    )
    assert found == [{"launch": "bulk-1", "session": "E1", "count": 1, "reason": "No."}]
    assert listings(fake)[0]["days"] == process.RUN_DAYS
    assert listings(fake)[0]["filters"]["createUser"]["like"] == "jsmith"
    assert sorted(workflow_reads(fake)) == ["11", "14"]


def test_each_session_counts_the_workflows_of_the_launch_xnat_gave_up_on(monkeypatch):
    xnat_with(
        monkeypatch,
        [
            flow(21, session="E1", status="Failed (Command resolution)", details="A."),
            flow(22, session="E1", status="_Queued"),
            flow(23, session="E2", status="Failed (Staging)", details="B."),
            flow(24, session="E2", status="Complete", comments="c-24"),
            flow(25, session="E3", status="Failed (JMS)", details=""),
            flow(26, session="E3", status="Failed (Queue)", details="Queued too long."),
            flow(27, session="E4", status="Failed (Staging)"),
            flow(28, session="E5", status="Failed (Staging)", details="C."),
            flow(29, session="E5", status="_Queued"),
        ],
        jobs={**{str(w): "bulk-1" for w in range(21, 29)}, "29": "bulk-9"},
    )
    found = asyncio.run(
        process.unstarted(Settings(), "t", "jsmith", {"bulk-1"}, LaunchIds())
    )
    assert found == [
        {"launch": "bulk-1", "session": "E1", "count": 1, "reason": "A."},
        {"launch": "bulk-1", "session": "E2", "count": 1, "reason": "B."},
        {"launch": "bulk-1", "session": "E3", "count": 2, "reason": "Queued too long."},
        {"launch": "bulk-1", "session": "E4", "count": 1, "reason": "Failed (Staging)"},
        {"launch": "bulk-1", "session": "E5", "count": 1, "reason": "C."},
    ]


def test_a_workflow_whose_launch_id_isnt_read_is_counted_later(monkeypatch):
    xnat_with(
        monkeypatch,
        [
            flow(31, session="E1", status="Failed (Staging)", details="X."),
            flow(32, session="E1", status="Failed (Staging)", details="Y."),
        ],
        jobs={"31": "bulk-1", "32": None},
    )
    found = asyncio.run(
        process.unstarted(Settings(), "t", "jsmith", {"bulk-1"}, LaunchIds())
    )
    assert found == [{"launch": "bulk-1", "session": "E1", "count": 1, "reason": "X."}]


def test_unstarted_answers_for_the_users_own_launches(monkeypatch, signed_in):
    asked = []

    async def unstarted(settings, token, login, wanted, launches):
        asked.append((login, wanted))
        return [{"launch": "bulk-1", "session": "E1", "reason": "No."}]

    monkeypatch.setattr(process, "unstarted", unstarted)
    client = signed_in("jane@wustl.edu")
    found = client.get("/api/process/unstarted", params={"launch": ["bulk-1", "b-2"]})
    assert found.json() == {
        "unstarted": [{"launch": "bulk-1", "session": "E1", "reason": "No."}]
    }
    assert asked == [("jane_wustl.edu", {"bulk-1", "b-2"})]
    assert client.get("/api/process/unstarted").json() == {"unstarted": []}
    assert len(asked) == 1
    many = [f"bulk-{n}" for n in range(process.MAX_LAUNCH + 1)]
    assert (
        client.get("/api/process/unstarted", params={"launch": many}).status_code == 400
    )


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
        db = Database(DATABASE_URL)
        await db.open()
        store = RunNotices(db)
        out = {
            "first": await asyncio.gather(*(store.claim("u", "L") for _ in range(5)))
        }
        out["told while claimed"] = await store.told("u", ["L"])
        out["claimed again"] = await store.claim("u", "L")
        async with db.connection() as conn:
            await conn.execute(
                "UPDATE run_notices SET claimed_at = now() - interval '1 hour'"
            )
        out["after a lost claim"] = await store.claim("u", "L")
        await store.sent("u", "L")
        out["told"] = await store.told("u", ["L", "M"])
        async with db.connection() as conn:
            await conn.execute(
                "UPDATE run_notices SET claimed_at = now() - interval '1 hour'"
            )
        out["after sending"] = await store.claim("u", "L")
        await store.release("u", "L")
        out["after a release of a sent one"] = await store.told("u", ["L"])
        out["other user"] = await store.claim("v", "L")
        await store.release("v", "L")
        out["after a release"] = await store.claim("v", "L")
        out["first checks"] = await asyncio.gather(
            *(store.first_check("w") for _ in range(3))
        )
        out["checked again"] = await store.first_check("w")
        await store.mark_told("w", ["L", "M"])
        out["marked"] = await store.told("w", ["L", "M", "N"])
        await db.close()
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
    assert sorted(out["first checks"]) == [False, False, True]
    assert out["checked again"] is False
    assert out["marked"] == {"L", "M"}


@pytest.mark.skipif(
    not DATABASE_URL, reason="DATA_EXPLORER_TEST_DATABASE_URL is not set"
)
def test_postgres_keeps_launch_ids_and_gives_up_on_a_workflow_it_cant_read():
    import psycopg

    with psycopg.connect(DATABASE_URL, autocommit=True) as conn:
        conn.execute("DROP SCHEMA public CASCADE")
        conn.execute("CREATE SCHEMA public")

    async def run():
        db = Database(DATABASE_URL)
        await db.open()
        kept = KeptLaunchIds(db)
        try:
            await kept.keep_launch_ids({"1": None, "2": None, "3": None, "4": ""})
            out = {"after one failure": await kept.launch_ids(["1", "2", "3", "4"])}
            await kept.keep_launch_ids({"1": "A"})
            for _ in range(process.FAILED_READS - 1):
                await kept.keep_launch_ids({"2": None})
            async with db.connection() as conn:
                await conn.execute(
                    "UPDATE workflow_launches SET first_failed_at = now() - interval '25 hours'"
                    " WHERE workflow = '3'"
                )
            out["later"] = await kept.launch_ids(["1", "2", "3", "4"])
            async with db.connection() as conn:
                await conn.execute(
                    "UPDATE workflow_launches SET read_at = now() - interval '119 days'"
                )
            await kept.launch_ids(["1"])
            async with db.connection() as conn:
                await conn.execute(
                    "UPDATE workflow_launches SET read_at = read_at - interval '2 days'"
                )
            await kept.keep_launch_ids({"9": "B"})
            out["still asked about"] = await kept.launch_ids(["1", "2", "9"])
            return out
        finally:
            await db.close()

    out = asyncio.run(run())
    assert out["after one failure"] == {"4": ""}
    assert out["later"] == {"1": "A", "2": "", "3": "", "4": ""}
    assert out["still asked about"] == {"1": "A", "9": "B"}


@pytest.mark.skipif(
    not DATABASE_URL, reason="DATA_EXPLORER_TEST_DATABASE_URL is not set"
)
def test_launch_ids_outlive_the_process_in_postgres(monkeypatch):
    import psycopg

    with psycopg.connect(DATABASE_URL, autocommit=True) as conn:
        conn.execute("DROP SCHEMA public CASCADE")
        conn.execute("CREATE SCHEMA public")
    fake = xnat_with(monkeypatch, [flow(1), flow(2)], jobs={"1": "A", "2": "A"})

    async def poll():
        db = Database(DATABASE_URL)
        await db.open()
        try:
            return await process.finished_launches(
                Settings(), "t", "jsmith", 7, KeptLaunchIds(db), nothing_told
            )
        finally:
            await db.close()

    for _ in range(2):
        done, going = asyncio.run(poll())
        assert ([d["launch"] for d in done], going) == (["A"], 0)
    assert workflow_reads(fake) == ["1", "2"]
