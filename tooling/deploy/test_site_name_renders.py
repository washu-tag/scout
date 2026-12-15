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

pytestmark = pytest.mark.skipif(
    shutil.which("flux") is None or shutil.which("helm") is None,
    reason="flux and helm required; validate-deploy installs them",
)

# Names within the rule that YAML reads as something other than the same string.
YAML_TYPED = ["false", "0", "null", "0123", "1.0"]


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
    with tempfile.NamedTemporaryFile("w", suffix=".yaml") as f:
        yaml.safe_dump(values, f)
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


@pytest.mark.parametrize("name", YAML_TYPED)
def test_site_name_reaches_the_charts_as_written(name):
    assert launchpad_env(scout_env=name)["SCOUT_ENV"] == name
    terms = realm(scout_env=name)["messageBundles"]["en"]["termsTitle"]
    assert terms == f"{name} Terms of Use"


@pytest.mark.parametrize("name", YAML_TYPED)
def test_product_name_reaches_the_charts_as_written(name):
    assert launchpad_env(product_name=name)["PRODUCT_NAME"] == name
    assert realm(product_name=name)["displayName"] == name


def oauth2_proxy(**site):
    return flux_render("modes/on-prem/oauth2-proxy.yaml", "oauth2-proxy", **site)


def pages(docs):
    return next(
        d
        for d in docs
        if d["kind"] == "ConfigMap"
        and d["metadata"]["name"] == "oauth2-proxy-templates"
    )["data"]


@pytest.mark.parametrize("name", YAML_TYPED)
def test_site_name_reaches_the_error_page_as_written(name):
    page = pages(oauth2_proxy(scout_env=name))["error.html"]
    assert f"accepted the {name} Terms of Use" in page


def rollout_annotations(**site):
    release = next(d for d in oauth2_proxy(**site) if d["kind"] == "HelmRelease")
    return release["spec"]["values"]["podAnnotations"]


def test_moving_a_word_between_the_names_rolls_oauth2_proxy():
    before = rollout_annotations(product_name="A B", scout_env="C")
    after = rollout_annotations(product_name="A", scout_env="B C")
    assert before != after


@pytest.mark.parametrize("name", YAML_TYPED)
def test_rollout_annotations_stay_strings(name):
    annotations = rollout_annotations(product_name=name, scout_env=name)
    assert all(isinstance(value, str) for value in annotations.values())
