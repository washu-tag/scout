import asyncio
import json

import psycopg
import pytest
from data_explorer_app import process, xnat
from data_explorer_app.settings import Settings
from fakexnat import FakeXnat, install
from fakexnat import User as XnatUser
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


@pytest.fixture
def cs(monkeypatch):
    """Container Service, as `t`, an owner of P1 and P2, jsmith, an owner of P1, and erin, a
    member of P1, see it, offering a session command and a scan command."""
    fake = install(
        monkeypatch,
        FakeXnat(
            [],
            {
                "t": XnatUser(
                    readable={"P1", "P2"}, roles={"P1": "Owners", "P2": "Owners"}
                ),
                "jsmith": XnatUser(readable={"P1"}, roles={"P1": "Owners"}),
                "erin": XnatUser(readable={"P1"}, roles={"P1": "Members"}),
            },
        ),
    )
    fake.offer(4, "debug-session", inputs=("command", "output-file"))
    fake.offer(5, "debug-scan", "scan", ("xnat:imageScanData",))
    return fake


def asked(fake) -> list[tuple[str, dict]]:
    return [(path, params) for _, path, params, *_ in fake.calls]


def posted(fake) -> list[tuple[str, dict]]:
    return [(c[1], json.loads(c[3])) for c in fake.calls if c[0] == "POST"]


def test_inputs_are_the_commands_own_settings_without_secrets(cs):
    cs.launch_ui["4"] = LAUNCH_UI
    found = asyncio.run(process.inputs(Settings(), "t", "P1", 4, "session", "E1", None))
    assert asked(cs) == [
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
def test_inputs_check_every_value_that_goes_into_the_path(cs, args):
    cs.launch_ui["4"] = LAUNCH_UI
    with pytest.raises(HTTPException) as exc:
        asyncio.run(process.inputs(Settings(), "t", *args))
    assert exc.value.status_code == 400
    assert cs.calls == []


def launch(fake, chosen, sessions=("E1",)):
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
    return posted(fake)


def test_a_launch_sends_the_chosen_inputs_with_every_target(cs):
    calls = launch(cs, {"command": "ls /input", "output-file": "ls.txt"})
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
    cs, chosen
):
    with pytest.raises(HTTPException) as exc:
        launch(cs, chosen)
    assert exc.value.status_code == 400
    assert cs.calls == []


@pytest.fixture
def as_jsmith(signed_in, readable):
    """Signed in as jsmith where launching is on, reading the sessions in `placed`,
    {session: project}."""

    def client(placed=None):
        readable({"jsmith": placed or {}})
        return signed_in(allow_launch=True)

    return client


def test_the_page_reads_inputs_and_launches_with_them(cs, as_jsmith):
    cs.launch_ui["4"] = LAUNCH_UI
    client = as_jsmith({"E1": "P1"})
    query = "project=P1&wrapperId=4&root=session&session=E1"
    found = client.get(f"/api/process/inputs?{query}").json()["inputs"]
    assert [i["name"] for i in found] == ["command", "output-file", "token"]
    assert asked(cs)[0][0] == "/xapi/projects/P1/wrappers/4/bulklaunch"
    body = {"wrapperId": 4, "root": "session", "sessions": ["E1"]}
    response = client.post(
        "/api/process/launch", json={**body, "inputs": {"command": "pwd"}}
    )
    assert response.json()["launched"] == 1
    assert [b for _, b in posted(cs)] == [
        {"command": "pwd", "session": '["/archive/experiments/E1"]'}
    ]
    assert cs.calls[-1][4] == "jsmith"


