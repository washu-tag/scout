"""Container Service launches from the batch launch plugin's workflow listing: the user's, each
one's targets, runs across projects, and the notice a user gets once a launch of theirs has
ended."""

import asyncio
import json
import os
from datetime import UTC, date, datetime, timedelta

import httpx
import pytest
from data_explorer_app import notices, process, projects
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


def xnat_with(monkeypatch, flows, containers=None):
    """XNAT as `t`, an owner of P1, P2 and P3, sees it, with Container Service's workflows
    `flows` and each project's runs `containers[project]`."""
    owner = {p: "Owners" for p in ("P1", "P2", "P3")}
    fake = install(monkeypatch, FakeXnat([], {"t": XnatUser(set(owner), roles=owner)}))
    fake.workflows, fake.containers = flows, containers or {}
    return fake


def listings(fake) -> list[dict]:
    """What each request for a page of the plugin's listing asked."""
    return [json.loads(c[3]) for c in fake.calls if c[1] == "/xapi/workflows"]


def runs_read(fake) -> list[str]:
    """The projects whose runs were read, in turn."""
    return [c[1].split("/")[3] for c in fake.calls if c[1].endswith("/containers")]


def test_a_launch_is_read_from_the_listing_of_its_launch_id_once_for_a_while(
    monkeypatch,
):
    fake = xnat_with(
        monkeypatch,
        [
            flow(1, launch="bulk-1"),
            flow(2, session="E2", launch="bulk-1", user="mlin"),
            flow(3, launch="bulk-12"),
            flow(4, launch="bulk-o'brien-7"),
            flow(5, project="PX", launch="bulk-1"),
        ],
    )

    def read(launches):
        return asyncio.run(process.launch_targets(Settings(), "t", launches, 90))

    found = read(["bulk-1", "bulk-o'brien-7"])
    assert [(t["launch"], t["workflow"]) for t in found] == [
        ("bulk-1", "1"),
        ("bulk-1", "2"),
        ("bulk-o'brien-7", "4"),
    ]
    asked = [b["filters"] for b in listings(fake)]
    assert [f["jobId"]["like"] for f in asked] == ["bulk-1", "brien-7"]
    assert all("createUser" not in f for f in asked)
    assert {b["days"] for b in listings(fake)} == {process.RUN_DAYS}
    read(["bulk-1"])
    assert len(listings(fake)) == 2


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
    found = asyncio.run(process.launch_targets(Settings(), "t", ["L1"], 90))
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


def test_launches_answer_with_the_targets_of_the_launches_asked(monkeypatch, signed_in):
    asked = []

    async def launch_targets(settings, token, launches, days):
        asked.append((token, launches, days))
        return []

    monkeypatch.setattr(process, "launch_targets", launch_targets)
    client = signed_in("jane@wustl.edu")
    url = "/api/process/launches"
    one, two = "bulk-jane_wustl.edu1765800000000123", "bulk-mlin17658000000007"
    found = client.post(url, json={"launches": [one, two, one]})
    assert found.json() == {"targets": [], "fromHere": {}}
    assert asked == [("jane@wustl.edu", [one, two], process.RUN_DAYS)]
    old = (datetime.now(UTC) - timedelta(days=200, hours=3)).isoformat()
    client.post(url, json={"launches": [one], "since": old})
    soon = (datetime.now(UTC) + timedelta(hours=1)).isoformat()
    client.post(url, json={"launches": [one], "since": soon})
    assert [a[2] for a in asked[1:]] == [202, 1]
    assert client.post(url, json={"launches": []}).json() == {
        "targets": [],
        "fromHere": {},
    }
    assert len(asked) == 3
    many = [f"bulk-u{17658000000000 + n}" for n in range(process.LOOKUP_LAUNCHES + 1)]
    for body in (
        {"launches": many},
        {"launches": [one], "since": "yesterday"},
    ):
        assert client.post(url, json=body).status_code in (400, 422)
    for bad in (
        "-",
        "_",
        "bulk-",
        "bulk-x123",
        "a\x00b",
        "",
        "'+'",
        "bulk-o'b17658000000001",
    ):
        assert client.post(url, json={"launches": [bad]}).status_code == 400, bad
    assert len(asked) == 3


