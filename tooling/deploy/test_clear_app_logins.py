"""Clearing of app logins (ADR 0051) as a GitOps site gets it: gen_cluster_vars, the Flux
render of the launchpad with its per-mode edge values, then the launchpad chart."""

import json
import shutil

import pytest
import yaml

from gen_cluster_vars import build, check, load_required
from test_site_name_renders import DEPLOY, HERE, flux_render, helm_render

needs_flux_and_helm = pytest.mark.skipif(
    shutil.which("flux") is None or shutil.which("helm") is None,
    reason="flux and helm required; validate-deploy installs them",
)
KEY = "launchpad_clear_app_logins"
MODES = [("on-prem", "true"), ("aws", "false")]


@pytest.fixture
def values():
    return json.loads((HERE / "fixtures" / "cluster-vars.values.json").read_text())


@pytest.fixture
def required():
    return load_required(DEPLOY / "required-vars.txt")


@pytest.mark.parametrize("mode,default", MODES)
def test_the_default_follows_the_mode(values, required, mode, default):
    values.pop(KEY, None)
    data = build(dict(values, service_mode=mode), required)
    assert data[KEY] == default
    assert check(data, required) == ([], [])


@pytest.mark.parametrize("mode,site", [("on-prem", "false"), ("aws", "true")])
def test_the_site_can_choose(values, required, mode, site):
    assert build({**values, "service_mode": mode, KEY: site}, required)[KEY] == site


def launchpad(monkeypatch, tmp_path, values, **site):
    """The launchpad's objects, from site values that do not name the switch unless site does."""
    values.pop(KEY, None)
    fixtures = tmp_path / "fixtures"
    fixtures.mkdir()
    (fixtures / "cluster-vars.values.json").write_text(json.dumps(values))
    monkeypatch.setattr("test_site_name_renders.HERE", tmp_path)
    docs = flux_render("flux/launchpad.yaml", "launchpad", **site)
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
    return {e["name"]: e.get("value") for e in env}, routes


@needs_flux_and_helm
def test_on_prem_clears_app_logins(monkeypatch, tmp_path, values):
    env, (route,) = launchpad(monkeypatch, tmp_path, values, service_mode="on-prem")
    assert env["LAUNCHPAD_CLEAR_APP_LOGINS"] == "true"
    assert env["LAUNCHPAD_EDGE_USER_HEADER"] == "X-Auth-Request-Preferred-Username"
    assert "LAUNCHPAD_JUPYTER_HUBS" not in env
    (rule,) = route["spec"]["routes"]
    host, sso = values["server_hostname"], values["oauth2_proxy_subdomain"]
    assert host.replace(".", "\\.") + "$" in rule["match"]
    assert f"!Host(`keycloak.{host}`) && !Host(`{sso}.{host}`)" in rule["match"]


@needs_flux_and_helm
def test_a_site_turns_clearing_off_and_keeps_the_route(monkeypatch, tmp_path, values):
    site = {"service_mode": "on-prem", KEY: "false"}
    env, routes = launchpad(monkeypatch, tmp_path, values, **site)
    assert "LAUNCHPAD_CLEAR_APP_LOGINS" not in env
    assert len(routes) == 1


@needs_flux_and_helm
def test_aws_gets_no_traefik_route(monkeypatch, tmp_path, values):
    env, routes = launchpad(monkeypatch, tmp_path, values, service_mode="aws")
    assert "LAUNCHPAD_CLEAR_APP_LOGINS" not in env
    assert routes == []


@needs_flux_and_helm
@pytest.mark.parametrize("mode,default", MODES)
def test_cluster_vars_without_the_key_take_the_mode_default(
    monkeypatch, tmp_path, values, mode, default
):
    def older(site, required):
        data = build(site, required)
        del data[KEY]
        return data

    monkeypatch.setattr("test_site_name_renders.build", older)
    env, _ = launchpad(monkeypatch, tmp_path, values, service_mode=mode)
    assert env.get("LAUNCHPAD_CLEAR_APP_LOGINS", "false") == default
