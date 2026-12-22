"""Tests for the xnat-setup Job's script (deploy/base/xnat/setup/xnat_setup.py): each plan
equals what the Ansible role's template or filter decides for the same answers, and the
component's defaults equal the role's."""

import importlib.util
import json

import pytest
import yaml

import ansible_render as ar

SETUP = ar.REPO / "deploy" / "base" / "xnat" / "setup" / "xnat_setup.py"
_spec = importlib.util.spec_from_file_location("xnat_setup", SETUP)
setup = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(setup)

_spec = importlib.util.spec_from_file_location(
    "reconciler_filters",
    ar.REPO / "ansible" / "filter_plugins" / "xnat_role_reconciler.py",
)
filters = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(filters)


def role_template(name: str, **ctx):
    env = ar.environment(
        loader=__import__("jinja2").FileSystemLoader(
            str(ar.ROLES / "xnat" / "templates")
        )
    )
    env.filters["to_json"] = json.dumps
    env.filters["combine"] = lambda a, b: {**a, **b}
    return json.loads(env.get_template(name).render(**ctx))


CURRENT = [
    {
        "id": 1,
        "aeTitle": "XNAT",
        "port": 8104,
        "enabled": True,
        "customProcessing": False,
    },
    {"id": 2, "aeTitle": "OTHER", "port": 8105, "enabled": True},
]


@pytest.mark.parametrize(
    "receivers",
    [
        [{"ae_title": "XNAT", "port": 8104}],
        [{"ae_title": "XNAT", "port": 8104, "enabled": False}],
        [{"ae_title": "XNAT", "port": "8104", "settings": {"customProcessing": True}}],
        [
            {"ae_title": "NEW", "port": 8106},
            {"ae_title": "GONE", "port": 8107, "enabled": "no"},
        ],
        [{"ae_title": "OTHER", "port": 8105, "settings": {"identifier": "dqr"}}],
    ],
)
def test_scp_plan_matches_the_role(receivers):
    ansible = role_template(
        "dicom-scp-plan.json.j2",
        xnat_dicom_scp_receivers=receivers,
        _xnat_scp_current=CURRENT,
    )
    for req in ansible:
        req.pop("show_response")
    assert setup.scp_plan(receivers, CURRENT) == [
        {**req, "label": "receiver " + req["label"]} for req in ansible
    ]


@pytest.mark.parametrize(
    "want",
    [
        {},
        {"script": 'version "6.1"\n'},
        {"script": "same\n"},
        {"enabled": True},
        {"enabled": "false"},
        {"script": "new\n", "enabled": False},
    ],
)
def test_anon_changes_match_the_role(want):
    current = {
        "sitewideAnonymizationScript": "same\n",
        "enableSitewideAnonymizationScript": True,
    }
    ctx = dict(
        _xnat_site_anon_current=current, _xnat_site_anon_script=want.get("script", "")
    )
    if want.get("enabled") is not None:
        ctx["_xnat_site_anon_enabled"] = ar.ansible_bool(want["enabled"])
    assert setup.anon_changes(want, current) == role_template(
        "site-anon-changes.json.j2", **ctx
    )


def test_cs_config_matches_the_role():
    tolerations = [{"key": "workload.type", "operator": "Equal", "value": "cs"}]
    ansible = role_template(
        "cs-config.json.j2",
        xnat_helm_release_name="xnat",
        xnat_cs_swarm_constraints=["node.role==worker"],
        xnat_cs_kubernetes_tolerations=tolerations,
    )
    settings = {
        "swarmConstraints": ["node.role==worker"],
        "kubernetesTolerations": tolerations,
    }
    assert setup.cs_config("xnat", settings) == ansible


@pytest.mark.parametrize(
    "account, roles, signin",
    [
        ({"enabled": True, "verified": True}, ["Administrator", "non_expiring"], "200"),
        ({"enabled": False, "verified": True}, ["Administrator"], "401"),
        (None, None, ""),
        ({"enabled": True, "verified": False}, ["non_expiring"], "200"),
    ],
)
def test_account_repairs_match_the_role(account, roles, signin):
    requests = [
        {"repairs": "flags"},
        {"repairs": "password"},
        {"repairs": "role", "role": "Administrator"},
        {"repairs": "role", "role": "non_expiring"},
    ]

    def stdout(body):
        return "200\n" + json.dumps(body) if body is not None else "500\n"

    ansible = filters.xnat_role_reconciler_needed_repairs(
        requests, stdout(account), stdout(roles), signin
    )
    ours = setup.account_repairs("xnat-role-reconciler", account, roles, signin)
    kinds = [r.get("role") or r["repairs"] for r in ansible]
    assert [
        (
            "flags"
            if "enable" in r["label"]
            else "password" if r.get("secret") else r["path"].rsplit("/", 1)[1]
        )
        for r in ours
    ] == kinds
    assert all(r["path"].startswith("/xapi/users/xnat-role-reconciler") for r in ours)
    assert not any("password" in json.dumps(r.get("body")) for r in ours)


def test_merge_is_helms():
    base = {"a": {"b": 1, "c": [1, 2]}, "d": 1, "e": {"f": 1}}
    over = {"a": {"c": [3]}, "d": None, "e": "x"}
    assert setup.merge(base, over) == {"a": {"b": 1, "c": [3]}, "e": "x"}


def test_receivers_need_a_service_port():
    service = [{"ae_title": "8104", "port": 8104}]
    assert setup.receiver_problems([{"ae_title": "XNAT", "port": 8104}], service) == []
    assert (
        setup.receiver_problems(
            [{"ae_title": "X", "port": 9, "enabled": False}], service
        )
        == []
    )
    (problem,) = setup.receiver_problems([{"ae_title": "X", "port": 9}], service)
    assert "X:9" in problem and "dicom_scp.recievers" in problem
    assert setup.receiver_problems({"ae_title": "X"}, service)


def test_defaults_are_the_roles():
    doc = yaml.safe_load(
        (ar.REPO / "deploy/base/xnat/server/defaults.yaml").read_text()
    )
    values = yaml.safe_load(doc["data"]["values.yaml"])
    role = ar.defaults("xnat")
    scout = values["scout"]
    assert scout["dicomScpReceivers"] == role["xnat_dicom_scp_receivers"]
    assert values["containerService"] == role["xnat_container_service"]
    assert scout["containerService"] == {
        "kubernetesTolerations": role["xnat_cs_kubernetes_tolerations"],
        "swarmConstraints": role["xnat_cs_swarm_constraints"],
    }
    assert scout["siteAnonymization"] == {} and role["xnat_site_anon_enabled"] is None
    assert (
        setup.receiver_problems(
            scout["dicomScpReceivers"], values["dicom_scp"]["recievers"]
        )
        == []
    )


def test_the_script_has_no_flux_variable():
    # Its ConfigMap opts out of substitution, but a ${...} would still mislead a reader.
    assert "${" not in SETUP.read_text()
