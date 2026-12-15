"""Container Service launches: the user's found from the batch launch plugin's workflow listing,
their targets read from XNAT's workflows by launch ID, runs across projects, and the notice a
user gets once a launch of theirs has ended."""

import asyncio
import json
import os
from datetime import date, timedelta

import httpx
import pytest
from data_explorer_app import notices, process
from data_explorer_app.db import Database
from data_explorer_app.delivery import RunNotices
from data_explorer_app.settings import Settings
from fakexnat import FakeXnat, install, mock_xnat
from fakexnat import User as XnatUser
from fastapi import HTTPException

TODAY = date.today().isoformat() + " 10:00:00.0"


def flow(
    wfid,
    project="P1",
    session="E1",
    user="jsmith",
    status="Complete",
    launch="",
    made=True,
    **more,
):
    """One of Container Service's workflows: a target of launch `launch`, with a container
    unless `made` is false."""
    return {
        "wfid": wfid,
        "id": session,
        "externalId": project,
        "pipelineName": "dcm2niix",
        "justification": "Container launch",
        "status": status,
        "login": user,
        "jobID": launch,
        "comments": f"c{wfid}" if made else "",
        "launchTime": TODAY,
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


@pytest.fixture(autouse=True)
def fresh_searches(monkeypatch):
    """Every test searches XNAT afresh, not from another test's memo."""
    monkeypatch.setattr(process, "_SEARCHED", process.search.Memo(process.SEARCH_FRESH))


def xnat_with(monkeypatch, flows, containers=None):
    """XNAT as `t`, an owner of P1, P2 and P3, sees it, with Container Service's workflows
    `flows` and each project's runs `containers[project]`."""
    owner = {p: "Owners" for p in ("P1", "P2", "P3")}
    fake = install(monkeypatch, FakeXnat([], {"t": XnatUser(set(owner), roles=owner)}))
    fake.workflows, fake.containers = flows, containers or {}
    return fake


def searches(fake) -> list[str]:
    """The body of each workflow search XNAT was asked for."""
    return [
        c[3]
        for c in fake.calls
        if c[1] == "/data/search" and "wrk:workflowData" in c[3]
    ]


def listings(fake) -> list[dict]:
    """What each request for a page of the plugin's listing asked."""
    return [json.loads(c[3]) for c in fake.calls if c[1] == "/xapi/workflows"]


def runs_read(fake) -> list[str]:
    """The projects whose runs were read, in turn."""
    return [c[1].split("/")[3] for c in fake.calls if c[1].endswith("/containers")]


def test_workflows_are_the_callers_own_or_in_the_projects_given(monkeypatch):
    fake = xnat_with(
        monkeypatch,
        [
            flow(1),
            flow(2, project="PX"),
            flow(3, user="jsmith2"),
            flow(4, user="mlin", project="P2"),
            flow(5, justification="Upload"),
        ],
    )
    mine = asyncio.run(process.launch_workflows(Settings(), "t", login="jsmith"))
    assert sorted(w["workflow"] for w in mine) == ["1", "2"]
    assert "meta/insert_user/login" in searches(fake)[0]
    shared = asyncio.run(
        process.launch_workflows(Settings(), "t", projects=["P1", "P2"])
    )
    assert sorted(w["workflow"] for w in shared) == ["1", "3", "4"]
    assert "ExternalID" in searches(fake)[1]
    assert asyncio.run(process.launch_workflows(Settings(), "t", projects=[])) == []
    with pytest.raises(ValueError):
        asyncio.run(process.launch_workflows(Settings(), "t"))


def test_a_launch_is_read_whole_by_its_launch_id_however_many_are_asked(monkeypatch):
    monkeypatch.setattr(process, "IDS_PER_SEARCH", 2)
    old = (date.today() - timedelta(days=400)).isoformat() + " 10:00:00.0"
    fake = xnat_with(
        monkeypatch,
        [
            flow(n, launch=f"L{n % 3}", launchTime=old if n == 1 else TODAY)
            for n in range(1, 10)
        ],
    )
    found = asyncio.run(
        process.launch_workflows(
            Settings(), "t", login="jsmith", launches=["L0", "L1", "L2"]
        )
    )
    assert sorted(int(w["workflow"]) for w in found) == list(range(1, 10))
    assert len(searches(fake)) == 2


def test_a_launch_is_read_by_its_sessions_where_they_are_known_and_once_for_a_while(
    monkeypatch,
):
    fake = xnat_with(
        monkeypatch,
        [
            flow(1, launch="L1"),
            flow(2, session="E2", launch="L1"),
            flow(3, launch="L2"),
        ],
    )

    def read(sessions=None):
        return asyncio.run(
            process.launch_targets(
                Settings(), "t", ["L1"], sessions=sessions, login="jsmith"
            )
        )

    assert [t["session"] for t in read(["E1"])] == ["E1"]
    assert (
        "<xdat:schema_field>wrk:workflowData/ID</xdat:schema_field>"
        in searches(fake)[0]
    )
    read(["E1"])
    assert len(searches(fake)) == 1
    assert [t["session"] for t in read()] == ["E1", "E2"]
    assert len(searches(fake)) == 2


def test_each_target_of_a_launch_says_where_it_stands(monkeypatch):
    xnat_with(
        monkeypatch,
        [
            flow(
                11,
                launch="L1",
                status="Failed (Command resolution)",
                made=False,
                details="No.",
            ),
            flow(12, launch="L1", session="E2", status="Running"),
            flow(13, launch="L1", session="E3", status="_Queued", made=False),
            flow(14, launch="L1", session="E4", status="Complete"),
            flow(15, launch="L1", session="E5", status="Failed (Staging)", made=False),
            flow(16, launch="L2", session="E6"),
        ],
    )
    found = asyncio.run(process.launch_targets(Settings(), "t", ["L1"], login="jsmith"))
    assert [
        (t["session"], t["phase"], t["outcome"], t["made"], t["reason"]) for t in found
    ] == [
        ("E1", "final", "failed", False, "No."),
        ("E2", "live", None, True, ""),
        ("E3", "live", None, False, ""),
        ("E4", "final", "complete", True, ""),
        ("E5", "final", "failed", False, "Failed (Staging)"),
    ]
    assert {t["launch"] for t in found} == {"L1"}


def test_launches_answer_for_the_callers_own_or_their_readable_projects(
    monkeypatch, signed_in, readable
):
    readable({"jane@wustl.edu": {"E1": "P1"}})
    asked = []

    async def launch_targets(
        settings, token, launches, sessions=None, login=None, projects=None
    ):
        asked.append((launches, login, projects, sessions))
        return []

    monkeypatch.setattr(process, "launch_targets", launch_targets)
    client = signed_in("jane@wustl.edu")
    url = "/api/process/launches"
    found = client.post(url, json={"launches": ["bulk-1", "b'2"], "sessions": ["E1"]})
    assert found.json() == {"targets": []}
    assert asked[0] == (["bulk-1", "b'2"], "jane_wustl.edu", None, ["E1"])
    client.post(url, json={"launches": ["b3"], "mine": False})
    assert asked[1] == (["b3"], None, ("P1",), None)
    assert client.post(url, json={"launches": []}).json() == {"targets": []}
    assert len(asked) == 2
    many = [f"bulk-{n}" for n in range(process.MAX_LAUNCH + 1)]
    for body in (
        {"launches": many},
        {"launches": ["a\x00b"]},
        {"launches": ["b"], "sessions": ["../x"]},
    ):
        assert client.post(url, json=body).status_code in (400, 422)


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
        {"wfid": 1, "justification": "Container launch", "createUser": "jsmith"},
        {"wfid": 2, "justification": "Container launch", "createUser": "jsmith2"},
        {"wfid": 3, "justification": "Upload", "createUser": "jsmith"},
        {"wfid": "x", "justification": "Container launch", "createUser": "jsmith"},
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
    assert ([w["wfid"] for w in found], cut) == ([3, 2, 1], False)
    assert [b["page"] for b in listings(fake)] == [1, 2]


def test_a_listing_cut_at_its_last_page_says_so(monkeypatch):
    monkeypatch.setattr(process, "WORKFLOW_PAGE", 2)
    monkeypatch.setattr(process, "WORKFLOW_PAGES", 2)
    xnat_with(monkeypatch, [flow(n) for n in (5, 4, 3, 2, 1)])
    found, cut = asyncio.run(process.workflows(Settings(), "t", "jsmith", True, 90))
    assert ([w["wfid"] for w in found], cut) == ([5, 4, 3, 2], True)
    runs = asyncio.run(process.all_runs(Settings(), "t", "jsmith", True, ()))
    assert runs["truncated"] is True


def test_a_launch_the_listings_cut_splits_is_read_whole(monkeypatch):
    monkeypatch.setattr(process, "WORKFLOW_PAGE", 2)
    monkeypatch.setattr(process, "WORKFLOW_PAGES", 2)
    flows = [flow(n, session=f"E{n}", launch="B") for n in (5, 4)] + [
        flow(n, session=f"E{n}", launch="A", status="Running" if n == 1 else "Complete")
        for n in (3, 2, 1)
    ]
    xnat_with(
        monkeypatch,
        flows,
        {"P1": [container(c, c, session=f"E{c}") for c in (5, 4, 3, 2)]},
    )
    done, going = asyncio.run(
        process.finished_launches(Settings(), "t", "jsmith", 7, nothing_told)
    )
    assert ([(d["launch"], d["sessions"]) for d in done], going) == ([("B", 2)], 1)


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
        [flow(11, "P1", launch="job-a"), flow(12, "P2", session="E2", launch="job-b")],
        {
            "P1": [container(1, 11), container(2, 99)],
            "P2": [container(3, 12, session="E2")],
            "P3": [container(4, 13)],
        },
    )
    found = asyncio.run(process.all_runs(Settings(), "t", "jsmith", True, ()))
    assert [(r["id"], r["project"], r["launch"]) for r in found["runs"]] == [
        (1, "P1", "job-a"),
        (3, "P2", "job-b"),
    ]
    assert found["failed"] == []
    assert sorted(runs_read(fake)) == ["P1", "P2"]
    assert len(listings(fake)) == 1
    [search] = searches(fake)
    assert "WRK_WORKFLOWDATA_ID" in search and ">11<" in search and ">12<" in search


