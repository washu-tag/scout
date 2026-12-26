"""The aws edge for clearing app logins (ADR 0051): each app host has a load balancer of its
own, where an Ingress without a sign-in sends /.scout/clear-login to the launchpad."""

import json
import shutil

import pytest
import yaml

from gen_cluster_vars import build, check, load_required, main
from test_site_name_renders import DEPLOY, HERE, flux_render

needs_flux = pytest.mark.skipif(
    shutil.which("flux") is None, reason="flux required; validate-deploy installs it"
)
ALB = "alb.ingress.kubernetes.io/"
CLASSES = {"superset_alb_class": "superset-lb", "temporal_alb_class": "temporal-lb"}
SITE = {
    "service_mode": "aws",
    "alb_group_name": "site",
    "acm_cert_arn": "arn:aws:acm:us-east-1:000000000000:certificate/example",
    **CLASSES,
}
APPS = {"superset": ("superset", 8088), "temporal": ("temporal-web", 8080)}


@pytest.fixture
def values():
    return json.loads((HERE / "fixtures" / "cluster-vars.values.json").read_text())


@pytest.fixture
def required():
    return load_required(DEPLOY / "required-vars.txt")


def ingresses(mode_file, name, **site):
    docs = flux_render(f"modes/aws/{mode_file}", name, **{**SITE, **site})
    return {d["metadata"]["name"]: d for d in docs if d["kind"] == "Ingress"}


def annotation(ingress, key):
    return ingress["metadata"]["annotations"].get(ALB + key)


def paths(rule):
    return [
        (p["path"], p["pathType"], p["backend"]["service"])
        for p in rule["http"]["paths"]
    ]


@needs_flux
@pytest.mark.parametrize("app", APPS)
def test_the_clear_route_shares_the_load_balancer_of_the_app(app, values):
    host = f"{app}.{values['server_hostname']}"
    page = ingresses("edge.yaml", "edge-aws")[f"{app}-alb"]
    clear = ingresses("clear-login.yaml", "clear-login-aws")[f"clear-login-{app}"]

    assert clear["spec"]["ingressClassName"] == CLASSES[f"{app}_alb_class"]
    assert page["spec"]["ingressClassName"] == CLASSES[f"{app}_alb_class"]
    for key in ("group.name", "listen-ports", "ssl-redirect", "certificate-arn"):
        assert annotation(clear, key) == annotation(page, key) is not None
    assert annotation(clear, "group.name") == f"site-{app}"
    assert annotation(clear, "listen-ports") == '[{"HTTPS":443}]'
    assert int(annotation(clear, "group.order")) < int(
        annotation(page, "group.order") or 0
    )

    assert clear["metadata"]["namespace"] == values["scout_core_namespace"]
    (rule,) = clear["spec"]["rules"]
    assert rule["host"] == host
    launchpad = {"name": "launchpad", "port": {"number": 3000}}
    assert paths(rule) == [("/.scout/clear-login", "Exact", launchpad)]


@needs_flux
@pytest.mark.parametrize("app", APPS)
def test_the_clear_route_asks_for_no_sign_in_and_owns_no_dns_record(app):
    clear = ingresses("clear-login.yaml", "clear-login-aws")[f"clear-login-{app}"]
    keys = clear["metadata"]["annotations"]
    assert not [key for key in keys if key.startswith(ALB + "auth-")]
    assert not [key for key in keys if "attributes" in key]
    # external-dns reads the first prefix from v0.22.0 on, the second before.
    for prefix in ("external-dns.kubernetes.io", "external-dns.alpha.kubernetes.io"):
        assert keys[f"{prefix}/controller"] == "none"


@needs_flux
def test_keycloak_and_the_launchpad_get_no_clear_route():
    clear = ingresses("clear-login.yaml", "clear-login-aws")
    assert set(clear) == {f"clear-login-{app}" for app in APPS}
    others = ingresses("edge.yaml", "edge-aws")
    for name in ("keycloak-alb", "launchpad-alb"):
        assert others[name]["spec"]["ingressClassName"] == "alb"
        assert annotation(others[name], "group.name") == "site"


