"""The aws edge of a site that clears app logins (ADR 0051), base/edge-aws-clear-app-logins,
which a site takes with a patch on the Flux Kustomization edge-aws. On each app host's load
balancer, an Ingress without a sign-in sends /.scout/clear-login to the launchpad, and a page
load of the host opens in the launchpad."""

import json
import os
import shutil
import subprocess
import tempfile
from pathlib import Path

import pytest
import yaml

from gen_cluster_vars import build, load_required
from test_valkey_endpoints import DEPLOY, HERE

needs_flux = pytest.mark.skipif(
    shutil.which("flux") is None, reason="flux required; validate-deploy installs it"
)
ALB = "alb.ingress.kubernetes.io/"
APPS = {
    "superset": ("superset", 8088),
    "temporal": ("temporal-web", 8080),
    "jupyter": ("proxy-public", 80),
    "report-viewer": ("report-viewer", 8000),
}


def class_key(app):
    return app.replace("-", "_") + "_alb_class"


CLASSES = {class_key(app): f"{app}-lb" for app in APPS}
SITE = {
    "service_mode": "aws",
    "alb_group_name": "site",
    "acm_cert_arn": "arn:aws:acm:us-east-1:000000000000:certificate/example",
    **CLASSES,
}
# The site root of the aws mode set with the patch of deploy/README.md, "App hosts on aws".
ROOT = {
    "apiVersion": "kustomize.toolkit.fluxcd.io/v1",
    "kind": "Kustomization",
    "metadata": {"name": "modes", "namespace": "flux-system"},
    "spec": {
        "path": "./modes/aws",
        "patches": [
            {
                "target": {"kind": "Kustomization", "name": "edge-aws"},
                "patch": "- op: replace\n  path: /spec/path\n"
                "  value: ./base/edge-aws-clear-app-logins\n",
            }
        ],
    },
}
# Superset stays in the group of the launchpad and Keycloak; the others have one of their own.
GROUPS = {app: "{}" if app == "superset" else "{}-" + app for app in APPS}
NO_NAME = {app: f"scout-{app}" for app in APPS}
SITES = ["none", "cross-site", "same-site"]


def flux_build(ks, env=None):
    if env is not None:
        ks = {**ks, "spec": {**ks["spec"], "postBuild": {"substitute": env}}}
    with tempfile.TemporaryDirectory() as tmp:
        Path(tmp, "ks.json").write_text(json.dumps(ks))
        out = subprocess.run(
            [
                "flux",
                "build",
                "kustomization",
                ks["metadata"]["name"],
                "--path",
                str(DEPLOY / ks["spec"]["path"]),
                "--kustomization-file",
                "./ks.json",
                "--dry-run",
                "--strict-substitute",
            ],
            cwd=tmp,
            capture_output=True,
            text=True,
            check=True,
            env=dict(os.environ, KUBECONFIG=os.devnull),
        ).stdout
    return [d for d in yaml.safe_load_all(out) if d]


def ingresses(drop=(), **site):
    """The Ingresses of edge-aws as the patched site root renders it, from cluster-vars
    without the keys in drop."""
    values = json.loads((HERE / "fixtures" / "cluster-vars.values.json").read_text())
    env = build(values, load_required(DEPLOY / "required-vars.txt"))
    env.update(SITE, **site)
    for key in drop:
        del env[key]
    ks = next(d for d in flux_build(ROOT) if d["metadata"]["name"] == "edge-aws")
    assert ks["spec"]["path"] == "./base/edge-aws-clear-app-logins"
    return {
        d["metadata"]["name"]: d for d in flux_build(ks, env) if d["kind"] == "Ingress"
    }


def annotation(ingress, key):
    return ingress["metadata"]["annotations"].get(ALB + key)


def paths(rule):
    return [
        (p["path"], p["pathType"], p["backend"]["service"])
        for p in rule["http"]["paths"]
    ]