def test_everyones_runs_are_those_of_the_readable_projects(monkeypatch):
    xnat_with(
        monkeypatch,
        [
            flow(11, "P1", launch="job-a", user="mlin"),
            flow(12, "PX", session="E2", launch="job-b", user="mlin"),
        ],
        {"P1": [container(1, 11, user="mlin")], "PX": [container(3, 12)]},
    )
    found = asyncio.run(process.all_runs(Settings(), "t", "jsmith", False, ("P1",)))
    assert [(r["id"], r["project"]) for r in found["runs"]] == [(1, "P1")]


def test_a_project_xnat_does_not_list_is_named(monkeypatch):
    xnat_with(
        monkeypatch,
        [flow(11, "P1"), flow(12, "P2")],
        {"P1": [container(1, 11)]},
    )
    real = process.runs

    async def runs(settings, token, project, only=None):
        if project == "P2":
            raise HTTPException(502, "XNAT answered 502.")
        return await real(settings, token, project, only)

    monkeypatch.setattr(process, "runs", runs)
    found = asyncio.run(process.all_runs(Settings(), "t", "jsmith", True, ()))
    assert [r["id"] for r in found["runs"]] == [1]
    assert found["failed"] == ["P2"]


def test_a_launch_ends_when_every_run_has(monkeypatch):
    xnat_with(
        monkeypatch,
        [
            flow(1, session="E1", status="Complete", launch="A"),
            flow(2, session="E2", status="Failed", launch="A"),
            flow(3, session="E3", status="Killed", launch="A"),
            flow(4, session="E4", status="Running", launch="B"),
            flow(5, session="E5", status="Complete", launch="B"),
        ],
    )
    done, going = asyncio.run(
        process.finished_launches(Settings(), "t", "jsmith", 7, nothing_told)
    )
    assert going == 1
    assert [(d["launch"], d["sessions"], dict(d["outcomes"])) for d in done] == [
        ("A", 3, {"complete": 1, "failed": 1, "cancelled": 1})
    ]
    assert done[0]["command"] == "dcm2niix"