@needs_flux
@pytest.mark.parametrize("app", APPS)
def test_a_deep_link_opens_in_the_launchpad(app, values):
    host = f"{app}.{values['server_hostname']}"
    page = ingresses("edge.yaml", "edge-aws")[f"{app}-alb"]
    name, port = APPS[app]
    service = {"name": name, "port": {"number": port}}
    callback, redirect, pages = page["spec"]["rules"]
    # The load balancer's own sign-in callback is a page load from Keycloak too.
    assert callback["host"] == host
    assert paths(callback) == [("/oauth2/idpresponse", "Exact", service)]

    assert "host" not in redirect
    names = ["open-in-launchpad", "open-in-launchpad-from-app"]
    use = [{"name": n, "port": {"name": "use-annotation"}} for n in names]
    assert paths(redirect) == [("/", "Prefix", u) for u in use]
    sites = []
    for action in names:
        config = json.loads(annotation(page, f"actions.{action}"))
        assert config["redirectConfig"]["host"] == values["server_hostname"]
        assert config["redirectConfig"]["path"] == "/open/#{host}/#{path}"
        assert config["redirectConfig"]["query"] == "#{query}"
        method, dest, site = json.loads(annotation(page, f"conditions.{action}"))
        assert method["httpRequestMethodConfig"]["values"] == ["GET"]
        assert dest["httpHeaderConfig"] == {
            "httpHeaderName": "Sec-Fetch-Dest",
            "values": ["document"],
        }
        assert site["httpHeaderConfig"]["httpHeaderName"] == "Sec-Fetch-Site"
        sites += site["httpHeaderConfig"]["values"]
        # A load balancer rule takes five values: here the path, the method, the
        # destination and at most two sites.
        assert len(site["httpHeaderConfig"]["values"]) <= 2
    assert sorted(sites) == ["cross-site", "none", "same-site"]

    assert pages["host"] == host
    assert paths(pages)[-1] == ("/", "Prefix", service)


@needs_flux
def test_a_site_without_a_group_name_gets_a_valid_one():
    page = ingresses("edge.yaml", "edge-aws", alb_group_name="")["superset-alb"]
    assert annotation(page, "group.name") == "scout-superset"


def test_the_clear_routes_wait_for_the_launchpad():
    ks = yaml.safe_load((DEPLOY / "modes/aws/clear-login.yaml").read_text())
    assert {d["name"] for d in ks["spec"]["dependsOn"]} == {"launchpad", "edge-aws"}


@needs_flux
def test_the_launchpad_reads_the_user_of_the_load_balancer():
    site = {**SITE, "launchpad_clear_app_logins": "true"}
    docs = flux_render("flux/launchpad.yaml", "launchpad", **site)
    edge = next(d for d in docs if d["metadata"]["name"] == "launchpad-edge-aws")
    auth = yaml.safe_load(edge["data"]["values.yaml"])["auth"]
    assert auth["clearAppLogins"] == "true"
    assert auth["edgeUserHeader"] == "x-amzn-oidc-identity"
    assert "jupyterHubs" not in auth


@pytest.mark.parametrize("key", CLASSES)
def test_an_aws_site_must_name_the_class_of_each_load_balancer(
    values, required, tmp_path, capsys, key
):
    values.update(SITE)
    del values[key]
    source, out = tmp_path / "values.json", tmp_path / "out.yaml"
    source.write_text(json.dumps(values))
    with pytest.raises(SystemExit) as stop:
        main(["--values", str(source), "-o", str(out)])
    assert key in f"{stop.value} {capsys.readouterr().err}"
    assert not out.exists()


def test_an_on_prem_site_needs_no_class(values, required):
    for key in CLASSES:
        values.pop(key, None)
    data = build(dict(values, service_mode="on-prem"), required)
    assert {data[key] for key in CLASSES} == {"alb"}
    assert check(data, required) == ([], [])
