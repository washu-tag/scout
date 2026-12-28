"""Clearing of app logins (ADR 0051) as a GitOps site gets it: gen_cluster_vars, the Flux
render of the launchpad with its per-mode edge values, then the launchpad chart."""

import pytest
import yaml

from gen_cluster_vars import build, check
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
    assert env == {**switch, "LAUNCHPAD_EDGE_USER_HEADER": EDGE_USER[mode]}
    # The bases list no JupyterHub, so the host of its tile could not be cleared.
    assert notebooks_tile is not clears

    assert len(routes) == (mode == "on-prem")
    for route in routes:
        (rule,) = route["spec"]["routes"]
        assert values["server_hostname"].replace(".", "\\.") + "$" in rule["match"]