def test_a_launch_is_whole_though_it_began_before_the_days_looked_at(monkeypatch):
    old = (date.today() - timedelta(days=30)).isoformat() + " 10:00:00.0"
    xnat_with(
        monkeypatch,
        [
            flow(1, session="E1", status="Complete", launch="A"),
            flow(2, session="E2", status="Running", launch="A", launchTime=old),
        ],
    )
    done, going = asyncio.run(
        process.finished_launches(Settings(), "t", "jsmith", 7, nothing_told)
    )
    assert (done, going) == ([], 1)


def test_only_launches_not_told_of_yet_are_read_whole(monkeypatch):
    fake = xnat_with(
        monkeypatch,
        [
            flow(1, session="E1", launch="told-A"),
            flow(2, session="E2", launch="new-B"),
        ],
    )

    async def told(launches):
        return {"told-A"} & set(launches)

    done, going = asyncio.run(
        process.finished_launches(Settings(), "t", "jsmith", 7, told)
    )
    assert ([d["launch"] for d in done], going) == (["new-B"], 0)
    whole = [b for b in searches(fake) if "-A<" in b or "-B<" in b]
    assert len(whole) == 1 and "new-B<" in whole[0] and "told-A<" not in whole[0]


def test_a_run_without_a_launch_id_is_its_own_launch(monkeypatch):
    xnat_with(monkeypatch, [flow(7)])
    done, going = asyncio.run(
        process.finished_launches(Settings(), "t", "jsmith", 7, nothing_told)
    )
    assert (going, [d["launch"] for d in done]) == (0, ["wf-7"])


