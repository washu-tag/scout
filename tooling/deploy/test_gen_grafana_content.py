"""Tests for gen_grafana_content: the committed output is current, and Flux's
substitution of it gives back what the Ansible grafana role renders."""

import functools
import json
import os
import shutil
import subprocess

import pytest
import yaml

import ansible_render as ar
import gen_grafana_content as g
from check_secret_templates import VAR, subst, var_names
from gen_cluster_vars import DEFAULT_REQUIRED, component_contract

# Distinct values per namespace, so a placeholder bound to the wrong cluster-var shows.
VALUES = {
    "server_hostname": "scout.example.edu",
    "keycloak_namespace": "ns-keycloak",
    "oauth2_proxy_namespace": "ns-oauth2-proxy",
    "minio_tenant_namespace": "ns-minio",
    "scout_core_namespace": "ns-core",
    "scout_extractor_namespace": "ns-extractor",
    "valkey_namespace": "ns-valkey",
    "scout_analytics_namespace": "ns-analytics",
    "xnat_namespace": "ns-xnat",
}


@functools.cache
def generated() -> dict:
    """{(kind dir, name): content} of each ConfigMap the committed kustomizations make,
    the base's and the components'."""
    kinds = {label: kind_dir for kind_dir, label in g.KINDS.items()}
    out = {}
    for root in (g.OUT, *(out for out, _, _ in g.COMPONENTS.values())):
        doc = yaml.safe_load((root / "kustomization.yaml").read_text())
        for gen in doc["configMapGenerator"]:
            (label,) = gen["options"]["labels"]
            kind_dir, name = kinds[label], gen["name"]
            assert gen["files"] == ["{}/{}.json".format(kind_dir, name)], gen
            assert (kind_dir, name) not in out, name
            out[(kind_dir, name)] = (root / gen["files"][0]).read_text()
    return out


def role_render(kind_dir: str, name: str) -> str:
    """What the role renders with VALUES and XNAT on (rule receivers dropped, as the
    tool does)."""
    text = g.render(kind_dir, name + ".json.j2", VALUES)
    return g.strip_receivers(text, name) if kind_dir == "alerts" else text


def test_committed_output_is_current():
    assert g.main(["--check"]) == 0


def test_flux_substitution_gives_the_role_render():
    """Flux's substitution of each ConfigMap equals the role's render of its template."""
    for (kind_dir, name), content in generated().items():
        assert subst(content, VALUES) == role_render(kind_dir, name), (kind_dir, name)


def test_only_cluster_vars_are_substituted():
    required = set(component_contract(DEFAULT_REQUIRED)[0])
    for key, content in generated().items():
        names = var_names(content)
        assert names <= set(g.CLUSTER_VARS.values()) <= required, key
        # Nothing but $$ and ${cluster_var} may carry a $ (Flux would substitute it).
        assert "$" not in VAR.sub("", content), key


def test_grafana_variables_survive_as_literals():
    content = generated()[("dashboards", "minio-dashboard")]
    assert "$${datasource}" in content
    assert "${datasource}" in subst(content, VALUES)


def test_xnat_gated_alerts_go_to_the_component():
    tdir = g.ROLE / "templates" / "alerts"
    xnat = {p.name for p in tdir.glob("*.json.j2") if "enable_xnat" in p.read_text()}
    assert len(xnat) == 17
    assert not xnat & {p.name for p in g.templates("alerts")}
    assert xnat == {p.name for p in g.templates("alerts", "xnat")}
    # Rendered with XNAT on: rules, never the disabled branch's deleteRules.
    for name in xnat:
        content = generated()[("alerts", name[: -len(".json.j2")])]
        assert "deleteRules" not in content and "${xnat_namespace}" in content


def test_hl7_alerts_go_to_the_listener_component():
    hl7 = {p.name for p in g.templates("alerts", "hl7-listener")}
    assert hl7 == {
        "hl7-batcher-exchange-failures-alert.json.j2",
        "hl7-batcher-stalled-alert.json.j2",
        "hl7-dead-letter-alert.json.j2",
        "hl7-exchange-failures-alert.json.j2",
        "no-hl7-received-alert.json.j2",
    }
    assert not hl7 & {p.name for p in g.templates("alerts")}
    assert not hl7 & {p.name for p in g.templates("alerts", "xnat")}


def test_flux_safe_escapes_then_binds():
    text = "x $__rate_interval ${datasource} $1 " + g.SENTINEL.format(
        "keycloak_namespace"
    )
    assert (
        g.flux_safe(text)
        == "x $$__rate_interval $${datasource} $$1 ${keycloak_namespace}"
    )


def test_unmapped_variable_fails(tmp_path, monkeypatch):
    (tmp_path / "templates" / "alerts").mkdir(parents=True)
    (tmp_path / "templates" / "alerts" / "x.json.j2").write_text('{"a": "[% nope %]"}')
    monkeypatch.setattr(g, "ROLE", tmp_path)
    with pytest.raises(g.GenError, match="nope"):
        g.render("alerts", "x.json.j2")


def test_sync_reports_then_repairs_drift(tmp_path):
    (tmp_path / "stray.json").write_text("{}")
    (tmp_path / "a.json").write_text("old")
    files = {"a.json": "new", "d/b.json": "b"}
    assert ar.sync(tmp_path, files, check=True, tool="x.py") == 1
    assert ar.sync(tmp_path, files, check=False, tool="x.py") == 0
    assert ar.sync(tmp_path, files, check=True, tool="x.py") == 0
    assert not (tmp_path / "stray.json").exists()


@pytest.mark.skipif(
    shutil.which("ansible-playbook") is None, reason="needs ansible-core"
)
def test_matches_the_ansible_template_lookup(tmp_path):
    """The role's own lookup (ansible-core) renders the same JSON as Flux's
    substitution of the generated ConfigMaps, for every template."""
    play = [
        {
            "hosts": "localhost",
            "gather_facts": False,
            # One task for every template: a copy per template starts a process each.
            "tasks": [
                {
                    "ansible.builtin.copy": {
                        "dest": "{{ out }}/renders.json",
                        "content": (
                            "{{ query('template', *paths, variable_start_string='[%',"
                            " variable_end_string='%]') | to_json }}"
                        ),
                    }
                }
            ],
        }
    ]
    ctx = g.context(VALUES)
    paths = [str(g.ROLE / "templates" / k / (n + ".json.j2")) for k, n in generated()]
    ctx.update(out=str(tmp_path), paths=paths, grafana_alert_contact_point="slack")
    (tmp_path / "play.yaml").write_text(yaml.safe_dump(play))
    (tmp_path / "vars.json").write_text(json.dumps(ctx))
    subprocess.run(
        [
            "ansible-playbook",
            "-i",
            "localhost,",
            "-c",
            "local",
            "-e",
            "@vars.json",
            "play.yaml",
        ],
        cwd=tmp_path,
        check=True,
        capture_output=True,
        env=dict(os.environ, ANSIBLE_NOCOLOR="1"),
    )
    renders = json.loads((tmp_path / "renders.json").read_text())
    assert len(renders) == len(generated())
    for ((kind_dir, name), content), text in zip(generated().items(), renders):
        ansible = json.loads(text)
        for group in ansible.get("groups", []):
            for rule in group.get("rules", []):
                assert rule.pop("notification_settings") == {"receiver": "slack"}
        assert json.loads(subst(content, VALUES)) == ansible, (kind_dir, name)
