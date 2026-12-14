import asyncio
import json

import httpx
import pytest
from data_explorer_app import process, xnat
from data_explorer_app.settings import Settings
from fakexnat import LaunchIds, mock_xnat
from fastapi import HTTPException

# What Container Service's bulk launcher answers for dev05's debug-session wrapper.
LAUNCH_UI = {
    "meta": {"wrapper-id": 4, "wrapper-name": "debug-session"},
    "input-config": [
        {
            "name": "session",
            "label": "session",
            "input-type": "derived",
            "user-settable": True,
            "required": True,
            "advanced": False,
            "select-values": [],
            "children": [],
        },
        {
            "name": "command",
            "label": "command",
            "description": "The command to run",
            "input-type": "text",
            "user-settable": True,
            "required": True,
            "advanced": False,
            "select-values": [],
            "children": [],
        },
        {
            "name": "output-file",
            "label": "output-file",
            "input-type": "text",
            "user-settable": True,
            "required": False,
            "advanced": True,
            "select-values": [],
            "children": [],
        },
        {
            "name": "token",
            "label": "API token",
            "input-type": "password",
            "user-settable": True,
            "required": False,
            "advanced": False,
            "select-values": [],
            "children": [],
        },
        {
            "name": "fixed",
            "input-type": "text",
            "user-settable": False,
            "required": False,
            "advanced": False,
            "select-values": [],
            "children": [],
        },
    ],
    "input-values": [
        {
            "name": "session",
            "values": [{"value": "/archive/experiments/E1", "label": "E1"}],
        },
        {
            "name": "command",
            "values": [{"value": "echo hello world", "label": "echo hello world"}],
        },
        {"name": "output-file", "values": [{"value": "out.txt", "label": "out.txt"}]},
        {"name": "token", "values": [{"value": "s3cret", "label": "s3cret"}]},
        {"name": "fixed", "values": [{"value": "x", "label": "x"}]},
    ],
}


def fake_get(monkeypatch, answer):
    asked = []

    async def fake_fetch(settings, token, path, query, limit):
        asked.append((path, query))
        return json.dumps(answer).encode(), "application/json"

    monkeypatch.setattr(xnat, "fetch", fake_fetch)
    return asked


def test_inputs_are_the_commands_own_settings_without_secrets(monkeypatch):
    asked = fake_get(monkeypatch, LAUNCH_UI)
    found = asyncio.run(process.inputs(Settings(), "t", "P1", 4, "session", "E1", None))
    assert asked == [
        (
            "/xapi/projects/P1/wrappers/4/bulklaunch",
            {"sampleTarget": "/archive/experiments/E1", "rootElement": "session"},
        )
    ]
    assert [i["name"] for i in found] == ["command", "output-file", "token"]
    command, output, token = found
    assert command == {
        "name": "command",
        "label": "command",
        "description": "The command to run",
        "type": "text",
        "required": True,
        "advanced": False,
        "options": [],
        "default": "echo hello world",
        "hasDefault": True,
    }
    assert output["advanced"] and output["default"] == "out.txt"
    assert token["type"] == "password" and token["default"] == ""
    assert token["hasDefault"] is True
    assert "s3cret" not in json.dumps(found)


@pytest.mark.parametrize(
    "args",
    [
        ("..", 4, "session", "E1"),
        ("P1", 0, "session", "E1"),
        ("P1", True, "session", "E1"),
        ("P1", 4, "a/b", "E1"),
        ("P1", 4, "session", "E1/../E2"),
    ],
)
def test_inputs_check_every_value_that_goes_into_the_path(monkeypatch, args):
    asked = fake_get(monkeypatch, LAUNCH_UI)
    with pytest.raises(HTTPException) as exc:
        asyncio.run(process.inputs(Settings(), "t", *args))
    assert exc.value.status_code == 400
    assert asked == []


def launch(monkeypatch, chosen, sessions=("E1",)):
    calls = []

    async def fake_post(settings, token, path, body):
        calls.append((path, body))
        return {"successes": [{}], "failures": []}

    monkeypatch.setattr(xnat, "post_json", fake_post)
    asyncio.run(
        process.launch(
            Settings(allow_launch=True),
            "t",
            4,
            "session",
            [(s, None) for s in sessions],
            {s: "P1" for s in sessions},
            chosen,
        )
    )
    return calls