async def nothing_told(launches):
    return set()


def ended(
    monkeypatch, containers, flows=None, commands=None, told=nothing_told, down=None
):
    """The notices finished_launches gives for launch A, run as workflow 1 on E1 in P1, which
    the plugin lists as Failed."""
    fake = xnat_with(
        monkeypatch,
        flows or [flow(1, status="Failed", pipelineName="debug-session", launch="A")],
        {"P1": containers},
    )
    fake.commands.update(commands or {})
    for what in down or ():
        if what == "commands":
            fake.commands_down = True
        else:
            fake.down_projects.add(what)
    done, going = asyncio.run(
        process.finished_launches(Settings(), "t", "jsmith", 7, told)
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
    page = asyncio.run(process.all_runs(Settings(), "t", "jsmith", True, ()))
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


def test_the_finished_notice_counts_the_runs_and_links_to_the_launch(monkeypatch):
    sent = []

    async def send(settings, oidc, method, **request):
        sent.append((method, request["json"]))
        return "sent"

    monkeypatch.setattr(notices, "_deliver", send)
    launch = {
        "launch": "job/1",
        "command": "dcm2niix",
        "project": "P1",
        "sessions": 12,
        "outcomes": {"complete": 11, "failed": 1},
    }
    assert (
        asyncio.run(notices.runs_finished(Settings(), None, "jsmith", launch)) == "sent"
    )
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
        self.refusals = {}

    async def refused(self, username, launch):
        n = self.refusals[(username, launch)] = (
            self.refusals.get((username, launch), 0) + 1
        )
        self.rows.pop((username, launch), None)
        return n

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

    async def finished(settings, token, login, days, already):
        assert (token, login, days) == ("jsmith", "jsmith", 7)
        sent = await already(["A", "B"])
        return [{"launch": k} for k in ("A", "B") if k not in sent], 1

    async def runs_finished(settings, oidc, username, launch):
        told.append((username, launch["launch"]))
        return (
            delivers[0]
            if isinstance(delivers[0], str)
            else ("sent" if delivers[0] else "failed")
        )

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
    async def finished(settings, token, login, days, already):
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


def test_a_notice_the_launchpad_keeps_refusing_is_given_up_and_logged_once(
    notify, caplog
):
    post, told, delivers, client = notify
    delivers[0] = "refused"
    with caplog.at_level("WARNING", logger="data_explorer_app.routes.process"):
        answers = [post() for _ in range(notices.REFUSALS + 1)]
    assert [a["pending"] for a in answers] == [3] * (notices.REFUSALS - 1) + [1, 1]
    assert client.app.state.notices.rows == {
        ("jsmith", "A"): True,
        ("jsmith", "B"): True,
    }
    assert len(told) == 2 * notices.REFUSALS
    assert caplog.text.count("gave up") == 2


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


def test_all_runs_answer_for_the_users_own_launches_by_default(
    monkeypatch, signed_in, readable
):
    readable({"jane@wustl.edu": {"E1": "P1"}})
    asked = []

    async def all_runs(settings, token, login, mine, projects):
        asked.append((login, mine, projects))
        return {"runs": [], "failed": []}

    monkeypatch.setattr(process, "all_runs", all_runs)
    client = signed_in("jane@wustl.edu")
    assert client.get("/api/process/runs").json() == {"runs": [], "failed": []}
    client.get("/api/process/runs", params={"mine": "false"})
    assert asked == [("jane_wustl.edu", True, ()), ("jane_wustl.edu", False, ("P1",))]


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
        await store.claim("w", "R")
        out["refusals"] = [await store.refused("w", "R")]
        out["claimed after a refusal"] = await store.claim("w", "R")
        out["refusals"].append(await store.refused("w", "R"))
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
    assert out["refusals"] == [1, 2] and out["claimed after a refusal"] is True
    assert out["marked"] == {"L", "M"}
