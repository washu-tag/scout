"""Runs across projects from the batch launch plugin's workflow listing."""

import asyncio
import json

import httpx
import pytest
from data_explorer_app import process
from data_explorer_app.settings import Settings
from fakexnat import mock_xnat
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
    `containers[project]`, and each workflow's launch ID comes from `jobs`."""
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
            job = (jobs or {}).get(wfid, "")
            return httpx.Response(
                200, json={"items": [{"data_fields": {"jobID": job}}]}
            )
        return httpx.Response(404)

    mock_xnat(monkeypatch, handle)
    process._JOBS.clear()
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
    found = asyncio.run(process.all_runs(Settings(), "t", "jsmith", True))
    assert [(r["id"], r["project"], r["launch"]) for r in found["runs"]] == [
        (1, "P1", "job-a"),
        (3, "P2", "job-b"),
    ]
    assert found["failed"] == []
    assert sorted(p for p in seen if isinstance(p, str)) == ["P1", "P2"]


def test_a_project_xnat_does_not_list_is_named(monkeypatch):
    xnat_with(monkeypatch, [flow(11, "P1"), flow(12, "P2")], {"P1": [container(1, 11)]})
    real = process.runs

    async def runs(settings, token, project, only=None):
        if project == "P2":
            raise HTTPException(502, "XNAT answered 500.")
        return await real(settings, token, project, only)

    monkeypatch.setattr(process, "runs", runs)
    found = asyncio.run(process.all_runs(Settings(), "t", "jsmith", True))
    assert [r["id"] for r in found["runs"]] == [1]
    assert found["failed"] == ["P2"]


def test_all_runs_answer_for_the_users_own_launches_by_default(monkeypatch, signed_in):
    asked = []

    async def all_runs(settings, token, login, mine):
        asked.append((login, mine))
        return {"runs": [], "failed": []}

    monkeypatch.setattr(process, "all_runs", all_runs)
    client = signed_in("jane@wustl.edu")
    assert client.get("/api/process/runs").json() == {"runs": [], "failed": []}
    client.get("/api/process/runs", params={"mine": "false"})
    assert asked == [("jane_wustl.edu", True), ("jane_wustl.edu", False)]