def test_a_launch_sends_the_chosen_inputs_with_every_target(monkeypatch):
    calls = launch(monkeypatch, {"command": "ls /input", "output-file": "ls.txt"})
    assert calls == [
        (
            "/xapi/projects/P1/wrappers/4/root/session/bulklaunch",
            {
                "command": "ls /input",
                "output-file": "ls.txt",
                "session": '["/archive/experiments/E1"]',
            },
        )
    ]


@pytest.mark.parametrize(
    "chosen",
    [
        {"command": "ls; rm -rf /"},
        {"command": "a && b"},
        {"command": "$(whoami)"},
        {"command": "`id`"},
        {"session": "/archive/experiments/E9"},
        {"bad name": "x"},
        {"command": 3},
        {f"i{n}": "x" for n in range(process.MAX_INPUTS + 1)},
    ],
)
def test_a_launch_refuses_inputs_xnat_would_refuse_or_that_change_the_target(
    monkeypatch, chosen
):
    with pytest.raises(HTTPException) as exc:
        launch(monkeypatch, chosen)
    assert exc.value.status_code == 400


@pytest.fixture
def as_jsmith(signed_in, readable):
    """Signed in as jsmith where launching is on, reading the sessions in `placed`,
    {session: project}."""

    def client(placed=None):
        readable({"jsmith": placed or {}})
        return signed_in(allow_launch=True)

    return client


def test_the_page_reads_inputs_and_launches_with_them(monkeypatch, as_jsmith):
    asked = fake_get(monkeypatch, LAUNCH_UI)
    client = as_jsmith({"E1": "P1"})
    query = "project=P1&wrapperId=4&root=session&session=E1"
    found = client.get(f"/api/process/inputs?{query}").json()["inputs"]
    assert [i["name"] for i in found] == ["command", "output-file", "token"]
    assert asked[0][0] == "/xapi/projects/P1/wrappers/4/bulklaunch"
    sent = []

    async def fake_post(settings, token, path, body):
        sent.append(body)
        return {"successes": [{}], "failures": []}

    monkeypatch.setattr(xnat, "post_json", fake_post)
    body = {"wrapperId": 4, "root": "session", "sessions": ["E1"]}
    response = client.post(
        "/api/process/launch", json={**body, "inputs": {"command": "pwd"}}
    )
    assert response.json()["launched"] == 1
    assert sent == [{"command": "pwd", "session": '["/archive/experiments/E1"]'}]


def test_a_scan_command_launches_on_each_scan_in_its_sessions_project(monkeypatch):
    calls = []

    async def fake_post(settings, token, path, body):
        calls.append((path, body))
        return {"successes": [{}] * len(json.loads(body["scan"])), "failures": []}

    monkeypatch.setattr(xnat, "post_json", fake_post)
    targets = [("E1", "3"), ("E1", "4"), ("E2", "3"), ("E1", "3")]
    result = asyncio.run(
        process.launch(
            Settings(allow_launch=True),
            "t",
            5,
            "scan",
            targets,
            {"E1": "P1", "E2": "P2"},
        )
    )
    assert result["launched"] == 3
    assert calls == [
        (
            "/xapi/projects/P1/wrappers/5/root/scan/bulklaunch",
            {
                "scan": json.dumps(
                    [
                        "/archive/experiments/E1/scans/3",
                        "/archive/experiments/E1/scans/4",
                    ]
                )
            },
        ),
        (
            "/xapi/projects/P2/wrappers/5/root/scan/bulklaunch",
            {"scan": json.dumps(["/archive/experiments/E2/scans/3"])},
        ),
    ]
    for scan in ("AXIAL CHEST", "../4", ""):
        with pytest.raises(HTTPException) as exc:
            asyncio.run(
                process.launch(
                    Settings(allow_launch=True),
                    "t",
                    5,
                    "scan",
                    [("E1", scan)],
                    {"E1": "P1"},
                )
            )
        assert exc.value.status_code == 400