def test_a_scan_command_launches_on_each_scan_in_its_sessions_project(cs):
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
    assert posted(cs) == [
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


def test_runs_name_the_scan_a_scan_command_ran_on(cs):
    def container(n, value):
        return {
            "id": n,
            "user-id": "jsmith",
            "wrapper-id": 5,
            "status": "Running",
            "status-time": 1700000000000,
            "inputs": [{"type": "wrapper-external", "name": "scan", "value": value}],
        }

    cs.containers["P1"] = [
        container(1, "/archive/experiments/E1/scans/3"),
        container(2, "/archive/experiments/E1"),
        container(3, "/archive/experiments/E1/scans/AX CHEST"),
        container(4, "/archive/experiments/E1/resources/NIFTI"),
    ]
    found = asyncio.run(process.runs(Settings(), "t", "P1"))
    assert [(r["id"], r["session"], r["scan"]) for r in found] == [
        (1, "E1", "3"),
        (2, "E1", None),
    ]


def test_the_page_launches_on_scans_it_can_read(cs, as_jsmith):
    client = as_jsmith({"E1": "P1"})
    body = {"wrapperId": 5, "root": "scan", "scans": {"E1": ["3"]}}
    response = client.post("/api/process/launch", json=body)
    assert response.json().get("launched") == 1, response.text
    [made] = client.app.state.launches.rows
    assert (made["username"], made["projects"]) == (
        "jsmith",
        {"P1": {"launch": "bulk-1", "taken": 1}},
    )
    assert posted(cs) == [
        (
            "/xapi/projects/P1/wrappers/5/root/scan/bulklaunch",
            {"scan": '["/archive/experiments/E1/scans/3"]'},
        )
    ]
    other = {**body, "scans": {"E9": ["3"]}}
    assert client.post("/api/process/launch", json=other).status_code == 404
    listed = {**body, "scans": [{"session": "E1", "scan": "3"}]}
    assert client.post("/api/process/launch", json=listed).status_code == 422
    none = {"wrapperId": 5, "root": "scan"}
    assert client.post("/api/process/launch", json=none).status_code == 400


def test_a_launch_xnat_took_is_answered_though_it_couldnt_be_recorded(
    cs, as_jsmith, monkeypatch, caplog
):
    from data_explorer_app.delivery import UNRECORDED

    client = as_jsmith({"E1": "P1"})

    async def down(*args):
        raise psycopg.OperationalError("Postgres is out of reach")

    monkeypatch.setattr(client.app.state.launches, "answer", down)
    body = {"wrapperId": 5, "root": "scan", "scans": {"E1": ["3"]}}
    with caplog.at_level("WARNING"):
        answer = client.post("/api/process/launch", json=body)
    assert answer.status_code == 200, answer.text
    assert (answer.json()["launched"], answer.json()["unrecorded"]) == (1, UNRECORDED)
    assert "couldn't record" in caplog.text


def a_run(fake, launcher="t", **more):
    fake.containers["P1"] = [
        {"id": 12, "user-id": launcher, "inputs": [TARGET], **more}
    ]


def test_a_log_is_read_whole_then_tailed_from_where_xnat_says(cs):
    a_run(cs)
    cs.logs[("12", "stdout")] = [
        {"content": "hello\n", "fromFile": False, "timestamp": "2026-12-11T15:00:01Z"},
        {"content": "world\n", "fromFile": False, "timestamp": "2026-12-11T15:00:09Z"},
        {"content": "hello\nworld\n", "fromFile": True, "timestamp": "-1"},
    ]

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
    assert asked(cs) == [
        ("/xapi/containers/12/logSince/stdout", {}),
        ("/xapi/containers/12/logSince/stdout", {"since": "2026-12-11T15:00:01Z"}),
        ("/xapi/containers/12/logSince/stdout", {"since": "2026-12-11T15:00:09Z"}),
    ]


@pytest.mark.parametrize(
    "args",
    [("1/../2", "stdout", None), ("12", "env", None), ("12", "stdout", "x&y=1")],
)
def test_a_log_request_checks_what_goes_into_the_path(cs, args):
    with pytest.raises(HTTPException) as exc:
        asyncio.run(process.log(Settings(), "t", *args))
    assert exc.value.status_code == 400
    assert cs.calls == []


def log_of(fake, text: str) -> dict:
    fake.logs[("12", "stderr")] = [
        {"content": text, "fromFile": True, "timestamp": "-1"}
    ]
    return asyncio.run(process.log(Settings(), "t", 12, "stderr", None))


def test_a_log_is_read_whole_up_to_its_cap_however_xnat_escapes_it(cs):
    a_run(cs)
    escaped = "\n" * (xnat.TEXT_BYTES - 1000)
    assert log_of(cs, escaped) == {
        "text": escaped,
        "since": None,
        "done": True,
        "whole": True,
        "tooLarge": False,
    }


def test_a_large_log_or_a_refusal_says_so_plainly(cs):
    a_run(cs)
    for size in (xnat.TEXT_BYTES + 1, 2 * xnat.TEXT_BYTES + 1):
        found = log_of(cs, "x" * size)
        assert found["tooLarge"] and found["text"] == ""
    cs.logs[("12", "stderr")] = [{"content": "secret", "timestamp": "-1"}]
    with pytest.raises(HTTPException) as exc:
        asyncio.run(process.log(Settings(), "erin", 12, "stderr", None))
    assert exc.value.status_code == 403
    assert "launched it" in exc.value.detail


def post_paths(fake) -> list[str]:
    return [path for method, path, *_ in fake.calls if method == "POST"]


def test_a_run_is_cancelled_in_its_project_as_the_user(cs):
    a_run(cs, status="Running")
    on = Settings(allow_launch=True)
    asyncio.run(process.kill(on, "t", "P1", 12))
    assert post_paths(cs) == ["/xapi/projects/P1/containers/12/kill"]
    assert cs.containers["P1"][0]["status"] == "Failed (Killed)"
    for project, run in (("..", 12), ("P1", "12/../13"), ("P1", "x")):
        with pytest.raises(HTTPException) as exc:
            asyncio.run(process.kill(on, "t", project, run))
        assert exc.value.status_code == 400
    with pytest.raises(HTTPException) as exc:
        asyncio.run(process.kill(Settings(), "t", "P1", 12))
    assert exc.value.status_code == 403
    assert post_paths(cs) == ["/xapi/projects/P1/containers/12/kill"]


def test_a_refused_cancel_says_who_may(cs):
    a_run(cs, status="Running")
    with pytest.raises(HTTPException) as exc:
        asyncio.run(process.kill(Settings(allow_launch=True), "erin", "P1", 12))
    assert exc.value.status_code == 403
    assert "launched it" in exc.value.detail
    assert cs.containers["P1"][0]["status"] == "Running"


def test_a_cancel_needs_a_same_origin_json_post(cs, as_jsmith):
    a_run(cs, launcher="jsmith", status="Running")
    client = as_jsmith()
    url = "/api/process/runs/12/kill"
    assert client.post(url, json={"project": "P1"}).json() == {"ok": True}
    assert (
        client.post(url, json={"project": "P1"}, headers={"origin": "x"}).status_code
        == 405
    )
    assert client.get(url).status_code == 404
    assert post_paths(cs) == ["/xapi/projects/P1/containers/12/kill"]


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


def test_a_runs_detail_never_carries_its_environment_or_secrets(cs):
    cs.containers["P1"] = [CONTAINER]
    found = asyncio.run(process.detail(Settings(), "t", "12"))
    assert asked(cs) == [("/xapi/containers/12", {})]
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


def test_another_users_run_shows_only_what_xnat_leaves_in(cs):
    cs.containers["P1"] = [CONTAINER]
    found = asyncio.run(process.detail(Settings(), "erin", 12))
    assert found["redacted"] is True and found["inputs"] == []
    assert (found["status"], found["user"]) == ("Failed", "jsmith")
    assert "ls /input" not in json.dumps(found)
    with pytest.raises(HTTPException) as exc:
        asyncio.run(process.detail(Settings(), "t", "12/../env"))
    assert exc.value.status_code == 400


def test_a_launch_names_the_sessions_xnat_took(cs):
    cs.refused_targets["/archive/experiments/E2/scans/3"] = "no"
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
        "launchIds": {"E1": "bulk-1"},
        "refused": {"E2": "no"},
        "scans": {
            "E1": {"launched": ["3", "4"], "refused": {}},
            "E2": {"launched": [], "refused": {"3": "no"}},
        },
    }


