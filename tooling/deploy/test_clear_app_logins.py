"""Clearing of app logins (ADR 0051) as a GitOps site gets it: gen_cluster_vars, the Flux
render of the launchpad with its per-mode edge values, then the launchpad chart."""

import json

import pytest
import yaml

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
    "LAUNCHPAD_JUPYTER_HUBS",
)


@pytest.mark.parametrize("mode,default", MODES)
def test_the_default_follows_the_mode(values, required, mode, default):
    values.pop(KEY, None)
    data = build(dict(values, service_mode=mode), required)
    assert data[KEY] == default
    assert check(data, required) == ([], [])


@pytest.mark.parametrize(
    "mode,site,written",
    [
        pytest.param("on-prem", "false", "false", id="on-prem off"),
        pytest.param("aws", "true", "true", id="aws on"),
        pytest.param("on-prem", False, "false", id="on-prem off as a boolean"),
        pytest.param("aws", True, "true", id="aws on as a boolean"),
    ],
)
def test_the_site_can_choose(values, required, mode, site, written):
    assert build({**values, "service_mode": mode, KEY: site}, required)[KEY] == written


@pytest.mark.parametrize("mode", ["onprem", None], ids=["unknown", "missing"])
def test_a_mode_that_is_not_one_of_the_two_fails_and_writes_nothing(
    values, tmp_path, capsys, mode
):
    values.pop(KEY)
    values.pop("service_mode")
    source, out = tmp_path / "values.json", tmp_path / "out.yaml"
    source.write_text(
        json.dumps(values if mode is None else dict(values, service_mode=mode))
    )
    with pytest.raises(SystemExit) as stop:
        main(["--values", str(source), "-o", str(out)])
    assert repr(mode) in f"{stop.value} {capsys.readouterr().err}"
    assert not out.exists()


def launchpad(drop=(), **site):
    """The launchpad's settings and clear routes, from cluster-vars without the keys in drop."""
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
    return {e["name"]: e.get("value") for e in env if e["name"] in SETTINGS}, routes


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
    env, routes = launchpad(service_mode=mode, **named)
    switch = {"LAUNCHPAD_CLEAR_APP_LOGINS": "true"} if clears else {}
    assert env == {**switch, "LAUNCHPAD_EDGE_USER_HEADER": EDGE_USER[mode]}

    assert len(routes) == (mode == "on-prem")
    host, sso = values["server_hostname"], values["oauth2_proxy_subdomain"]
    for route in routes:
        (rule,) = route["spec"]["routes"]
        assert host.replace(".", "\\.") + "$" in rule["match"]
        assert f"!Host(`keycloak.{host}`) && !Host(`{sso}.{host}`)" in rule["match"]