def test_runs_name_the_scan_a_scan_command_ran_on(monkeypatch):
    def container(n, value):
        return {
            "id": n,
            "user-id": "jsmith",
            "wrapper-id": 5,
            "status": "Running",
            "status-time": 1700000000000,
            "inputs": [{"type": "wrapper-external", "name": "scan", "value": value}],
        }

    fake_get(
        monkeypatch,
        [
            container(1, "/archive/experiments/E1/scans/3"),
            container(2, "/archive/experiments/E1"),
            container(3, "/archive/experiments/E1/scans/AX CHEST"),
            container(4, "/archive/experiments/E1/resources/NIFTI"),
        ],
    )
    found = asyncio.run(process.runs(Settings(), "t", "P1", LaunchIds()))
    assert [(r["id"], r["session"], r["scan"]) for r in found] == [
        (1, "E1", "3"),
        (2, "E1", None),
    ]


def test_the_page_launches_on_scans_it_can_read(monkeypatch, as_jsmith):
    client = as_jsmith({"E1": "P1"})
    sent = []

    async def fake_post(settings, token, path, body):
        sent.append((path, body))
        return {"successes": [{}], "failures": []}

    monkeypatch.setattr(xnat, "post_json", fake_post)
    body = {"wrapperId": 5, "root": "scan", "scans": [{"session": "E1", "scan": "3"}]}
    response = client.post("/api/process/launch", json=body)
    assert response.json().get("launched") == 1, response.text
    assert sent == [
        (
            "/xapi/projects/P1/wrappers/5/root/scan/bulklaunch",
            {"scan": '["/archive/experiments/E1/scans/3"]'},
        )
    ]
    other = {**body, "scans": [{"session": "E9", "scan": "3"}]}
    assert client.post("/api/process/launch", json=other).status_code == 404
    none = {"wrapperId": 5, "root": "scan"}
    assert client.post("/api/process/launch", json=none).status_code == 400


def test_a_log_is_read_whole_then_tailed_from_where_xnat_says(monkeypatch):
    answers = [
        {"content": "hello\n", "fromFile": False, "timestamp": "2026-12-11T15:00:01Z"},
        {"content": "world\n", "fromFile": False, "timestamp": "2026-12-11T15:00:09Z"},
        {"content": "hello\nworld\n", "fromFile": True, "timestamp": "-1"},
    ]
    asked = []

    async def fake_fetch(settings, token, path, query, limit):
        asked.append((path, query, limit))
        return json.dumps(answers[len(asked) - 1]).encode(), "application/json"

    monkeypatch.setattr(xnat, "fetch", fake_fetch)

    def read(since=None):
        return asyncio.run(process.log(Settings(), "t", "12", "stdout", since))

    assert read() == {
        "text": "hello\n",
        "since": "2026-12-11T15:00:01Z",
        "done": False,
        "whole": True,
        "tooLarge": False,
    }
    assert read("2026-12-11T15:00:01Z")["text"] == "world\n"
    last = read("2026-12-11T15:00:09Z")
    assert last["done"] and last["whole"] and last["since"] is None
    assert [a[:2] for a in asked] == [
        ("/xapi/containers/12/logSince/stdout", {}),
        ("/xapi/containers/12/logSince/stdout", {"since": "2026-12-11T15:00:01Z"}),
        ("/xapi/containers/12/logSince/stdout", {"since": "2026-12-11T15:00:09Z"}),
    ]
    assert asked[0][2] == 2 * xnat.TEXT_BYTES


@pytest.mark.parametrize(
    "args",
    [("1/../2", "stdout", None), ("12", "env", None), ("12", "stdout", "x&y=1")],
)
def test_a_log_request_checks_what_goes_into_the_path(monkeypatch, args):
    asked = fake_get(monkeypatch, {})
    with pytest.raises(HTTPException) as exc:
        asyncio.run(process.log(Settings(), "t", *args))
    assert exc.value.status_code == 400
    assert asked == []


def test_a_large_log_or_a_refusal_says_so_plainly(monkeypatch):
    async def too_large(settings, token, path, query, limit):
        raise xnat.TooLarge()

    monkeypatch.setattr(xnat, "fetch", too_large)
    found = asyncio.run(process.log(Settings(), "t", 12, "stderr", None))
    assert found["tooLarge"] and found["text"] == ""

    async def refused(settings, token, path, query, limit):
        raise HTTPException(403, "XNAT did not allow this request.")

    monkeypatch.setattr(xnat, "fetch", refused)
    with pytest.raises(HTTPException) as exc:
        asyncio.run(process.log(Settings(), "t", 12, "stderr", None))
    assert exc.value.status_code == 403
    assert "launched it" in exc.value.detail


