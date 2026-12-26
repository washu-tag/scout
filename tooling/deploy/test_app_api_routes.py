"""The on-prem Ingresses for the background requests of Superset and Temporal (ADR 0051):
an app's own 401 on these paths must not reach the oauth2-proxy-error middleware, which
would end the user's Scout sign-in."""

import shutil

import pytest
import yaml

from test_valkey_endpoints import DEPLOY, flux_render

pytestmark = pytest.mark.skipif(
    shutil.which("flux") is None, reason="flux required; validate-deploy installs it"
)

MIDDLEWARES = "traefik.ingress.kubernetes.io/router.middlewares"
APPS = {
    "superset": {
        "name": "superset-api",
        "foundation": "scout-analytics-foundation",
        "paths": ["/api/", "/superset/explore_json/"],
        "service": {"name": "superset", "port": {"number": 8088}},
    },
    "temporal": {
        "name": "temporal-web-api",
        "foundation": "scout-extractor-foundation",
        "paths": ["/api/", "/auth/refresh"],
        "service": {"name": "temporal-web", "port": {"number": 8080}},
    },
}


def chain(annotations):
    return [m.strip() for m in annotations[MIDDLEWARES].split(",")]


def page_ingress(app):
    """The app's own Ingress values, which serve its pages."""
    docs = flux_render(f"flux/{app}.yaml", f"{app}-server")
    edge = next(d for d in docs if d["metadata"]["name"] == f"{app}-edge-on-prem")
    values = yaml.safe_load(edge["data"]["values.yaml"])
    return edge["metadata"]["namespace"], values.get("web", values)["ingress"]


@pytest.mark.parametrize("app", APPS)
def test_background_requests_skip_the_sign_in_page(app):
    want = APPS[app]
    docs = flux_render("modes/on-prem/edge.yaml", "edge-on-prem")
    ingress = next(
        d
        for d in docs
        if d["kind"] == "Ingress" and d["metadata"]["name"] == want["name"]
    )
    namespace, page = page_ingress(app)
    page_chain = chain(page["annotations"])
    assert "oauth2-proxy-error" in page_chain[0]
    assert chain(ingress["metadata"]["annotations"]) == page_chain[1:]

    assert ingress["metadata"]["namespace"] == namespace
    assert ingress["spec"]["ingressClassName"] == "traefik"
    (rule,) = ingress["spec"]["rules"]
    assert [rule["host"]] == page["hosts"]
    assert [
        (p["path"], p["pathType"], p["backend"]) for p in rule["http"]["paths"]
    ] == [(path, "Prefix", {"service": want["service"]}) for path in want["paths"]]


def test_the_edge_waits_for_the_namespaces_of_the_ingresses():
    ks = yaml.safe_load((DEPLOY / "modes/on-prem/edge.yaml").read_text())
    waits = {d["name"] for d in ks["spec"]["dependsOn"]}
    assert waits >= {app["foundation"] for app in APPS.values()}
