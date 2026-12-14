"""The realm import Job refuses an empty secret for the XNAT role reconciler's
Keycloak client when enableXnat is on: Keycloak 26 issues a token for
client_secret="" to a client whose stored secret is empty."""

import json
import os
import subprocess
from pathlib import Path

import pytest
import yaml

CHART = Path(__file__).resolve().parents[2] / "helm" / "keycloak-config-cli"
ENV_FROM = [{"secretRef": {"name": "keycloak-client-secrets"}}]


def job(case: str) -> dict:
    values = CHART / "ci" / f"xnat-{case}-values.yaml"
    out = subprocess.run(
        [
            "helm",
            "template",
            "t",
            str(CHART),
            "-f",
            str(values),
            "--set-json",
            f"envFrom={json.dumps(ENV_FROM)}",
            "--show-only",
            "templates/job.yaml",
        ],
        check=True,
        capture_output=True,
        text=True,
    ).stdout
    return yaml.safe_load(out)["spec"]["template"]["spec"]


@pytest.mark.parametrize("case", ["on-string", "on-bool"])
def test_on_checks_the_secret_with_the_import_image_and_its_secrets(case):
    spec = job(case)
    [check] = spec["initContainers"]
    [main] = spec["containers"]
    assert check["image"] == main["image"]
    assert check["envFrom"] == main["envFrom"] == ENV_FROM


@pytest.mark.parametrize("case", ["off-string", "off-bool"])
def test_off_adds_no_check(case):
    assert "initContainers" not in job(case)


@pytest.mark.parametrize(
    ("value", "code"),
    [(None, 1), ("", 1), (" \n\t", 1), ("s3cret", 0)],
    ids=["unset", "empty", "blank", "set"],
)
def test_check_command(value, code):
    command = job("on-bool")["initContainers"][0]["command"]
    env = {k: v for k, v in os.environ.items() if k != "xnat_role_reconciler_svc"}
    if value is not None:
        env["xnat_role_reconciler_svc"] = value
    result = subprocess.run(command, env=env, capture_output=True, text=True)
    assert result.returncode == code
    assert ("keycloak_xnat_role_reconciler_svc_client_secret" in result.stderr) == (
        code == 1
    )