def test_a_run_is_cancelled_in_its_project_as_the_user(monkeypatch):
    posted = []

    async def fake_post(settings, token, path):
        posted.append(path)

    monkeypatch.setattr(xnat, "post", fake_post)
    on = Settings(allow_launch=True)
    asyncio.run(process.kill(on, "t", "P1", 12))
    assert posted == ["/xapi/projects/P1/containers/12/kill"]
    for project, run in (("..", 12), ("P1", "12/../13"), ("P1", "x")):
        with pytest.raises(HTTPException) as exc:
            asyncio.run(process.kill(on, "t", project, run))
        assert exc.value.status_code == 400
    with pytest.raises(HTTPException) as exc:
        asyncio.run(process.kill(Settings(), "t", "P1", 12))
    assert exc.value.status_code == 403
    assert posted == ["/xapi/projects/P1/containers/12/kill"]


def test_a_refused_cancel_says_who_may(monkeypatch):
    def respond(request):
        return httpx.Response(
            401, text="User cannot terminate this container or service"
        )

    mock_xnat(monkeypatch, respond)
    with pytest.raises(HTTPException) as exc:
        asyncio.run(process.kill(Settings(allow_launch=True), "t", "P1", 12))
    assert exc.value.status_code == 403
    assert "launched it" in exc.value.detail


def test_a_cancel_needs_a_same_origin_json_post(monkeypatch, as_jsmith):
    posted = []

    async def fake_post(settings, token, path):
        posted.append(path)

    monkeypatch.setattr(xnat, "post", fake_post)
    client = as_jsmith()
    url = "/api/process/runs/12/kill"
    assert client.post(url, json={"project": "P1"}).json() == {"ok": True}
    assert (
        client.post(url, json={"project": "P1"}, headers={"origin": "x"}).status_code
        == 405
    )
    assert client.get(url).status_code == 404
    assert posted == ["/xapi/projects/P1/containers/12/kill"]


# A run as Container Service gives it to its launcher, already with XNAT_PASS scrubbed.
CONTAINER = {
    "id": 12,
    "command-id": 1,
    "wrapper-id": 4,
    "status": "Failed",
    "status-time": 1700000009000,
    "user-id": "jsmith",
    "project": "P1",
    "docker-image": "busybox:latest",
    "command-line": "echo hello logging; ls /input > /output/out.txt",
    "env": {
        "XNAT_USER": "alias-token",
        "XNAT_PASS": "******",
        "XNAT_HOST": "https://x",
    },
    "mounts": [{"name": "in", "xnat-host-path": "/data/xnat/archive/P1/arc001/E1"}],
    "container-labels": {"a": "b"},
    "secrets": [{"name": "s3"}],
    "inputs": [
        {"type": "raw", "name": "command", "value": "ls /input", "sensitive": False},
        {
            "type": "wrapper-external",
            "name": "session",
            "value": "/archive/experiments/E1",
        },
        {"type": "command", "name": "command", "value": "ls /input"},
        {"type": "command", "name": "token", "value": "*****", "sensitive": True},
    ],
    "outputs": [
        {
            "name": "output",
            "type": "Resource",
            "label": "DEBUG_OUTPUT",
            "created": None,
            "handled-by": "session",
        }
    ],
    "history": [
        {"status": "Failed", "time-recorded": 1700000009000, "exitCode": "1"},
        {"status": "Created", "time-recorded": 1700000000000, "entity-type": "system"},
        {"status": "die", "time-recorded": 1700000008000, "exitCode": ""},
        {
            "status": "kill",
            "time-recorded": 1700000007000,
            "entity-type": "user",
            "entity-id": "jsmith",
        },
    ],
}