@needs_flux
@pytest.mark.parametrize("app", APPS)
def test_the_clear_route_of_an_app_host(app, values):
    clear = ingresses()[f"clear-login-{app}"]
    assert clear["metadata"]["namespace"] == values["scout_core_namespace"]
    (rule,) = clear["spec"]["rules"]
    assert rule["host"] == f"{app}.{values['server_hostname']}"
    launchpad = {"name": "launchpad", "port": {"number": 3000}}
    assert paths(rule) == [("/.scout/clear-login", "Exact", launchpad)]

    keys = clear["metadata"]["annotations"]
    assert not [key for key in keys if key.startswith(ALB + "auth-")]
    assert not [key for key in keys if "attributes" in key]
    for prefix in ("external-dns.kubernetes.io", "external-dns.alpha.kubernetes.io"):
        assert keys[f"{prefix}/controller"] == "none"


@needs_flux
def test_keycloak_and_the_launchpad_get_no_clear_route():
    found = ingresses()
    clear = {name for name in found if name.startswith("clear-login-")}
    assert clear == {f"clear-login-{app}" for app in APPS}
    for name in ("keycloak-alb", "launchpad-alb"):
        assert found[name]["spec"]["ingressClassName"] == "alb"
        assert annotation(found[name], "group.name") == "site"


@needs_flux
@pytest.mark.parametrize("app", APPS)
@pytest.mark.parametrize(
    "site,group,classes",
    [
        pytest.param({}, "site", CLASSES, id="named group, own classes"),
        pytest.param({"alb_group_name": ""}, None, CLASSES, id="no group name"),
        pytest.param({"drop": tuple(CLASSES)}, "site", None, id="no class keys"),
        pytest.param(dict.fromkeys(CLASSES, ""), "site", None, id="empty class keys"),
    ],
)
def test_the_clear_route_shares_the_load_balancer_of_the_app(app, site, group, classes):
    found = ingresses(**site)
    page, clear = found[f"{app}-alb"], found[f"clear-login-{app}"]
    for key in ("group.name", "listen-ports", "ssl-redirect", "certificate-arn"):
        assert annotation(clear, key) == annotation(page, key) is not None
    want = GROUPS[app].format(group) if group else NO_NAME[app]
    assert annotation(clear, "group.name") == want
    want = classes[class_key(app)] if classes else "alb"
    assert page["spec"]["ingressClassName"] == clear["spec"]["ingressClassName"] == want
    # The clear route comes before the rules of the app's Ingress.
    assert int(annotation(clear, "group.order")) < int(
        annotation(page, "group.order") or 0
    )


@needs_flux
@pytest.mark.parametrize("app", APPS)
def test_a_page_load_of_an_app_host_opens_in_the_launchpad(app, values):
    host = f"{app}.{values['server_hostname']}"
    page = ingresses()[f"{app}-alb"]
    name, port = APPS[app]
    service = {"name": name, "port": {"number": port}}
    callback, redirect, pages = page["spec"]["rules"]
    # The load balancer's own sign-in callback is a page load from Keycloak too.
    assert paths(callback) == [("/oauth2/idpresponse", "Exact", service)]

    names = [f"open-in-launchpad-{site}" for site in SITES]
    use = [{"name": n, "port": {"name": "use-annotation"}} for n in names]
    assert paths(redirect) == [("/", "Prefix", u) for u in use]
    for action, site in zip(names, SITES):
        config = json.loads(annotation(page, f"actions.{action}"))
        assert config["type"] == "redirect"
        assert config["redirectConfig"]["host"] == values["server_hostname"]
        assert config["redirectConfig"]["path"] == "/open/#{host}/#{path}"
        assert config["redirectConfig"]["query"] == "#{query}"
        # With the host and the path, five values: all that a load balancer rule takes.
        method, dest, fetch_site = json.loads(annotation(page, f"conditions.{action}"))
        assert method["httpRequestMethodConfig"]["values"] == ["GET"]
        assert [c["httpHeaderConfig"] for c in (dest, fetch_site)] == [
            {"httpHeaderName": "Sec-Fetch-Dest", "values": ["document"]},
            {"httpHeaderName": "Sec-Fetch-Site", "values": [site]},
        ]

    assert paths(pages)[-1] == ("/", "Prefix", service)
    # A rule without a host would act on every host of a shared load balancer.
    assert [rule.get("host") for rule in page["spec"]["rules"]] == [host] * 3
