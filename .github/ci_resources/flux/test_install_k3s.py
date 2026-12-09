"""A k3s restart while k3s installs Traefik leaves the Traefik CRDs unserved for 5 minutes."""

from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[3]
WORKFLOW = yaml.safe_load((ROOT / ".github/workflows/ci.yaml").read_text())


def test_flux_install_k3s_step_never_restarts_k3s():
    steps = WORKFLOW["jobs"]["deploy-and-test-flux"]["steps"]
    script = next(step["run"] for step in steps if step.get("name") == "Install k3s")
    assert "systemctl" not in script
