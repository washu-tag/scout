"""The jupyter base's generated files (deploy/base/jupyter/files/ and the on-prem
security-headers Middleware) match what gen_jupyter_files.py renders from the Ansible
role and scout-knowledge/.
"""

import json
import shutil
import subprocess
import sys

import jinja2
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


@pytest.mark.skipif(
    shutil.which("ansible-playbook") is None,
    reason="ansible-core required; ci.yaml's Ansible unit-test job installs it",
)
def test_knowledge_matches_the_role_tasks(tmp_path):
    """scout_common's scout_knowledge tasks, less the ConfigMap apply, run through
    ansible-core with the role's defaults: the notebook's share of their data is
    knowledge()."""
    role_tasks = ar.ROLES / "scout_common" / "tasks" / "scout_knowledge.yaml"
    tasks = [
        t
        for t in yaml.safe_load(role_tasks.read_text())
        if "kubernetes.core.k8s" not in t
    ]
    (tmp_path / "tasks.yaml").write_text(yaml.safe_dump(tasks))
    defaults = ar.defaults("scout_common")
    out = tmp_path / "data.json"
    play = {
        "hosts": "localhost",
        "gather_facts": False,
        "connection": "local",
        "vars": {
            "ansible_python_interpreter": sys.executable,
            "scout_knowledge_dir": str(gen.KNOWLEDGE),
            "scout_knowledge_site_dir": defaults["scout_knowledge_site_dir"],
            "scout_knowledge_exclude": defaults["scout_knowledge_exclude"],
        },
        "tasks": [
            {"ansible.builtin.include_tasks": str(tmp_path / "tasks.yaml")},
            {
                "ansible.builtin.copy": {
                    "content": "{{ _scout_knowledge_data | to_json }}",
                    "dest": str(out),
                }
            },
        ],
    }
    (tmp_path / "play.yaml").write_text(yaml.safe_dump([play]))
    subprocess.run(
        ["ansible-playbook", "-i", "localhost,", str(tmp_path / "play.yaml")],
        cwd=tmp_path,
        check=True,
        capture_output=True,
    )
    role = json.loads(out.read_text())
    chat = ("owui-system-prompt.md", "owui-skills__")
    assert gen.knowledge() == {k: v for k, v in role.items() if not k.startswith(chat)}


@pytest.mark.parametrize("max_age", [0, 7200, 172800])
def test_spawn_banner_follows_the_hubs_cull_age(outputs, max_age):
    """The hub's render of spawn.html says what the role's render does at that cull age."""

    def hub(page, **context):
        base = "{% block heading %}{% endblock %}"
        loader = jinja2.DictLoader({"templates/spawn.html": base, "page": page})
        # JupyterHub's own options (app.py: autoescape=True); test-only, never served.
        # nosemgrep: python.flask.security.xss.audit.direct-use-of-jinja2.direct-use-of-jinja2
        env = jinja2.Environment(loader=loader, autoescape=True)
        text = env.get_template("page").render(**context)
        return " ".join(text.split())

    role = gen.render(
        gen.ROLE / "templates" / "spawn.html.j2",
        jupyter_cull_max_age=max_age,
        scout_docs_url=gen.FLUX["scout_docs_url"],
    )
    page = outputs[gen.OUT + "/spawn.html"]
    # cull_max_age_hours as the templates extraConfig sets it.
    assert hub(page, cull_max_age_hours=max_age // 3600) == hub(role)
