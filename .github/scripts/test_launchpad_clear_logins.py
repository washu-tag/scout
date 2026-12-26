"""The launchpad chart's settings for clearing app logins (ADR 0051)."""

import json
import subprocess
from pathlib import Path

import pytest
import yaml

BASE = {"catalog": {"discovery": {"image": {"tag": "test"}}}}
# clearSettings.test.ts reads the same file, so the chart and the server agree on the format.
LISTS = json.loads(
    Path("launchpad/src/lib/clearSettings.fixture.json").read_text(encoding="utf-8")
)
ON = {"clearAppLogins": True, "edgeUserHeader": "X-User"}
NAMES = [
    "LAUNCHPAD_CLEAR_APP_LOGINS",
    "LAUNCHPAD_EDGE_USER_HEADER",
    "LAUNCHPAD_JUPYTER_HUBS",
    "LAUNCHPAD_APP_COOKIES",
    "LAUNCHPAD_CLEAR_HOSTS",
    "LAUNCHPAD_CLEAR_MARKERS_SINCE",
]


def template(tmp_path, auth):
    path = tmp_path / "values.yaml"
    path.write_text(yaml.safe_dump({**BASE, "auth": auth}))
    return subprocess.run(
        ["helm", "template", "t", "helm/launchpad", "-f", str(path)],
        capture_output=True,
        text=True,
    )


def env(tmp_path, auth):
    result = template(tmp_path, auth)
    assert result.returncode == 0, result.stderr
    docs = [d for d in yaml.safe_load_all(result.stdout) if d]
    (pod,) = [d["spec"]["template"]["spec"] for d in docs if d["kind"] == "Deployment"]
    return {
        e["name"]: e.get("value")
        for e in pod["containers"][0]["env"]
        if e["name"] in NAMES
    }


def test_defaults_add_nothing(tmp_path):
    assert env(tmp_path, {}) == {}


def test_all_settings_reach_the_server(tmp_path):
    since = "2026-01-15T14:30:00Z"
    got = env(tmp_path, {**ON, **LISTS, "clearMarkersSince": since})
    assert list(got) == NAMES
    assert got["LAUNCHPAD_CLEAR_APP_LOGINS"] == "true"
    assert got["LAUNCHPAD_EDGE_USER_HEADER"] == "X-User"
    assert json.loads(got["LAUNCHPAD_JUPYTER_HUBS"]) == LISTS["jupyterHubs"]
    assert json.loads(got["LAUNCHPAD_APP_COOKIES"]) == LISTS["appCookies"]
    assert json.loads(got["LAUNCHPAD_CLEAR_HOSTS"]) == LISTS["clearHosts"]
    assert got["LAUNCHPAD_CLEAR_MARKERS_SINCE"] == since


@pytest.mark.parametrize("switch,on", [(True, True), ("true", True), ("false", False)])
def test_switch_as_boolean_or_text(tmp_path, switch, on):
    got = env(tmp_path, {**ON, "clearAppLogins": switch})
    assert got.get("LAUNCHPAD_CLEAR_APP_LOGINS") == ("true" if on else None)


@pytest.mark.parametrize(
    "auth,message",
    [
        ({"clearAppLogins": True}, "auth.clearAppLogins needs auth.edgeUserHeader"),
        ({"clearAppLogins": "yes"}, "auth.clearAppLogins must be true or false"),
        (
            {**ON, "keycloak": {"enabled": False}},
            "auth.clearAppLogins needs auth.keycloak.enabled",
        ),
        (
            {"jupyterHubs": [LISTS["jupyterHubs"][0], {"host": "a", "basePath": "/"}]},
            "auth.jupyterHubs[1] needs host, basePath and userHosts (true or false)",
        ),
        (
            {"jupyterHubs": [{"host": "a", "basePath": "/", "userHosts": "true"}]},
            "auth.jupyterHubs[0] needs host, basePath and userHosts (true or false)",
        ),
        (
            {"appCookies": [{"host": "a", "name": "b"}]},
            "auth.appCookies[0] needs host, name and path",
        ),
    ],
)
def test_incomplete_settings_do_not_render(tmp_path, auth, message):
    result = template(tmp_path, auth)
    assert result.returncode != 0
    assert message in result.stderr


ROUTE = {
    "enabled": True,
    "host": "scout.example.com",
    "excludedHosts": ["keycloak.scout.example.com", "auth.scout.example.com"],
}
PATH = "Path(`/.scout/clear-login`) && (Method(`GET`) || Method(`POST`))"


def render(tmp_path, values):
    path = tmp_path / "values.yaml"
    path.write_text(yaml.safe_dump({**BASE, **values}))
    return subprocess.run(
        ["helm", "template", "t", "helm/launchpad", "-n", "core", "-f", str(path)],
        capture_output=True,
        text=True,
    )


def clear_routes(tmp_path, values):
    result = render(tmp_path, values)
    assert result.returncode == 0, result.stderr
    return [
        d
        for d in yaml.safe_load_all(result.stdout)
        if d and d["kind"] == "IngressRoute"
    ]


@pytest.mark.parametrize("enabled", [False, "false"])
def test_no_clear_route_unless_enabled(tmp_path, enabled):
    assert clear_routes(tmp_path, {}) == []
    route = {**ROUTE, "enabled": enabled}
    assert clear_routes(tmp_path, {"clearLoginRoute": route}) == []


@pytest.mark.parametrize("enabled", [True, "true"])
def test_clear_route_of_the_app_hosts(tmp_path, enabled):
    (route,) = clear_routes(
        tmp_path, {"clearLoginRoute": {**ROUTE, "enabled": enabled}}
    )
    assert route["metadata"]["name"] == "t-launchpad-clear-login"
    assert route["spec"]["entryPoints"] == ["websecure"]
    assert route["spec"]["tls"] == {}
    (rule,) = route["spec"]["routes"]
    assert rule == {
        "kind": "Rule",
        "match": "HostRegexp(`^[a-z0-9-]+\\.scout\\.example\\.com$`)"
        " && !Host(`keycloak.scout.example.com`) && !Host(`auth.scout.example.com`)"
        f" && {PATH}",
        "priority": 20000,
        "services": [{"name": "t-launchpad", "port": 3000}],
    }


def test_clear_route_of_the_hosts_per_user(tmp_path):
    hubs = [
        {"host": "jupyter.scout.example.com", "basePath": "/", "userHosts": True},
        {"host": "hub.scout.example.com", "basePath": "/", "userHosts": False},
    ]
    values = {"clearLoginRoute": ROUTE, "auth": {"jupyterHubs": hubs}}
    (route,) = clear_routes(tmp_path, values)
    apps, users = route["spec"]["routes"]
    assert users == {
        **apps,
        "match": f"HostRegexp(`^[a-z0-9-]+\\.jupyter\\.scout\\.example\\.com$`) && {PATH}",
    }


def test_clear_route_takes_the_host_of_the_ingress(tmp_path):
    values = {
        "clearLoginRoute": {"enabled": True},
        "ingress": {"hosts": [{"host": "home.example.com", "paths": []}]},
    }
    (route,) = clear_routes(tmp_path, values)
    assert r"\.home\.example\.com$" in route["spec"]["routes"][0]["match"]


def test_clear_route_without_a_host_does_not_render(tmp_path):
    result = render(
        tmp_path, {"clearLoginRoute": {"enabled": True}, "ingress": {"hosts": []}}
    )
    assert result.returncode != 0
    assert "clearLoginRoute.enabled needs clearLoginRoute.host" in result.stderr
