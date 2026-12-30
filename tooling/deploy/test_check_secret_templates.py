"""check_coverage finds a Secret key a release reads that the on-prem template lacks."""

import copy
import shutil

import pytest

import check_secret_templates as cst

pytestmark = pytest.mark.skipif(
    shutil.which("kustomize") is None,
    reason="kustomize required; validate-deploy installs it",
)


def test_a_secretname_and_key_ref_needs_the_templated_key(monkeypatch):
    cluster_vars, _ = cst.fixture_values()
    assert cst.check_coverage(cluster_vars, "base alone", ()) == []
    real = cst.templates

    def renamed(components=None):
        docs = copy.deepcopy(real(components))
        for d in docs:
            if d["metadata"]["name"] == "report-viewer-env":
                d["stringData"]["db_url"] = d["stringData"].pop("database_url")
        return tuple(docs)

    monkeypatch.setattr(cst, "templates", renamed)
    problems = cst.check_coverage(cluster_vars, "base alone", ())
    assert any(
        "report-viewer-env has no key database_url" in p for p in problems
    ), problems