def test_a_session_xnat_took_any_scan_of_did_start(cs):
    cs.refused_targets["/archive/experiments/E1/scans/4"] = "not this one"
    cs.refused_targets["/archive/experiments/E2/scans/3"] = "no"
    cs.refused_targets["/archive/experiments/E2/scans/4"] = "not this one either"
    result = asyncio.run(
        process.launch(
            Settings(allow_launch=True),
            "t",
            5,
            "scan",
            [("E1", "3"), ("E1", "4"), ("E2", "3"), ("E2", "4")],
            {"E1": "P1", "E2": "P1"},
        )
    )
    assert result["launchIds"] == {"E1": "bulk-1"}
    assert result["refused"] == {"E2": "no"}
    assert result["scans"] == {
        "E1": {"launched": ["3"], "refused": {"4": "not this one"}},
        "E2": {"launched": [], "refused": {"3": "no", "4": "not this one either"}},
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


def test_project_defaults_change_only_the_inputs_named(cs):
    cs.configs[("P1", "4")] = json.loads(json.dumps(CONFIG))
    on = Settings(allow_launch=True)
    asyncio.run(process.save_defaults(on, "t", "P1", 4, {"command": "ls /input"}))
    [read, (method, path, params, _, _)] = cs.calls
    assert read[:3] == ("GET", "/xapi/projects/P1/wrappers/4/config", {})
    assert (method, path) == ("POST", "/xapi/projects/P1/wrappers/4/config")
    assert params == {"enable": "false"}
    body = cs.configs[("P1", "4")]
    assert body["inputs"]["command"]["default-value"] == "ls /input"
    assert body["inputs"]["output-file"] == CONFIG["inputs"]["output-file"]
    assert body["outputs"] == CONFIG["outputs"]
    for values in ({"nope": "x"}, {"command": "a; b"}, {"command": 1}):
        with pytest.raises(HTTPException) as exc:
            asyncio.run(process.save_defaults(on, "t", "P1", 4, values))
        assert exc.value.status_code == 400
    with pytest.raises(HTTPException) as exc:
        asyncio.run(process.save_defaults(on, "erin", "P1", 4, {"command": "pwd"}))
    assert exc.value.status_code == 403 and "owners" in exc.value.detail
    assert len(post_paths(cs)) == 1


def test_defaults_need_a_same_origin_json_put(cs, as_jsmith):
    cs.configs[("P1", "4")] = json.loads(json.dumps(CONFIG))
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
    assert post_paths(cs) == ["/xapi/projects/P1/wrappers/4/config"]
    assert cs.configs[("P1", "4")]["inputs"]["command"]["default-value"] == "pwd"


AVAILABLE = [
    {
        "wrapper-id": 4,
        "command-id": 1,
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


def test_commands_are_every_one_xnat_offers_or_the_sites_list(cs):
    cs.available = AVAILABLE
    found = asyncio.run(process.commands(Settings(), "t", "P1", "xnat:ctSessionData"))
    assert [c["wrapperId"] for c in found] == [4, 9]
    assert [c["commandId"] for c in found] == [1, None]
    assert "enabled" not in found[0]
    site = Settings(processing_commands=["DCM2NIIX"])
    found = asyncio.run(process.commands(site, "t", "P1", "xnat:ctSessionData"))
    assert [c["name"] for c in found] == ["dcm2niix-scan"]
    site = Settings(processing_commands=["debug-session"])
    found = asyncio.run(process.commands(site, "t", "P1", "xnat:ctSessionData"))
    assert [c["wrapperId"] for c in found] == [4]


@pytest.mark.parametrize(
    "settings, off",
    [
        (Settings(allow_launch=True), {4}),
        (Settings(allow_launch=True, processing_commands=["dcm2niix"]), set()),
    ],
    ids=["off_site_wide", "off_the_sites_list"],
)
def test_a_command_the_site_leaves_out_is_neither_offered_nor_launched(
    cs, settings, off
):
    cs.site_off |= off
    found = asyncio.run(process.commands(settings, "t", "P1", "xnat:imageSessionData"))
    assert found == []
    with pytest.raises(HTTPException) as exc:
        asyncio.run(
            process.launch(settings, "t", 4, "session", [("E1", None)], {"E1": "P1"})
        )
    assert exc.value.status_code == 403
    assert posted(cs) == []


def test_a_launch_goes_only_to_projects_where_xnat_offers_the_command(cs):
    cs.available = [c for c in cs.available if c["wrapper-id"] != 4]
    cs.offer(4, "debug-session", projects={"P2"})
    result = asyncio.run(
        process.launch(
            Settings(allow_launch=True),
            "t",
            4,
            "session",
            [("E1", None), ("E2", None)],
            {"E1": "P1", "E2": "P2"},
        )
    )
    assert result["refused"] == {
        "E1": "P1: XNAT doesn't offer you this command, or it is turned off."
    }
    assert [p for p, _ in posted(cs)] == [
        "/xapi/projects/P2/wrappers/4/root/session/bulklaunch"
    ]
    with pytest.raises(HTTPException) as exc:
        asyncio.run(
            process.launch(
                Settings(allow_launch=True), "t", 4, "scan", [("E2", "3")], {"E2": "P2"}
            )
        )
    assert exc.value.status_code == 400


def test_runs_carry_their_launch_from_the_listing_of_the_projects_workflows(cs):
    cs.containers["P1"] = [
        {"id": n, "wrapper-id": 4, "workflow-id": w, "inputs": [TARGET]}
        for n, w in ((1, "11"), (2, "12"), (3, None), (4, "../x"), (5, "13"))
    ]
    cs.workflows = [
        {"wfid": 11, "externalId": "P1", "jobID": "bulk-a1", "justification": LAUNCHED},
        {"wfid": 12, "externalId": "P1", "jobID": "bulk-a1", "justification": LAUNCHED},
        {"wfid": 13, "externalId": "P11", "jobID": "bulk-z", "justification": LAUNCHED},
    ]
    found = asyncio.run(process.runs(Settings(), "t", "P1"))
    assert [r["launch"] for r in found] == ["bulk-a1", "bulk-a1", "", "", ""]
    assert [p for p, _ in posted(cs)] == ["/xapi/workflows"]
    assert posted(cs)[0][1]["filters"]["externalId"] == {
        "backend": "sql_string",
        "like": "P1",
    }


def test_runs_show_without_the_batch_launch_plugin_as_launches_of_their_own(cs):
    cs.containers["P1"] = [
        {"id": 1, "wrapper-id": 4, "workflow-id": "11", "inputs": [TARGET]}
    ]
    cs.workflows = [
        {"wfid": 11, "externalId": "P1", "jobID": "bulk-a1", "justification": LAUNCHED}
    ]
    cs.plugin = False
    [found] = asyncio.run(process.runs(Settings(), "t", "P1"))
    assert (found["id"], found["launch"]) == (1, "")


LAUNCHED = "Container launch"
TARGET = {
    "type": "wrapper-external",
    "name": "session",
    "value": "/archive/experiments/E1",
}


def test_runs_say_when_and_how_each_was_launched(cs):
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
    cs.containers["P1"] = [run, {**run, "id": 4, "history": []}]
    found = asyncio.run(process.runs(Settings(), "t", "P1"))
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
def test_each_run_says_whether_it_is_over_and_how_it_ended(cs, status, phase, outcome):
    cs.containers["P1"] = [{"id": 1, "status": status, "inputs": [TARGET]}]
    [run] = asyncio.run(process.runs(Settings(), "t", "P1"))
    assert (run["phase"], run["outcome"]) == (phase, outcome)


def test_a_commands_wrappers_name_its_runs_and_say_what_they_run_on(cs):
    cs.commands["1"] = {
        "id": 1,
        "name": "debug",
        "xnat": [
            {
                "id": 4,
                "name": "debug-session",
                "label": "Debug a session",
                "contexts": ["xnat:imageSessionData", "xnat:mrSessionData", "../x", 3],
            },
            {"id": 5, "name": "debug-scan", "contexts": ["xnat:imageScanData"]},
            {"id": 6, "name": "debug-file-session", "label": "Debug - file"},
            {"id": 7, "name": "debug-file-scan", "label": "Debug - file"},
        ],
    }
    found = asyncio.run(process.wrappers(Settings(), "t", 1))
    assert asked(cs) == [("/xapi/commands/1", {})]
    assert found == [
        {
            "wrapperId": 4,
            "name": "debug-session",
            "label": "Debug a session",
            "contexts": ["xnat:imageSessionData", "xnat:mrSessionData"],
        },
        {
            "wrapperId": 5,
            "name": "debug-scan",
            "label": "debug-scan",
            "contexts": ["xnat:imageScanData"],
        },
        {
            "wrapperId": 6,
            "name": "debug-file-session",
            "label": "Debug - file (debug-file-session)",
            "contexts": [],
        },
        {
            "wrapperId": 7,
            "name": "debug-file-scan",
            "label": "Debug - file (debug-file-scan)",
            "contexts": [],
        },
    ]
    with pytest.raises(HTTPException):
        asyncio.run(process.wrappers(Settings(), "t", True))


def test_a_runs_launch_time_may_come_as_a_date_string(cs):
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
    cs.containers["P1"] = [run]
    [found] = asyncio.run(process.runs(Settings(), "t", "P1"))
    assert found["launched"] == "2026-12-11T09:00:00.000+0000"


def test_a_cancelled_run_stays_cancelled_when_kubernetes_reports_it_failed(cs):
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
    cs.containers["P1"] = [run, failed]
    found = asyncio.run(process.runs(Settings(), "t", "P1"))
    assert [(r["status"], r["backend"]) for r in found] == [
        ("Failed (Killed)", "kubernetes"),
        ("Failed", "kubernetes"),
    ]
