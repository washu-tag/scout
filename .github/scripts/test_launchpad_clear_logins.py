"""The launchpad chart's settings for clearing app logins (ADR 0051)."""

import json
import subprocess

import pytest
import yaml

BASE = {"catalog": {"discovery": {"image": {"tag": "test"}}}}
LISTS = {
    "clearHosts": ["report-viewer.scout.example.com"],
    "jupyterHubs": [{"host": "jupyter.scout.example.com", "userHosts": True}],
    "appCookies": [
        {"host": "chat.scout.example.com", "name": "refresh_token", "path": "/x"}
    ],
}
ON = {"clearAppLogins": True, "edgeUserHeader": "X-User"}
NAMES = [
    "LAUNCHPAD_CLEAR_APP_LOGINS",
    "LAUNCHPAD_EDGE_USER_HEADER",
    "LAUNCHPAD_CLEAR_HOSTS",
    "LAUNCHPAD_JUPYTER_HUBS",
    "LAUNCHPAD_APP_COOKIES",
    "LAUNCHPAD_CLEAR_MARKERS_SINCE",
]


def render(tmp_path, values):
    path = tmp_path / "values.yaml"
    path.write_text(yaml.safe_dump({**BASE, **values}))
    return subprocess.run(
        ["helm", "template", "t", "helm/launchpad", "-n", "core", "-f", str(path)],
        capture_output=True,
        text=True,
    )


def objects(tmp_path, values, kind):
    result = render(tmp_path, values)
    assert result.returncode == 0, result.stderr
    return [d for d in yaml.safe_load_all(result.stdout) if d and d["kind"] == kind]


def env(tmp_path, auth):
    (pod,) = objects(tmp_path, {"auth": auth}, "Deployment")
    variables = pod["spec"]["template"]["spec"]["containers"][0]["env"]
    return {e["name"]: e.get("value") for e in variables if e["name"] in NAMES}


def test_defaults_add_nothing(tmp_path):
    assert env(tmp_path, {}) == {}


def test_all_settings_reach_the_server(tmp_path):
    since = "2026-01-15T14:30:00Z"
    got = env(tmp_path, {**ON, **LISTS, "clearMarkersSince": since})
    assert list(got) == NAMES
    assert got["LAUNCHPAD_CLEAR_APP_LOGINS"] == "true"
    assert got["LAUNCHPAD_EDGE_USER_HEADER"] == "X-User"
    assert json.loads(got["LAUNCHPAD_CLEAR_HOSTS"]) == LISTS["clearHosts"]
    assert json.loads(got["LAUNCHPAD_JUPYTER_HUBS"]) == LISTS["jupyterHubs"]
    assert json.loads(got["LAUNCHPAD_APP_COOKIES"]) == LISTS["appCookies"]
    assert got["LAUNCHPAD_CLEAR_MARKERS_SINCE"] == since


@pytest.mark.parametrize("switch,on", [(True, True), ("true", True), ("false", False)])
def test_switch_as_boolean_or_text(tmp_path, switch, on):
    got = env(tmp_path, {**ON, "clearAppLogins": switch})
    assert got.get("LAUNCHPAD_CLEAR_APP_LOGINS") == ("true" if on else None)


def test_a_switch_that_is_not_true_or_false_does_not_render(tmp_path):
    result = render(tmp_path, {"auth": {"clearAppLogins": "yes"}})
    assert result.returncode != 0
    assert "auth.clearAppLogins must be true or false" in result.stderr


ROUTE = {"enabled": True, "host": "scout.example.com"}
PATH = "Path(`/.scout/clear-login`) && (Method(`GET`) || Method(`POST`))"


def clear_routes(tmp_path, values):
    return objects(tmp_path, values, "IngressRoute")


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
        "match": f"HostRegexp(`^[a-z0-9-]+\\.scout\\.example\\.com$`) && {PATH}",
        "priority": 20000,
        "services": [{"name": "t-launchpad", "port": 3000}],
    }


def test_a_site_cannot_move_the_clear_route(tmp_path):
    """Below the open-in-launchpad redirect (10000) or off HTTPS, no host could be cleared."""
    route = {**ROUTE, "priority": 1, "entryPoints": ["web"]}
    (got,) = clear_routes(tmp_path, {"clearLoginRoute": route})
    assert got["spec"]["entryPoints"] == ["websecure"]
    assert got["spec"]["routes"][0]["priority"] == 20000


def test_clear_route_of_the_hosts_per_user(tmp_path):
    hubs = [
        {"host": "jupyter.scout.example.com", "userHosts": True},
        {"host": "hub.scout.example.com", "userHosts": False},
    ]
    values = {"clearLoginRoute": ROUTE, "auth": {"jupyterHubs": hubs}}
    (route,) = clear_routes(tmp_path, values)
    apps, users = route["spec"]["routes"]
    assert users == {
        **apps,
        "match": f"HostRegexp(`^[a-z0-9-]+\\.jupyter\\.scout\\.example\\.com$`) && {PATH}",
    }


def test_clear_route_without_a_host_does_not_render(tmp_path):
    result = render(tmp_path, {"clearLoginRoute": {"enabled": True}})
    assert result.returncode != 0
    assert "clearLoginRoute.enabled needs clearLoginRoute.host" in result.stderr


@pytest.mark.parametrize(
    "auth,shown",
    [
        pytest.param({}, True, id="clearing off"),
        pytest.param(ON, False, id="clearing on, no JupyterHub"),
        pytest.param({**ON, **LISTS}, True, id="clearing on, a JupyterHub"),
    ],
)
def test_no_notebooks_tile_while_its_host_cannot_be_cleared(tmp_path, auth, shown):
    """A tile's host that cannot be cleared ends the sign-in."""
    configmaps = objects(tmp_path, {"auth": auth}, "ConfigMap")
    core = next(c for c in configmaps if c["metadata"]["name"].endswith("-catalog"))
    chips = yaml.safe_load(core["data"]["core.yaml"])["chips"]
    assert [c.get("enabled", True) for c in chips if c["id"] == "notebooks"] == [shown]