def test_a_launch_id_reads_only_its_own_workflows(monkeypatch):
    mine, longer = "bulk-jsmith17658000000001", "bulk-jsmith176580000000012"
    fake = xnat_with(
        monkeypatch,
        [flow(1, launch=mine), flow(2, session="E2", launch=longer)],
    )
    found = asyncio.run(process.launch_targets(Settings(), "t", [mine], 90))
    assert [t["workflow"] for t in found] == ["1"]
    assert [b["filters"]["jobId"]["like"] for b in listings(fake)] == [mine]


def test_a_launch_is_read_back_as_far_as_it_is_old(monkeypatch):
    old = (date.today() - timedelta(days=200)).isoformat() + " 10:00:00.0"
    fake = xnat_with(monkeypatch, [flow(1, launch="bulk-1", launchTime=old)])
    assert asyncio.run(process.launch_targets(Settings(), "t", ["bulk-1"], 90)) == []
    found = asyncio.run(process.launch_targets(Settings(), "t", ["bulk-1"], 202))
    assert [t["workflow"] for t in found] == ["1"]
    assert [b["days"] for b in listings(fake)] == [90, 202]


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
    runs = asyncio.run(process.all_runs(Settings(), "t", "jsmith", True))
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
    done, going, _ = asyncio.run(
        process.finished_launches(
            Settings(), "t", "jsmith", 7, nothing_told, nothing_made
        )
    )
    assert ([(d["launch"], d["sessions"]) for d in done], going) == ([("B", 2)], 1)


def test_a_launchs_listing_is_read_to_its_end_past_the_cut(monkeypatch):
    monkeypatch.setattr(process, "WORKFLOW_PAGE", 2)
    monkeypatch.setattr(process, "WORKFLOW_PAGES", 2)
    fake = xnat_with(
        monkeypatch,
        [flow(n, session=f"E{n}", launch="bulk-1") for n in range(1, 8)],
    )
    found = asyncio.run(process.launch_targets(Settings(), "t", ["bulk-1"], 90))
    assert sorted(int(t["workflow"]) for t in found) == list(range(1, 8))
    assert [b["page"] for b in listings(fake)] == [1, 2, 3, 4]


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
    found = asyncio.run(process.all_runs(Settings(), "t", "jsmith", True))
    assert [(r["id"], r["project"], r["launch"]) for r in found["runs"]] == [
        (1, "P1", "job-a"),
        (3, "P2", "job-b"),
    ]
    assert found["failed"] == []
    assert sorted(runs_read(fake)) == ["P1", "P2"]
    assert len(listings(fake)) == 1
    assert not [c for c in fake.calls if c[1] == "/data/search"]


def test_the_runs_listing_names_every_workflow_including_those_without_a_run(
    monkeypatch,
):
    xnat_with(
        monkeypatch,
        [
            flow(11, "P1", launch="job-a"),
            flow(12, "P1", "E2", launch="job-a", status="Failed (Staging)", made=False),
        ],
        {"P1": [container(1, 11)]},
    )
    found = asyncio.run(process.all_runs(Settings(), "t", "jsmith", True))
    assert [r["id"] for r in found["runs"]] == [1]
    assert [
        (t["workflow"], t["launch"], t["session"], t["phase"], t["made"], t["user"])
        for t in found["targets"]
    ] == [
        ("11", "job-a", "E1", "final", True, "jsmith"),
        ("12", "job-a", "E2", "final", False, "jsmith"),
    ]
    assert found["targets"][1]["reason"] == "Failed (Staging)"


