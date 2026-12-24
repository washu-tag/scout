"""The chart's render-time mapping check agrees with config.py on every shared case."""

import json
import os
import shutil
import subprocess
from pathlib import Path

import pytest
import yaml

from scout_xnat_role_reconciler.config import parse_mappings
from scout_xnat_role_reconciler.settings import ENV_PREFIX

CHART = Path(__file__).parents[2] / "helm" / "xnat-role-reconciler"
CASES = json.loads((Path(__file__).parent / "data" / "mapping-cases.json").read_text())

if shutil.which("helm") is None:
    if os.environ.get("CI"):
        pytest.fail("helm is not installed; CI must run the chart tests", pytrace=False)
    pytest.skip("helm not installed", allow_module_level=True)


def render(*args: str) -> subprocess.CompletedProcess:
    return subprocess.run(
        ["helm", "template", "t", str(CHART), *args],
        capture_output=True,
        text=True,
        check=False,
    )


def deployment_env(manifests: str) -> dict[str, str]:
    for doc in yaml.safe_load_all(manifests):
        if doc and doc["kind"] == "Deployment":
            container = doc["spec"]["template"]["spec"]["containers"][0]
            return {e["name"]: e["value"] for e in container["env"]}
    raise AssertionError("no Deployment rendered")


ACCOUNT_SYNC_ENV = (f"{ENV_PREFIX}ACCOUNT_SYNC", f"{ENV_PREFIX}ACCOUNT_SYNC_DRY_RUN")


def without_account_sync_values(manifests: str) -> list[dict]:
    docs = [doc for doc in yaml.safe_load_all(manifests) if doc]
    for doc in docs:
        if doc["kind"] == "Deployment":
            for entry in doc["spec"]["template"]["spec"]["containers"][0]["env"]:
                if entry["name"] in ACCOUNT_SYNC_ENV:
                    entry["value"] = None
    return docs


@pytest.mark.parametrize("case", CASES, ids=[c["id"] for c in CASES])
def test_mapping_cases(case):
    """The list is the pod's env, so a changed list restarts the pod."""
    result = render("--set-json", f"mappings={json.dumps(case['mappings'])}")
    if not case["valid"]:
        assert result.returncode != 0
        assert case.get("chart_problem", case["problem"]) in result.stderr
        return
    assert result.returncode == 0, result.stderr
    rendered = deployment_env(result.stdout)[f"{ENV_PREFIX}MAPPINGS"]
    assert parse_mappings(rendered) == parse_mappings(json.dumps(case["mappings"]))


@pytest.mark.parametrize("value", ['"false"', "1", "null"])
def test_dry_run_must_be_boolean(value):
    result = render("--set-json", f"dryRun={value}")
    assert result.returncode != 0
    assert "dryRun must be true or false" in result.stderr


@pytest.mark.parametrize("key", ["dry_run", "account_sync"])
def test_unknown_top_level_value_fails(key):
    """A misspelled switch must not leave the reconciler live."""
    result = render("--set-json", f"{key}=true")
    assert result.returncode != 0
    assert f"unknown value {key}" in result.stderr


def test_defaults_render_the_hardened_pod():
    """One replica, replaced with Recreate."""
    result = render()
    assert result.returncode == 0, result.stderr
    docs = {d["kind"]: d for d in yaml.safe_load_all(result.stdout) if d}
    pod = docs["Deployment"]["spec"]["template"]["spec"]
    assert pod["automountServiceAccountToken"] is False
    assert pod["enableServiceLinks"] is False
    assert docs["ServiceAccount"]["automountServiceAccountToken"] is False
    assert pod["securityContext"] == {
        "runAsNonRoot": True,
        "runAsUser": 65532,
        "fsGroup": 65532,
        "seccompProfile": {"type": "RuntimeDefault"},
    }
    assert pod["containers"][0]["securityContext"] == {
        "allowPrivilegeEscalation": False,
        "readOnlyRootFilesystem": True,
        "capabilities": {"drop": ["ALL"]},
    }
    assert docs["Deployment"]["spec"]["replicas"] == 1
    assert docs["Deployment"]["spec"]["strategy"]["type"] == "Recreate"
    assert set(docs["NetworkPolicy"]["spec"]["policyTypes"]) == {"Ingress", "Egress"}
    assert docs["ConfigMap"]["metadata"]["labels"]["grafana_dashboard"] == "1"
    json.loads(docs["ConfigMap"]["data"]["xnat-role-reconciler.json"])
    env = deployment_env(result.stdout)
    assert env[f"{ENV_PREFIX}DRY_RUN"] == "false"
    assert json.loads(env[f"{ENV_PREFIX}MAPPINGS"]) == [
        {"keycloak_group": "/scout-admin", "xnat_role": "Administrator"}
    ]


def test_defaults_render_account_sync_false():
    result = render()
    assert result.returncode == 0, result.stderr
    env = deployment_env(result.stdout)
    assert [env[name] for name in ACCOUNT_SYNC_ENV] == ["false", "false"]


@pytest.mark.parametrize(
    "values, expected",
    [
        pytest.param('{"enabled": true}', ["true", "false"], id="switch-on"),
        pytest.param(
            '{"enabled": true, "dryRun": true}', ["true", "true"], id="own-dry-run"
        ),
        pytest.param('{"dryRun": true}', ["false", "true"], id="dry-run-alone"),
        pytest.param('{"enabled": "true"}', "accountSync.enabled", id="enabled-string"),
        pytest.param('{"enabled": null}', "accountSync.enabled", id="enabled-null"),
        pytest.param('{"dryRun": 1}', "accountSync.dryRun", id="dry-run-number"),
    ],
)
def test_account_sync_values(values, expected):
    """A setting changes only its variable, so the pod restarts with it."""
    result = render("--set-json", f"accountSync={values}")
    if isinstance(expected, str):
        assert result.returncode != 0
        assert f"{expected} must be true or false" in result.stderr
        return
    assert result.returncode == 0, result.stderr
    env = deployment_env(result.stdout)
    assert [env[name] for name in ACCOUNT_SYNC_ENV] == expected
    assert without_account_sync_values(result.stdout) == without_account_sync_values(
        render().stdout
    )


def test_optional_objects_can_be_turned_off():
    result = render(
        "--set", "networkPolicy.enabled=false", "--set", "dashboard.enabled=false"
    )
    assert result.returncode == 0, result.stderr
    kinds = {d["kind"] for d in yaml.safe_load_all(result.stdout) if d}
    assert kinds == {"Deployment", "ServiceAccount"}
