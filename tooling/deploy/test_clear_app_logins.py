"""Clearing of app logins (ADR 0051) as a GitOps site gets it: gen_cluster_vars, the Flux
render of the launchpad with its per-mode edge values, then the launchpad chart."""

import json
import re

import pytest
import yaml

import ansible_render as ar
from gen_cluster_vars import build, check, main
from test_site_name_renders import helm_render, needs_flux_and_helm
from test_valkey_endpoints import flux_render

KEY = "launchpad_clear_app_logins"
MODES = [("on-prem", "true"), ("aws", "false")]
EDGE_USER = {
    "on-prem": "X-Auth-Request-Preferred-Username",
    "aws": "x-amzn-oidc-identity",
}
SETTINGS = (
    "LAUNCHPAD_CLEAR_APP_LOGINS",
    "LAUNCHPAD_EDGE_USER_HEADER",
    "LAUNCHPAD_CLEAR_HOSTS",
    "LAUNCHPAD_JUPYTER_HUBS",
    "LAUNCHPAD_APP_COOKIES",
)


@pytest.mark.parametrize("mode,default", MODES)
def test_the_default_follows_the_mode(values, required, mode, default):
    data = build(dict(values, service_mode=mode), required)
    assert data[KEY] == default
    assert check(data, required) == ([], [])


@pytest.mark.parametrize(
    "mode,site,written",
    [
        pytest.param("on-prem", "false", "false", id="on-prem off"),
        pytest.param("aws", "true", "true", id="aws on"),
    ],
)
def test_the_site_can_choose(values, required, mode, site, written):
    assert build({**values, "service_mode": mode, KEY: site}, required)[KEY] == written


@pytest.mark.parametrize(
    "switch,written",
    [
        pytest.param(True, "true", id="JSON true"),
        pytest.param(False, "false", id="JSON false"),
        pytest.param("True", "true", id="capital letter"),
        pytest.param("yes", None, id="yes is refused"),
        pytest.param("ture", None, id="typing error is refused"),
        pytest.param("", None, id="empty is refused"),
    ],
)
def test_cluster_vars_hold_only_true_or_false(
    values, tmp_path, capsys, switch, written
):
    source, out = tmp_path / "values.json", tmp_path / "cluster-vars.yaml"
    source.write_text(json.dumps({**values, KEY: switch}))
    args = ["--values", str(source), "-o", str(out)]
    if written is None:
        with pytest.raises(SystemExit):
            main(args)
        assert f"{KEY} must be true or false" in capsys.readouterr().err
        assert not out.exists()
    else:
        main(args)
        assert yaml.safe_load(out.read_text())["data"][KEY] == written


def launchpad(drop=(), **site):
    """The launchpad's settings, clear routes and Notebooks tile, from cluster-vars without
    the keys in drop."""
    docs = flux_render("flux/launchpad.yaml", "launchpad", drop=drop, **site)
    release = next(d for d in docs if d["kind"] == "HelmRelease")
    (source,) = release["spec"]["valuesFrom"]
    edge = next(
        yaml.safe_load(d["data"]["values.yaml"])
        for d in docs
        if d["kind"] == "ConfigMap" and d["metadata"]["name"] == source["name"]
    )
    for key, value in edge.items():
        own = release["spec"]["values"].get(key, {})
        release["spec"]["values"][key] = {**value, **own}
    objects = helm_render("launchpad", docs)
    pod = next(d for d in objects if d["kind"] == "Deployment")
    env = pod["spec"]["template"]["spec"]["containers"][0]["env"]
    routes = [d for d in objects if d["kind"] == "IngressRoute"]
    catalog = next(d for d in objects if d["metadata"]["name"].endswith("-catalog"))
    chips = yaml.safe_load(catalog["data"]["core.yaml"])["chips"]
    (tile,) = (c.get("enabled", True) for c in chips if c["id"] == "notebooks")
    settings = {e["name"]: e.get("value") for e in env if e["name"] in SETTINGS}
    return settings, routes, tile