def test_a_runs_detail_never_carries_its_environment_or_secrets(monkeypatch):
    asked = fake_get(monkeypatch, CONTAINER)
    found = asyncio.run(process.detail(Settings(), "t", "12"))
    assert asked == [("/xapi/containers/12", {})]
    assert found["image"] == "busybox:latest" and found["user"] == "jsmith"
    assert found["exitCode"] == "1" and found["redacted"] is False
    assert found["inputs"] == [
        {"name": "session", "value": "/archive/experiments/E1"},
        {"name": "command", "value": "ls /input"},
    ]
    assert found["outputs"][0] == {
        "name": "output",
        "label": "DEBUG_OUTPUT",
        "type": "Resource",
    }
    assert found["status"] == "Failed (Killed)"
    assert [h["status"] for h in found["history"]] == [
        "Created",
        "kill",
        "die",
        "Failed",
    ]
    assert found["history"][1]["by"] == "jsmith"
    text = json.dumps(found)
    for secret in ("alias-token", "XNAT_PASS", "arc001", "echo hello", "*****", "s3"):
        assert secret not in text


def test_another_users_run_shows_only_what_xnat_leaves_in(monkeypatch):
    scrubbed = {
        **{k: CONTAINER[k] for k in ("id", "status", "status-time", "user-id")},
        "command-line": "[REDACTED]",
        "env": {},
        "inputs": [],
        "outputs": [],
        "history": [],
    }
    fake_get(monkeypatch, scrubbed)
    found = asyncio.run(process.detail(Settings(), "t", 12))
    assert found["redacted"] is True and found["inputs"] == []
    with pytest.raises(HTTPException) as exc:
        asyncio.run(process.detail(Settings(), "t", "12/../env"))
    assert exc.value.status_code == 400


def test_a_launch_names_the_sessions_xnat_took(monkeypatch):
    async def fake_post(settings, token, path, body):
        paths = json.loads(body["scan"])
        return {
            "successes": [{"params": {"scan": p, "command": "ls"}} for p in paths[:2]],
            "failures": [{"message": "no", "params": {"scan": p}} for p in paths[2:]],
        }

    monkeypatch.setattr(xnat, "post_json", fake_post)
    result = asyncio.run(
        process.launch(
            Settings(allow_launch=True),
            "t",
            5,
            "scan",
            [("E1", "3"), ("E1", "4"), ("E2", "3")],
            {"E1": "P1", "E2": "P1"},
        )
    )
    assert result == {
        "launched": 2,
        "failed": 1,
        "messages": ["no"],
        "sessions": ["E1"],
    }


CONFIG = {
    "inputs": {
        "session": {"type": "Session", "user-settable": True},
        "command": {"type": "string", "default-value": "echo hello world"},
        "output-file": {
            "type": "string",
            "default-value": "out.txt",
            "user-settable": False,
        },
    },
    "outputs": {"output": {"type": "Resource", "label": "DEBUG"}},
}


def test_project_defaults_change_only_the_inputs_named(monkeypatch):
    asked = fake_get(monkeypatch, CONFIG)
    posted = []

    async def fake_post(settings, token, path, body=None, params=None):
        posted.append((path, body, params))

    monkeypatch.setattr(xnat, "post", fake_post)
    on = Settings(allow_launch=True)
    asyncio.run(process.save_defaults(on, "t", "P1", 4, {"command": "ls /input"}))
    assert asked == [("/xapi/projects/P1/wrappers/4/config", {})]
    [(path, body, params)] = posted
    assert path == "/xapi/projects/P1/wrappers/4/config"
    assert params == {"enable": "false"}
    assert body["inputs"]["command"]["default-value"] == "ls /input"
    assert body["inputs"]["output-file"] == CONFIG["inputs"]["output-file"]
    assert body["outputs"] == CONFIG["outputs"]
    for values in ({"nope": "x"}, {"command": "a; b"}, {"command": 1}):
        with pytest.raises(HTTPException) as exc:
            asyncio.run(process.save_defaults(on, "t", "P1", 4, values))
        assert exc.value.status_code == 400
    assert len(posted) == 1