def test_everyones_runs_are_those_the_listing_shows(monkeypatch):
    fake = xnat_with(
        monkeypatch,
        [
            flow(11, "P1", launch="job-a", user="mlin"),
            flow(12, "PX", session="E2", launch="job-b", user="mlin"),
        ],
        {"P1": [container(1, 11, user="mlin")], "PX": [container(3, 12)]},
    )
    found = asyncio.run(process.all_runs(Settings(), "t", "jsmith", False))
    assert [(r["id"], r["project"], r["launch"]) for r in found["runs"]] == [
        (1, "P1", "job-a")
    ]
    assert "createUser" not in listings(fake)[0]["filters"]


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
    found = asyncio.run(process.all_runs(Settings(), "t", "jsmith", True))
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
    done, going, _ = asyncio.run(
        process.finished_launches(
            Settings(), "t", "jsmith", 7, nothing_told, nothing_made
        )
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
    done, going, _ = asyncio.run(
        process.finished_launches(
            Settings(), "t", "jsmith", 7, nothing_told, nothing_made
        )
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

    done, going, _ = asyncio.run(
        process.finished_launches(Settings(), "t", "jsmith", 7, told, nothing_made)
    )
    assert ([d["launch"] for d in done], going) == (["new-B"], 0)
    whole = [
        b["filters"]["jobId"]["like"] for b in listings(fake) if "jobId" in b["filters"]
    ]
    assert whole == ["new-B"]


def test_a_notice_check_reads_xnat_a_few_at_a_time_however_many_launches(monkeypatch):
    fake = xnat_with(
        monkeypatch,
        [flow(n, session=f"E{n}", launch=f"bulk-{n}") for n in range(1, 41)],
        {"P1": [container(n, n, session=f"E{n}") for n in range(1, 41)]},
    )
    going = most = 0

    async def handler(request):
        nonlocal going, most
        going += 1
        most = max(most, going)
        await asyncio.sleep(0.005)
        going -= 1
        return fake.handle(request)

    mock_xnat(monkeypatch, handler)
    done, _, _ = asyncio.run(
        process.finished_launches(
            Settings(), "t", "jsmith", 7, nothing_told, nothing_made
        )
    )
    assert len(done) == 40 and len(listings(fake)) == 41
    assert 1 < most <= process.XNAT_READS_AT_ONCE


def test_a_run_without_a_launch_id_is_its_own_launch(monkeypatch):
    xnat_with(monkeypatch, [flow(7)])
    done, going, _ = asyncio.run(
        process.finished_launches(
            Settings(), "t", "jsmith", 7, nothing_told, nothing_made
        )
    )
    assert (going, [d["launch"] for d in done]) == (0, ["wf-7"])


async def nothing_told(launches):
    return set()


class Made:
    """The user's launches from Data Explorer, as the notice check reads them."""

    def __init__(self, found):
        self.found = found

    async def of(self, launches):
        return {x: self.found[x] for x in launches if x in self.found}

    async def recent(self):
        return list({r["id"]: r for r in self.found.values()}.values())


nothing_made = Made({})


def made_here(*clicks, days_ago=0, pending=False):
    """The launches made from Data Explorer: each the targets XNAT took in each of its bulk
    launches, {launch ID: count}, and whether a project of each is still to answer."""
    at = datetime.now(UTC) - timedelta(days=days_ago)
    found = {
        launch: {
            "id": f"click-{n}",
            "launchIds": sorted(taken),
            "taken": taken,
            "pending": pending,
            "at": at,
        }
        for n, taken in enumerate(clicks, 1)
        for launch in taken
    }

    return Made(found)


def test_a_launch_made_here_is_told_of_once_for_every_project(monkeypatch):
    xnat_with(
        monkeypatch,
        [
            flow(1, "P1", "E1", launch="bulk-1"),
            flow(2, "P1", "E2", launch="bulk-1", status="Failed"),
            flow(3, "P2", "E3", launch="bulk-2"),
            flow(4, "P1", "E4", launch="bulk-3"),
        ],
    )
    made = made_here({"bulk-1": 2, "bulk-2": 1})
    done, going, _ = asyncio.run(
        process.finished_launches(Settings(), "t", "jsmith", 7, nothing_told, made)
    )
    assert going == 0
    assert sorted(
        (d["launch"], d["launches"], d["projects"], d["sessions"], dict(d["outcomes"]))
        for d in done
    ) == [
        ("bulk-3", ["bulk-3"], ["P1"], 1, {"complete": 1}),
        (
            "click-1",
            ["bulk-1", "bulk-2"],
            ["P1", "P2"],
            3,
            {"complete": 2, "failed": 1},
        ),
    ]


def test_a_launch_made_here_with_no_workflow_listed_yet_is_going(monkeypatch):
    xnat_with(monkeypatch, [flow(1, "P1", "E1", launch="bulk-1")])
    made = Made(
        {
            "bulk-2": {
                "id": "click-2",
                "launchIds": ["bulk-2"],
                "taken": {"bulk-2": 3},
                "pending": False,
                "at": datetime.now(UTC),
            }
        }
    )
    done, going, _ = asyncio.run(
        process.finished_launches(Settings(), "t", "jsmith", 7, nothing_told, made)
    )
    assert ([d["launch"] for d in done], going) == (["bulk-1"], 1)
    unsent = Made({"x": {**made.found["bulk-2"], "launchIds": [], "taken": {}}})
    done, going, _ = asyncio.run(
        process.finished_launches(Settings(), "t", "jsmith", 7, nothing_told, unsent)
    )
    assert ([d["launch"] for d in done], going) == (["bulk-1"], 0)


def test_a_launch_made_here_waits_for_its_projects_still_to_answer(monkeypatch):
    flows = [flow(1, "P1", "E1", launch="bulk-A"), flow(2, "P1", "E2", launch="bulk-A")]
    fake = xnat_with(monkeypatch, flows)
    early = made_here({"bulk-A": 2}, pending=True)
    done, going, _ = asyncio.run(
        process.finished_launches(Settings(), "t", "jsmith", 7, nothing_told, early)
    )
    assert (done, going) == ([], 1)
    fake.workflows.append(flow(3, "P2", "E3", launch="bulk-B"))
    monkeypatch.setattr(process, "_LISTED", process.search.Memo(process.LISTING_FRESH))
    whole = made_here({"bulk-A": 2, "bulk-B": 1})
    done, going, _ = asyncio.run(
        process.finished_launches(Settings(), "t", "jsmith", 7, nothing_told, whole)
    )
    assert [(d["launch"], d["launches"], d["projects"]) for d in done] == [
        ("click-1", ["bulk-A", "bulk-B"], ["P1", "P2"])
    ]
    assert going == 0


@pytest.mark.parametrize("listed", [1, 0])
def test_a_launch_made_here_waits_until_xnat_lists_every_target_it_took(
    monkeypatch, listed
):
    flows = [flow(1, "P1", "E1", launch="bulk-1"), flow(2, "P1", "E2", launch="bulk-1")]
    flows += [flow(3, "P2", "E3", launch="bulk-2")][:listed]
    xnat_with(monkeypatch, flows)
    made = made_here({"bulk-1": 2, "bulk-2": 2})
    done, going, _ = asyncio.run(
        process.finished_launches(Settings(), "t", "jsmith", 7, nothing_told, made)
    )
    assert (done, going) == ([], 1)


def test_a_launch_made_here_waits_for_every_project_however_old(monkeypatch):
    old = (date.today() - timedelta(days=120)).isoformat() + " 10:00:00.0"
    fake = xnat_with(
        monkeypatch,
        [
            flow(1, "P1", "E1", launch="bulk-1"),
            flow(2, "P2", "E2", launch="bulk-2", status="Running", launchTime=old),
        ],
    )
    made = made_here({"bulk-1": 1, "bulk-2": 1}, days_ago=120)
    done, going, _ = asyncio.run(
        process.finished_launches(Settings(), "t", "jsmith", 7, nothing_told, made)
    )
    assert (done, going) == ([], 1)
    whole = {
        b["filters"]["jobId"]["like"]: b["days"]
        for b in listings(fake)
        if "jobId" in b["filters"]
    }
    assert whole == {"bulk-1": 122, "bulk-2": 122}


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
    done, going, unread = asyncio.run(
        process.finished_launches(Settings(), "t", "jsmith", 7, told, nothing_made)
    )
    return done, (going, unread), fake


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
    assert (going, [dict(d["outcomes"]) for d in done]) == ((0, []), [{"cancelled": 1}])
    page = asyncio.run(process.all_runs(Settings(), "t", "jsmith", True))
    assert [(r["status"], r["outcome"]) for r in page["runs"]] == [
        ("Failed (Killed)", "cancelled")
    ]


def test_a_notice_names_the_command_as_the_runs_page_does(monkeypatch):
    done, _, _ = ended(monkeypatch, [KILLED], commands=DEBUG_FILE)
    assert done[0]["command"] == "Debug - file"
    without, _, _ = ended(monkeypatch, [])
    assert without[0]["command"] == "debug-session"


def test_a_notice_xnat_fails_to_read_the_runs_or_command_of_is_unsent_not_going(
    monkeypatch,
):
    for down in (["P1"], ["commands"]):
        done, going, _ = ended(monkeypatch, [KILLED], commands=DEBUG_FILE, down=down)
        assert (done, going) == ([], (0, ["A"]))
    gone, _, _ = ended(monkeypatch, [KILLED])
    assert gone[0]["command"] == "debug-session"


def test_a_launch_whose_run_is_still_going_has_no_notice_yet(monkeypatch):
    finalizing = {**container(11, 1, status="Finalizing")}
    done, going, _ = ended(monkeypatch, [finalizing])
    assert (done, going) == ([], (1, []))


def test_runs_are_read_only_for_launches_not_told_of_yet(monkeypatch):
    async def told(launches):
        return set(launches)

    done, going, fake = ended(monkeypatch, [KILLED], told=told)
    assert (done, going, runs_read(fake)) == ([], (0, []), [])


def test_the_finished_notice_counts_the_runs_and_links_to_the_launch(monkeypatch):
    sent = []

    async def send(settings, oidc, method, **request):
        sent.append((method, request["json"]))
        return "sent"

    monkeypatch.setattr(notices, "_deliver", send)
    launch = {
        "launch": "job/1",
        "launches": ["job/1"],
        "command": "dcm2niix",
        "projects": ["P1"],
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
            Settings(),
            None,
            "jsmith",
            {**launch, "launch": "wf-9", "launches": [], "sessions": 1},
        )
    )
    assert sent[1][1]["link"] == "/runs"
    assert sent[1][1]["title"].startswith("dcm2niix finished on 1 session:")
    clicked = {
        "launch": "0b9e",
        "launches": ["bulk-1", "bulk-2", "bulk-3"],
        "command": "Debug - file",
        "projects": ["P1", "P2", "P3"],
        "sessions": 350,
        "outcomes": {"complete": 348, "failed": 2},
    }
    asyncio.run(notices.runs_finished(Settings(), None, "jsmith", clicked))
    assert sent[2][1]["title"] == (
        "Debug - file finished on 350 sessions in 3 projects: 348 complete, 2 failed"
    )
    assert sent[2][1]["link"] == "/runs?launch=bulk-1&launch=bulk-2&launch=bulk-3"
    assert "detail" not in sent[2][1]
    assert sent[2][1]["collapseKey"] == notices.collapse_key("0b9e", "jsmith", "runs")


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

    async def finished(settings, token, login, days, already, made):
        assert (token, login, days) == ("jsmith", "jsmith", 7)
        assert await made.of(["bulk-9"]) == {}
        sent = await already(["A", "B"])
        return [{"launch": k} for k in ("A", "B") if k not in sent], 1, []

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
    assert post() == {"going": 1, "unsent": 0, "sent": 2}
    assert post() == {"going": 1, "unsent": 0, "sent": 0}
    assert told == [("jsmith", "A"), ("jsmith", "B")]
    assert set(client.app.state.notices.rows.values()) == {True}


def test_a_users_first_check_tells_nothing_of_launches_that_had_already_ended(notify):
    post, told, _, client = notify
    client.app.state.notices = FakeNotices(checked=())
    assert post() == {"going": 1, "unsent": 0, "sent": 0}
    assert post() == {"going": 1, "unsent": 0, "sent": 0}
    assert told == []
    assert client.app.state.notices.rows == {
        ("jsmith", "A"): True,
        ("jsmith", "B"): True,
    }


def test_without_the_plugin_nothing_is_going_and_no_first_check_is_spent(
    monkeypatch, signed_in
):
    async def finished(*args):
        raise HTTPException(501, process.NEEDS_PLUGIN)

    monkeypatch.setattr(process, "finished_launches", finished)
    client = signed_in("jsmith", notifications_url="http://launchpad")
    client.app.state.notices = FakeNotices(checked=())
    answer = client.post("/api/process/notify", json={})
    assert (answer.status_code, answer.json()) == (
        200,
        {"going": 0, "unsent": 0, "sent": 0},
    )
    assert client.app.state.notices.checked == set()


def test_a_first_check_marks_told_only_launches_it_found_ended_whole(
    monkeypatch, signed_in
):
    old = (date.today() - timedelta(days=30)).isoformat() + " 10:00:00.0"
    fake = xnat_with(
        monkeypatch,
        [
            flow(1, user="t", launch="bulk-A"),
            flow(2, session="E2", user="t", launch="bulk-A", launchTime=old),
            flow(3, session="E3", user="t", launch="bulk-B"),
        ],
    )
    fake.workflows[1]["status"] = "Running"
    told = []

    async def runs_finished(settings, oidc, username, launch):
        told.append(launch["launch"])
        return "sent"

    monkeypatch.setattr(notices, "runs_finished", runs_finished)
    client = signed_in("t", notifications_url="http://launchpad")
    client.app.state.notices = FakeNotices(checked=())
    post = lambda: client.post("/api/process/notify", json={}).json()  # noqa: E731
    assert post() == {"going": 1, "unsent": 0, "sent": 0}
    assert client.app.state.notices.rows == {("t", "bulk-B"): True}
    fake.workflows[1]["status"] = "Complete"
    monkeypatch.setattr(process, "_LISTED", process.search.Memo(process.LISTING_FRESH))
    assert post() == {"going": 0, "unsent": 0, "sent": 1}
    assert told == ["bulk-A"]


def test_a_first_check_with_nothing_ended_is_still_the_first(monkeypatch, signed_in):
    async def finished(settings, token, login, days, already, made):
        return [], 0, []

    monkeypatch.setattr(process, "finished_launches", finished)
    client = signed_in("jsmith", notifications_url="http://launchpad")
    client.app.state.notices = FakeNotices(checked=())
    client.post("/api/process/notify", json={})
    assert client.app.state.notices.checked == {"jsmith"}


def test_a_notice_the_launchpad_refused_is_sent_again(notify):
    post, told, delivers, _ = notify
    delivers[0] = False
    assert post() == {"going": 1, "unsent": 2, "sent": 0}
    delivers[0] = True
    assert post() == {"going": 1, "unsent": 0, "sent": 2}
    assert len(told) == 4


def test_a_notice_the_launchpad_keeps_refusing_is_given_up_and_logged_once(
    notify, caplog
):
    post, told, delivers, client = notify
    delivers[0] = "refused"
    with caplog.at_level("WARNING", logger="data_explorer_app.routes.process"):
        answers = [post() for _ in range(notices.REFUSALS + 1)]
    assert [a["unsent"] for a in answers] == [2] * (notices.REFUSALS - 1) + [0, 0]
    assert {a["going"] for a in answers} == {1}
    assert client.app.state.notices.rows == {
        ("jsmith", "A"): True,
        ("jsmith", "B"): True,
    }
    assert len(told) == 2 * notices.REFUSALS
    assert caplog.text.count("gave up") == 2


def test_a_notice_another_tab_is_sending_counts_as_unsent(notify):
    post, told, _, client = notify
    client.app.state.notices.rows[("jsmith", "A")] = False
    assert post() == {"going": 1, "unsent": 1, "sent": 1}
    assert told == [("jsmith", "B")]


def test_nothing_is_sent_without_notifications(monkeypatch, signed_in):
    called = []

    async def finished(*args):
        called.append(args)
        return [], 0, []

    monkeypatch.setattr(process, "finished_launches", finished)
    client = signed_in("jsmith")
    client.app.state.notices = FakeNotices()
    assert client.post("/api/process/notify", json={}).json() == {
        "going": 0,
        "unsent": 0,
        "sent": 0,
    }
    assert called == []


def test_runs_name_the_launch_from_here_they_belong_to(monkeypatch, signed_in):
    async def all_runs(settings, token, login, mine):
        runs = [("bulk-1", "P1"), ("bulk-2", "P2"), ("bulk-9", "P1"), ("", "P1")]
        return {
            "runs": [
                {"id": n, "launch": launch, "project": p}
                for n, (launch, p) in enumerate(runs)
            ],
            "targets": [{"workflow": "9", "launch": "bulk-1", "project": "P1"}],
            "failed": [],
        }

    monkeypatch.setattr(process, "all_runs", all_runs)
    client = signed_in("jane@wustl.edu")
    store = client.app.state.launches
    made = asyncio.run(store.begin("jane@wustl.edu", ["P1", "P2"]))
    asyncio.run(store.answer(made, "P2", "bulk-2", 1))
    asyncio.run(store.answer(made, "P1", "bulk-1", 1))
    found = client.get("/api/process/runs").json()
    click = store.rows[0]["id"]
    assert [r.get("madeIn") for r in found["runs"]] == [click, click, None, None]
    assert [t.get("madeIn") for t in found["targets"]] == [click]
    assert found["fromHere"] == {
        click: {
            "projects": {
                "P1": {"launch": "bulk-1", "taken": 1},
                "P2": {"launch": "bulk-2", "taken": 1},
            }
        }
    }


ONE, TWO = "bulk-jane_wustl.edu17658000000001", "bulk-jane_wustl.edu17658000000002"


def reading(monkeypatch, held):
    """Sets the projects each user can read in XNAT, {user: [project]}."""

    async def listed(settings, token):
        return [{"id": p, "name": p, "role": "member"} for p in held.get(token, [])]

    monkeypatch.setattr(projects, "projects", listed)


def test_a_reader_sees_only_what_a_launch_expects_in_projects_they_read(
    monkeypatch, signed_in
):
    async def all_runs(settings, token, login, mine):
        return {
            "runs": [{"id": 1, "launch": "bulk-1", "project": "P1"}],
            "targets": [{"workflow": "9", "launch": "bulk-1", "project": "P1"}],
            "failed": [],
        }

    monkeypatch.setattr(process, "all_runs", all_runs)
    reading(monkeypatch, {"bob": ["P1"]})
    client = signed_in("bob")
    store = client.app.state.launches
    made = asyncio.run(store.begin("jane@wustl.edu", ["P1", "P2", "P3"]))
    asyncio.run(store.answer(made, "P1", "bulk-1", 1))
    asyncio.run(store.answer(made, "P2", "bulk-2", 4))
    answer = client.get("/api/process/runs")
    assert answer.json()["fromHere"] == {
        made: {"projects": {"P1": {"launch": "bulk-1", "taken": 1}}}
    }
    assert "bulk-2" not in answer.text and "P3" not in answer.text


def test_a_named_launch_gets_what_it_expects_before_any_workflow_shows(
    monkeypatch, signed_in
):
    async def launch_targets(settings, token, launches, days):
        return [
            {"workflow": "9", "launch": x, "project": "P1"}
            for x in launches
            if x == ONE
        ]

    monkeypatch.setattr(process, "launch_targets", launch_targets)
    reading(monkeypatch, {"bob": ["P1"]})
    jane, bob = signed_in("jane@wustl.edu"), signed_in("bob")
    for client in (jane, bob):
        client.app.state.launches = jane.app.state.launches
    store = jane.app.state.launches
    made = asyncio.run(store.begin("jane@wustl.edu", ["P1", "P2", "P3"]))
    asyncio.run(store.answer(made, "P1", ONE, 2))
    asyncio.run(store.answer(made, "P2", TWO, 3))
    url = "/api/process/launches"
    assert jane.post(url, json={"launches": [TWO]}).json() == {
        "targets": [],
        "fromHere": {
            made: {
                "projects": {
                    "P1": {"launch": ONE, "taken": 2},
                    "P2": {"launch": TWO, "taken": 3},
                    "P3": None,
                }
            }
        },
    }
    assert bob.post(url, json={"launches": [ONE, TWO]}).json() == {
        "targets": [{"workflow": "9", "launch": ONE, "project": "P1", "madeIn": made}],
        "fromHere": {made: {"projects": {"P1": {"launch": ONE, "taken": 2}}}},
    }
    assert bob.post(url, json={"launches": [TWO]}).json() == {
        "targets": [],
        "fromHere": {made: {"projects": {"P1": {"launch": ONE, "taken": 2}}}},
    }


def test_all_runs_answer_for_the_users_own_launches_by_default(monkeypatch, signed_in):
    asked = []

    async def all_runs(settings, token, login, mine):
        asked.append((login, mine))
        return {"runs": [], "targets": [], "failed": []}

    monkeypatch.setattr(process, "all_runs", all_runs)
    client = signed_in("jane@wustl.edu")
    assert client.get("/api/process/runs").json() == {
        "runs": [],
        "targets": [],
        "failed": [],
        "fromHere": {},
    }
    client.get("/api/process/runs", params={"mine": "false"})
    assert asked == [("jane_wustl.edu", True), ("jane_wustl.edu", False)]


DATABASE_URL = os.environ.get("DATA_EXPLORER_TEST_DATABASE_URL")


@pytest.mark.skipif(
    not DATABASE_URL, reason="DATA_EXPLORER_TEST_DATABASE_URL is not set"
)
def test_a_launch_from_here_keeps_its_bulk_launches_who_made_it_and_when():
    import psycopg
    from data_explorer_app.delivery import Launches

    with psycopg.connect(DATABASE_URL, autocommit=True) as conn:
        conn.execute("DROP SCHEMA public CASCADE")
        conn.execute("CREATE SCHEMA public")

    async def run():
        db = Database(DATABASE_URL)
        await db.open()
        store = Launches(db)
        first = await store.begin("u", ["P1", "P2", "P3"])
        await store.answer(first, "P2", "bulk-2", 3)
        half = await store.of(["bulk-2"])
        await store.answer(first, "P1", "bulk-1", 2)
        await store.answer(first, "P3", "", 0)
        whole = await store.of(["bulk-1", "bulk-9"])
        second = await store.begin("v", ["P1", "P2"])
        await store.answer(second, "P1", "bulk-3", 1)
        await store.close(second)
        third = await store.begin("v", ["P1", "P2"])
        await store.answer(third, "P1", "bulk-4", 1)
        await store.close_all()
        closed = await store.of(["bulk-3", "bulk-4"])
        mine = await store.recent("u", 7)
        told = await store.begin("u", ["P1"])
        claimed = await store.begin("u", ["P1"])
        kept = RunNotices(db)
        await kept.mark_told("u", [told])
        await kept.claim("u", claimed)
        await kept.mark_told("v", [first])
        untold = await store.recent("u", 7)
        await db.close()
        return first, half, whole, closed, mine, (untold, claimed)

    first, half, whole, closed, mine, (untold, claimed) = asyncio.run(run())
    assert [m["id"] for m in mine] == [first]
    assert sorted(m["id"] for m in untold) == sorted([first, claimed])
    assert next(m for m in untold if m["id"] == claimed)["pending"]
    assert (half["bulk-2"]["pending"], half["bulk-2"]["taken"]) == (True, {"bulk-2": 3})
    assert set(whole) == {"bulk-1"}
    found = whole["bulk-1"]
    assert (found["id"], found["launchIds"], found["pending"]) == (
        first,
        ["bulk-1", "bulk-2"],
        False,
    )
    assert found["taken"] == {"bulk-1": 2, "bulk-2": 3}
    assert found["projects"] == {
        "P1": {"launch": "bulk-1", "taken": 2},
        "P2": {"launch": "bulk-2", "taken": 3},
        "P3": {"launch": "", "taken": 0},
    }
    assert half["bulk-2"]["projects"]["P1"] is None
    assert found["username"] == "u"
    assert isinstance(found["at"], datetime)
    assert [closed[x]["pending"] for x in ("bulk-3", "bulk-4")] == [False, False]
    assert closed["bulk-4"]["taken"] == {"bulk-4": 1}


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
        await store.claim("w", "R")
        await store.release("w", "R")
        out["claimed after a failed send"] = await store.claim("w", "R")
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
    assert out["refusals"] == [1, 2, 3] and out["claimed after a refusal"] is True
    assert out["claimed after a failed send"] is True
    assert out["marked"] == {"L", "M"}
