"""Each mode set and component folder lists every Flux file it holds: the CI checks read
the files by glob, but a site applies only what kustomization.yaml names."""

from pathlib import Path

import pytest
import yaml

DEPLOY = Path(__file__).resolve().parents[2] / "deploy"
SETS = sorted(DEPLOY.glob("modes/*/kustomization.yaml")) + sorted(
    DEPLOY.glob("components/*/*/kustomization.yaml")
)


def test_sets_found():
    assert {p.parent.parent.name for p in SETS} >= {"modes", "xnat", "chat"}


@pytest.mark.parametrize(
    "kustomization", SETS, ids=lambda p: str(p.parent.relative_to(DEPLOY))
)
def test_every_flux_file_is_a_resource(kustomization):
    listed = set(yaml.safe_load(kustomization.read_text()).get("resources") or [])
    files = {f.name for f in kustomization.parent.glob("*.yaml")} - {kustomization.name}
    assert files - listed == set(), "not in resources:"
    assert listed - files == set(), "listed but missing"