def test_defaults_need_a_same_origin_json_put(monkeypatch, as_jsmith):
    fake_get(monkeypatch, CONFIG)
    posted = []

    async def fake_post(settings, token, path, body=None, params=None):
        posted.append(path)

    monkeypatch.setattr(xnat, "post", fake_post)
    client = as_jsmith()
    url = "/api/process/settings/P1/4/defaults"
    body = {"inputs": {"command": "pwd"}}
    assert client.put(url, json=body).json() == {"ok": True}
    assert client.put(url, json=body, headers={"origin": "x"}).status_code == 405
    assert client.post(url, json=body).status_code == 405
    assert client.put("/api/process/settings/P1/4/enabled", json={}).status_code in (
        404,
        405,
    )
    assert posted == ["/xapi/projects/P1/wrappers/4/config"]


AVAILABLE = [
    {
        "wrapper-id": 4,
        "wrapper-name": "debug-session",
        "command-name": "debug",
        "image-name": "busybox:latest",
        "root-element-name": "session",
        "enabled": False,
    },
    {
        "wrapper-id": 9,
        "wrapper-name": "dcm2niix-scan",
        "command-name": "dcm2niix",
        "image-name": "xnat/dcm2niix:1.0",
        "root-element-name": "scan",
        "enabled": True,
    },
]


def test_commands_are_every_one_xnat_offers_or_the_sites_list(monkeypatch):
    fake_get(monkeypatch, AVAILABLE)
    found = asyncio.run(process.commands(Settings(), "t", "P1", "xnat:ctSessionData"))
    assert [c["wrapperId"] for c in found] == [4, 9]
    assert "enabled" not in found[0]
    site = Settings(processing_commands=["DCM2NIIX"])
    found = asyncio.run(process.commands(site, "t", "P1", "xnat:ctSessionData"))
    assert [c["name"] for c in found] == ["dcm2niix-scan"]
    site = Settings(processing_commands=["debug-session"])
    found = asyncio.run(process.commands(site, "t", "P1", "xnat:ctSessionData"))
    assert [c["wrapperId"] for c in found] == [4]


def test_runs_carry_their_launch_from_xnats_workflow_read_once(monkeypatch):
    launches = LaunchIds()
    asked = []
    runs = [
        {"id": n, "wrapper-id": 4, "workflow-id": w, "inputs": [TARGET]}
        for n, w in ((1, "11"), (2, "12"), (3, None), (4, "../x"))
    ]

    async def fake_fetch(settings, token, path, query, limit):
        asked.append(path)
        if path.startswith("/data/workflows/"):
            job = {"11": "bulk-a1", "12": "bulk-a1"}.get(path.rsplit("/", 1)[1])
            fields = {"jobID": job} if job else {}
            return (
                json.dumps({"items": [{"data_fields": fields}]}).encode(),
                "application/json",
            )
        return json.dumps(runs).encode(), "application/json"

    monkeypatch.setattr(xnat, "fetch", fake_fetch)
    found = asyncio.run(process.runs(Settings(), "t", "P1", launches))
    assert [r["launch"] for r in found] == ["bulk-a1", "bulk-a1", "", ""]
    assert sorted(p for p in asked if p.startswith("/data/workflows/")) == [
        "/data/workflows/11",
        "/data/workflows/12",
    ]
    asked.clear()
    asyncio.run(process.runs(Settings(), "t", "P1", launches))
    assert asked == ["/xapi/projects/P1/containers"]


TARGET = {
    "type": "wrapper-external",
    "name": "session",
    "value": "/archive/experiments/E1",
}


def test_runs_say_when_and_how_each_was_launched(monkeypatch):
    run = {
        "id": 3,
        "command-id": 1,
        "wrapper-id": 4,
        "user-id": "jsmith",
        "status": "Running",
        "status-time": 1700000050000,
        "docker-image": "busybox:latest",
        "inputs": [
            {
                "type": "wrapper-external",
                "name": "session",
                "value": "/archive/experiments/E1",
            }
        ],
        "history": [
            {"status": "Running", "time-recorded": 1700000040000},
            {
                "status": "Created",
                "time-recorded": 1700000030000,
                "entity-type": "user",
            },
        ],
    }
    fake_get(monkeypatch, [run, {**run, "id": 4, "history": []}])
    found = asyncio.run(process.runs(Settings(), "t", "P1", LaunchIds()))
    assert found[0] == {
        "id": 3,
        "session": "E1",
        "scan": None,
        "wrapperId": 4,
        "commandId": 1,
        "root": "session",
        "image": "busybox:latest",
        "status": "Running",
        "phase": "live",
        "outcome": None,
        "at": 1700000050000,
        "launched": 1700000030000,
        "launch": "",
        "workflow": "",
        "user": "jsmith",
        "backend": "",
    }
    assert found[1]["launched"] is None