@needs_flux_and_helm
@pytest.mark.parametrize(
    "mode,site,clears",
    [
        pytest.param("on-prem", "true", True, id="on-prem on"),
        pytest.param("on-prem", "false", False, id="on-prem off keeps the route"),
        pytest.param("on-prem", None, True, id="on-prem cluster-vars without the key"),
        pytest.param("aws", "false", False, id="aws off"),
        pytest.param("aws", "true", True, id="aws on"),
        pytest.param("aws", None, False, id="aws cluster-vars without the key"),
    ],
)
def test_the_launchpad_clears_as_cluster_vars_say(values, mode, site, clears):
    named = {"drop": (KEY,)} if site is None else {KEY: site}
    env, routes, notebooks_tile = launchpad(service_mode=mode, **named)
    switch = {"LAUNCHPAD_CLEAR_APP_LOGINS": "true"} if clears else {}
    site_host = values["server_hostname"]
    lists = {key: json.loads(env.pop(key)) for key in SETTINGS[2:] if key in env}
    assert env == {**switch, "LAUNCHPAD_EDGE_USER_HEADER": EDGE_USER[mode]}
    on_prem = mode == "on-prem"
    chat = {"name": "refresh_token", "path": "/api/v1/auths"}
    assert lists == {
        "LAUNCHPAD_JUPYTER_HUBS": [
            {"host": f"jupyter.{site_host}", "userHosts": on_prem}
        ],
        "LAUNCHPAD_APP_COOKIES": [{"host": f"chat.{site_host}", **chat}],
        **(
            {} if on_prem else {"LAUNCHPAD_CLEAR_HOSTS": [f"report-viewer.{site_host}"]}
        ),
    }
    assert notebooks_tile is True

    assert len(routes) == on_prem
    for route in routes:
        (rule,) = route["spec"]["routes"]
        hosts = re.search(r"HostRegexp\(`(.+?)`\)", rule["match"])[1]
        for app in ["grafana.", "alice.jupyter.", "viewer.apps."]:
            assert re.search(hosts, app + site_host), app
        for other in [site_host, f"grafana.{site_host}.example.org"]:
            assert not re.search(hosts, other), other


@needs_flux_and_helm
@pytest.mark.parametrize(
    "mode,site,clearable",
    [
        pytest.param("on-prem", "true", True, id="on-prem on"),
        pytest.param("on-prem", "false", True, id="on-prem off"),
        pytest.param("aws", "true", True, id="aws on"),
        pytest.param("aws", "false", False, id="aws off"),
        pytest.param("aws", None, False, id="aws cluster-vars without the key"),
    ],
)
def test_jupyterhub_shares_its_cookies_on_aws_only_to_clear_them(mode, site, clearable):
    named = {"drop": (KEY,)} if site is None else {KEY: site}
    docs = flux_render("flux/jupyter.yaml", "jupyter", service_mode=mode, **named)
    release = next(d for d in docs if d["kind"] == "HelmRelease")
    edge = next(d for d in docs if d["metadata"]["name"] == f"jupyter-edge-{mode}")
    values = yaml.safe_load(edge["data"]["values.yaml"])
    assert {"kind": "ConfigMap", "name": f"jupyter-edge-{mode}"} in release["spec"][
        "valuesFrom"
    ]
    own = release["spec"]["values"]["hub"]["config"]["JupyterHub"]
    assert "cookie_host_prefix_enabled" not in own
    hub = values["hub"]["config"]["JupyterHub"]
    assert hub["cookie_host_prefix_enabled"] is clearable


@pytest.mark.parametrize(
    "switch,passed", [(True, "true"), (False, "false"), ("ture", "ture")]
)
def test_the_role_leaves_a_mistyped_switch_for_the_chart_to_refuse(switch, passed):
    tasks = (ar.ROLES / "launchpad/tasks/deploy.yaml").read_text()
    (expression,) = re.findall(r"clearAppLogins: '(.*)'", tasks)
    assert ar.environment().from_string(expression).render({KEY: switch}) == passed
