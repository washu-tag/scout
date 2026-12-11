import asyncio
import json

import pytest
from data_explorer_app import process, search, xnat
from data_explorer_app.app import create_app
from data_explorer_app.auth import User, get_user
from data_explorer_app.oidc import SESSION_COOKIE
from data_explorer_app.settings import Settings
from fastapi import HTTPException
from fastapi.testclient import TestClient

ORIGIN = {"origin": "https://data-explorer.localtest.me:9443"}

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
            list(sessions),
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


def as_jsmith(monkeypatch, placed=None):
    async def lookup(viewer, ids):
        return {i: {"project": p} for i, p in (placed or {}).items() if i in ids}

    monkeypatch.setattr(search, "placed", lookup)
    app = create_app(Settings(session_secret="x" * 32, allow_launch=True))
    app.dependency_overrides[get_user] = lambda: User(username="jsmith", token="t")
    client = TestClient(app, headers=ORIGIN)
    client.cookies.set(SESSION_COOKIE, app.state.cookies.seal({"rt": "r"}))
    return client


def test_the_page_reads_inputs_and_launches_with_them(monkeypatch):
    asked = fake_get(monkeypatch, LAUNCH_UI)
    client = as_jsmith(monkeypatch, {"E1": "P1"})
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
