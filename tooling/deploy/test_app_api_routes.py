"""The on-prem Ingresses for the background requests of Grafana, Superset and Temporal (ADR 0051):
an app's own 401 on these paths must not reach the oauth2-proxy-error middleware, which
would end the user's Scout sign-in."""

import pytest
import yaml

from test_clear_login_aws import needs_flux
from test_valkey_endpoints import DEPLOY, flux_render

ROLES = DEPLOY.parent / "ansible/roles"
MIDDLEWARES = "traefik.ingress.kubernetes.io/router.middlewares"
FOUNDATIONS = {
    "grafana": "monitoring-foundation",
    "superset": "scout-analytics-foundation",
    "temporal": "scout-extractor-foundation",
}


def chain(annotations):
    return [m.strip() for m in annotations[MIDDLEWARES].split(",")]


def routes(ingress):
    (rule,) = ingress["spec"]["rules"]
    return [(p["path"], p["pathType"], p["backend"]) for p in rule["http"]["paths"]]


def role_ingress(app):
    """The Ingress that the Ansible role of the app makes for the same requests."""
    (task,) = yaml.safe_load((ROLES / app / "tasks/api_ingress.yaml").read_text())
    return task["kubernetes.core.k8s"]["definition"]


def test_the_base_routes_the_paths_of_the_ansible_roles():
    roles = [role_ingress(p.parts[-3]) for p in ROLES.glob("*/tasks/api_ingress.yaml")]
    base = (DEPLOY / "base/edge-on-prem/app-api-routes.yaml").read_text()
    assert {d["metadata"]["name"]: routes(d) for d in yaml.safe_load_all(base)} == {
        role["metadata"]["name"]: routes(role) for role in roles
    }


def page_ingress(app):
    """The app's own Ingress values, which serve its pages."""
    if app == "grafana":
        docs = flux_render("modes/on-prem/monitoring.yaml", "grafana")
        release = next(d for d in docs if d["kind"] == "HelmRelease")
        return release["metadata"]["namespace"], release["spec"]["values"]["ingress"]
    docs = flux_render(f"flux/{app}.yaml", f"{app}-server")
    edge = next(d for d in docs if d["metadata"]["name"] == f"{app}-edge-on-prem")
    values = yaml.safe_load(edge["data"]["values.yaml"])
    return edge["metadata"]["namespace"], values.get("web", values)["ingress"]


@needs_flux
@pytest.mark.parametrize("app", FOUNDATIONS)
def test_background_requests_skip_the_sign_in_page(app):
    role = role_ingress(app)
    docs = flux_render("modes/on-prem/edge.yaml", "edge-on-prem")
    ingress = next(
        d
        for d in docs
        if d["kind"] == "Ingress" and d["metadata"]["name"] == role["metadata"]["name"]
    )
    namespace, page = page_ingress(app)
    page_chain = chain(page["annotations"])
    assert "oauth2-proxy-error" in page_chain[0]
    assert chain(ingress["metadata"]["annotations"]) == page_chain[1:]

    assert ingress["metadata"]["namespace"] == namespace
    assert ingress["spec"]["ingressClassName"] == "traefik"
    assert [rule["host"] for rule in ingress["spec"]["rules"]] == page["hosts"]
    assert routes(ingress) == routes(role)


def test_the_edge_waits_for_the_namespaces_of_the_ingresses():
    ks = yaml.safe_load((DEPLOY / "modes/on-prem/edge.yaml").read_text())
    waits = {d["name"] for d in ks["spec"]["dependsOn"]}
    assert waits >= set(FOUNDATIONS.values())
