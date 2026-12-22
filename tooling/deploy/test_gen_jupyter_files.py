"""The jupyter base's generated files (deploy/base/jupyter/files/ and the on-prem
security-headers Middleware) match what gen_jupyter_files.py renders from the Ansible
role and scout-knowledge/.
"""

import pytest
import yaml

import ansible_render as ar
import gen_jupyter_files as gen


@pytest.fixture(scope="module")
def outputs():
    return gen.outputs()


def test_committed_copies_are_current():
    assert gen.main(["--check"]) == 0


def test_samples_point_at_the_site_docs_and_escape_dollars(outputs):
    samples = {k: v for k, v in outputs.items() if k.startswith(gen.OUT + "/samples/")}
    assert samples
    latest = ar.defaults("scout_common")["scout_docs_latest_url"]
    for rel, text in samples.items():
        assert latest not in text, rel
        # Every $ is either Flux's ${scout_docs_url} or an escaped $$.
        assert "$" not in text.replace("${scout_docs_url}", "").replace("$$", ""), rel


def test_every_notebook_skill_file_is_mounted(outputs):
    data = gen.knowledge()
    values = yaml.safe_load(outputs[gen.OUT + "/knowledge-values.yaml"])
    volumes = values["singleuser"]["storage"]["extraVolumes"]
    codex = {i["key"] for i in volumes["codex-skills"]["configMap"]["items"]}
    skills = {k for k in data if k.startswith(("skills__", "notebook-skills__"))}
    assert skills and codex == skills
