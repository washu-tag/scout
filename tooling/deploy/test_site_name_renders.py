"""product_name and scout_env through the GitOps lane as a site's cluster gets them:
gen_cluster_vars, flux build's Kustomize render and substitution, then Helm for Scout's
own charts."""

import json
import os
import shutil
import subprocess
import tempfile
from pathlib import Path

import pytest
import yaml

from gen_cluster_vars import build, load_required

HERE = Path(__file__).resolve().parent
REPO = HERE.parents[1]
DEPLOY = REPO / "deploy"

needs_flux_and_helm = pytest.mark.skipif(
    shutil.which("flux") is None or shutil.which("helm") is None,
    reason="flux and helm required; validate-deploy installs them",
)

# Names within the rule that YAML reads as something other than the same string.
YAML_TYPED = ["false", "0", "null", "0123", "1.0", "0e2"]


def flux_render(flux_file, name, **site):
    values = json.loads((HERE / "fixtures" / "cluster-vars.values.json").read_text())
    env = build(dict(values, **site), load_required(DEPLOY / "required-vars.txt"))
    ks = next(
        d
        for d in yaml.safe_load_all((DEPLOY / flux_file).read_text())
        if d and d["metadata"]["name"] == name
    )
    env.update(ks["spec"].get("postBuild", {}).get("substitute", {}))
    ks["spec"]["postBuild"] = {"substitute": env}
    with tempfile.TemporaryDirectory() as tmp:
        Path(tmp, "ks.json").write_text(json.dumps(ks))
        out = subprocess.run(
            [
                "flux",
                "build",
                "kustomization",
                name,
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


def helm_render(chart, docs):
    values = next(d for d in docs if d["kind"] == "HelmRelease")["spec"]["values"]
    # JSON, so a name such as 0e2 stays a string where YAML would read a number.
    with tempfile.NamedTemporaryFile("w", suffix=".json") as f:
        json.dump(values, f)
        f.flush()
        out = subprocess.run(
            ["helm", "template", "t", str(REPO / "helm" / chart), "-f", f.name],
            capture_output=True,
            text=True,
            check=True,
        ).stdout
    return [d for d in yaml.safe_load_all(out) if d]


def launchpad_env(**site):
    docs = helm_render(
        "launchpad", flux_render("flux/launchpad.yaml", "launchpad", **site)
    )
    deployment = next(d for d in docs if d["kind"] == "Deployment")
    container = deployment["spec"]["template"]["spec"]["containers"][0]
    return {e["name"]: e.get("value") for e in container["env"]}


def realm(**site):
    docs = helm_render(
        "keycloak-config-cli",
        flux_render("flux/keycloak.yaml", "keycloak-realm", **site),
    )
    for doc in docs:
        for key, text in (doc.get("data") or {}).items():
            if key.endswith(".json"):
                return json.loads(text)
    raise AssertionError("no realm in the render")


def assert_realm_names(rendered, name):
    assert rendered["displayName"] == name
    profile = rendered["userProfile"]
    assert (
        next(g for g in profile["groups"] if g["name"] == "scout")["displayHeader"]
        == name
    )
    username = next(a for a in profile["attributes"] if a["name"] == "username")
    reserved = username["validations"]["pattern"]["error-message"]
    assert reserved == f"This username is reserved for {name}'s services."


@needs_flux_and_helm
@pytest.mark.parametrize("name", YAML_TYPED)
def test_site_name_reaches_the_charts_as_written(name):
    assert launchpad_env(scout_env=name)["SCOUT_ENV"] == name
    rendered = realm(product_name="Example Imaging", scout_env=name)
    assert rendered["messageBundles"]["en"]["termsTitle"] == f"{name} Terms of Use"
    assert_realm_names(rendered, name)


@needs_flux_and_helm
@pytest.mark.parametrize("name", YAML_TYPED)
def test_product_name_reaches_the_charts_as_written(name):
    assert launchpad_env(product_name=name)["PRODUCT_NAME"] == name
    assert_realm_names(realm(product_name=name, scout_env=""), name)


def report_viewer_name(**site):
    docs = helm_render(
        "report-viewer", flux_render("flux/report-viewer.yaml", "report-viewer", **site)
    )
    deployment = next(d for d in docs if d["kind"] == "Deployment")
    container = deployment["spec"]["template"]["spec"]["containers"][0]
    env = {e["name"]: e.get("value") for e in container["env"]}
    return env["REPORT_VIEWER_PRODUCT_NAME"]


@needs_flux_and_helm
@pytest.mark.parametrize("name", YAML_TYPED)
def test_report_viewer_shows_the_site_name_as_written(name):
    assert report_viewer_name(product_name="Example Imaging", scout_env=name) == name
    assert report_viewer_name(product_name=name, scout_env="") == name


def oauth2_proxy(**site):
    return flux_render("modes/on-prem/oauth2-proxy.yaml", "oauth2-proxy", **site)


def pages(docs):
    return next(
        d
        for d in docs
        if d["kind"] == "ConfigMap"
        and d["metadata"]["name"] == "oauth2-proxy-templates"
    )["data"]


@needs_flux_and_helm
@pytest.mark.parametrize("name", YAML_TYPED)
def test_site_name_reaches_the_error_page_as_written(name):
    page = pages(oauth2_proxy(scout_env=name))["error.html"]
    assert f"accepted the {name} Terms of Use" in page


def rollout_annotations(**site):
    release = next(d for d in oauth2_proxy(**site) if d["kind"] == "HelmRelease")
    return release["spec"]["values"]["podAnnotations"]


@needs_flux_and_helm
def test_moving_a_word_between_the_names_rolls_oauth2_proxy():
    before = rollout_annotations(product_name="A B", scout_env="C")
    after = rollout_annotations(product_name="A", scout_env="B C")
    assert before != after


@needs_flux_and_helm
@pytest.mark.parametrize("name", YAML_TYPED)
def test_rollout_annotations_stay_strings(name):
    annotations = rollout_annotations(product_name=name, scout_env=name)
    assert all(isinstance(value, str) for value in annotations.values())


@needs_flux_and_helm
@pytest.mark.parametrize(
    "site, shown", [("Example Site", "Example Site"), ("", "Example Imaging")]
)
def test_sign_in_page_names_the_site_else_the_platform(site, shown):
    page = pages(oauth2_proxy(product_name="Example Imaging", scout_env=site))
    assert f"<title>Sign In | {shown}</title>" in page["sign_in.html"]
    assert f"<h2>Welcome to {shown}</h2>" in page["sign_in.html"]
    assert f"Your {shown} account isn&rsquo;t active yet" in page["error.html"]


@pytest.mark.parametrize("page", ["error.html", "sign_in.html"])
def test_oauth2_proxy_pages_match_the_ansible_role(page):
    """The GitOps copy is the role's file with Flux placeholders where the role's deploy
    task fills in the docs URL and the site's name."""
    role = (REPO / "ansible" / "roles" / "oauth2-proxy" / "files" / page).read_text()
    expected = role.replace(
        "https://washu-scout.readthedocs.io/en/latest", "${scout_docs_url}"
    ).replace("XNAT", "${scout_env:=${product_name:=XNAT}}")
    assert (DEPLOY / "base" / "oauth2-proxy" / page).read_text() == expected