@pytest.mark.parametrize(
    "status, phase, outcome",
    [
        ("Complete", "final", "complete"),
        ("Failed", "final", "failed"),
        ("Failed (Killed)", "final", "cancelled"),
        ("Killed", "final", "cancelled"),
        ("Died", "final", "failed"),
        ("Error", "final", "failed"),
        ("Running", "live", None),
        ("Finalizing", "live", None),
        ("Waiting", "live", None),
        ("Something new", "live", None),
        ("", "live", None),
    ],
)
def test_each_run_says_whether_it_is_over_and_how_it_ended(
    monkeypatch, status, phase, outcome
):
    fake_get(monkeypatch, [{"id": 1, "status": status, "inputs": [TARGET]}])
    [run] = asyncio.run(process.runs(Settings(), "t", "P1", LaunchIds()))
    assert (run["phase"], run["outcome"]) == (phase, outcome)


def test_a_commands_wrappers_name_its_runs(monkeypatch):
    asked = fake_get(
        monkeypatch,
        {
            "id": 1,
            "name": "debug",
            "xnat": [
                {"id": 4, "name": "debug-session", "label": "Debug a session"},
                {"id": 5, "name": "debug-scan"},
                {"id": 6, "name": "debug-file-session", "label": "Debug - file"},
                {"id": 7, "name": "debug-file-scan", "label": "Debug - file"},
            ],
        },
    )
    found = asyncio.run(process.wrappers(Settings(), "t", 1))
    assert asked == [("/xapi/commands/1", {})]
    assert found == [
        {"wrapperId": 4, "name": "debug-session", "label": "Debug a session"},
        {"wrapperId": 5, "name": "debug-scan", "label": "debug-scan"},
        {
            "wrapperId": 6,
            "name": "debug-file-session",
            "label": "Debug - file (debug-file-session)",
        },
        {
            "wrapperId": 7,
            "name": "debug-file-scan",
            "label": "Debug - file (debug-file-scan)",
        },
    ]
    with pytest.raises(HTTPException):
        asyncio.run(process.wrappers(Settings(), "t", True))


def test_a_runs_launch_time_may_come_as_a_date_string(monkeypatch):
    run = {
        "id": 3,
        "wrapper-id": 4,
        "inputs": [
            {
                "type": "wrapper-external",
                "name": "session",
                "value": "/archive/experiments/E1",
            }
        ],
        "history": [
            {"status": "Running", "time-recorded": "2026-12-11T09:00:05.000+0000"},
            {"status": "Created", "time-recorded": "2026-12-11T09:00:00.000+0000"},
        ],
    }
    fake_get(monkeypatch, [run])
    [found] = asyncio.run(process.runs(Settings(), "t", "P1", LaunchIds()))
    assert found["launched"] == "2026-12-11T09:00:00.000+0000"


def test_a_cancelled_run_stays_cancelled_when_kubernetes_reports_it_failed(monkeypatch):
    run = {
        "id": 21,
        "wrapper-id": 4,
        "status": "Failed",
        "backend": "kubernetes",
        "inputs": [
            {
                "type": "wrapper-external",
                "name": "session",
                "value": "/archive/experiments/E1",
            }
        ],
        "history": [
            {"status": "Created", "time-recorded": "2026-12-11T17:58:49.892+0000"},
            {"status": "kill", "time-recorded": "2026-12-11T17:58:54.351+0000"},
            {"status": "Failed", "time-recorded": "2026-12-11T17:59:24.934+0000"},
        ],
    }
    failed = {**run, "id": 22, "history": run["history"][:1] + run["history"][2:]}
    fake_get(monkeypatch, [run, failed])
    found = asyncio.run(process.runs(Settings(), "t", "P1", LaunchIds()))
    assert [(r["status"], r["backend"]) for r in found] == [
        ("Failed (Killed)", "kubernetes"),
        ("Failed", "kubernetes"),
    ]
