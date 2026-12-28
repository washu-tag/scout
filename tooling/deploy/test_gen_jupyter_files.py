"""The jupyter base's generated files (deploy/base/jupyter/files/ and the on-prem
security-headers Middleware) match what gen_jupyter_files.py renders from the Ansible
role and scout-knowledge/.
"""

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
