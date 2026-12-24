"""Tests for the xnat-setup Job's script (deploy/base/xnat/setup/xnat_setup.py): each plan
equals what the Ansible role's template or filter decides for the same answers, and the
component's defaults equal the role's."""

import importlib.util
import json

import jinja2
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


RECONCILER_VARS = yaml.safe_load(
    (ar.ROLES / "xnat_role_reconciler" / "vars" / "main.yaml").read_text()
)
HOST = "scout.example.org"


def reconciler_var(name: str, password="pw"):
    """A var of the xnat_role_reconciler role's vars/main.yaml, its strings rendered for
    the Job's login, a host and a password."""
    env = ar.environment()
    ctx = {
        "xnat_role_reconciler_xnat_username": setup.RECONCILER,
        "server_hostname": HOST,
        "_xnat_role_reconciler_xnat_password": password,
    }
    ctx["_xnat_role_reconciler_login_path"] = env.from_string(
        RECONCILER_VARS["_xnat_role_reconciler_login_path"]
    ).render(**ctx)

    def render(v):
        if isinstance(v, str):
            return env.from_string(v).render(**ctx)
        if isinstance(v, list):
            return [render(x) for x in v]
        if isinstance(v, dict):
            return {k: render(x) for k, x in v.items()}
        return v

    return render(RECONCILER_VARS[name])


def role_template(name: str, **ctx):
    env = ar.environment(
        loader=jinja2.FileSystemLoader(str(ar.ROLES / "xnat" / "templates"))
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
    requests = reconciler_var("_xnat_role_reconciler_repair")

    def stdout(body):
        return "200\n" + json.dumps(body) if body is not None else "500\n"

    ansible = filters.xnat_role_reconciler_needed_repairs(
        requests, stdout(account), stdout(roles), signin
    )
    ours = setup.account_repairs(account, roles, signin)
    # The same requests, in order: method, path and body, the password sent apart.
    assert [
        (
            r["method"],
            r["path"],
            {"password": "pw"} if r.get("secret") else r.get("body"),
        )
        for r in ours
    ] == [(r["method"], r["path"], r.get("body")) for r in ansible]
    assert not any("password" in json.dumps(r.get("body")) for r in ours)


def test_account_create_and_restart_marker_match_the_role():
    (create,) = reconciler_var("_xnat_role_reconciler_create")
    assert (create["method"], create["path"]) == ("POST", "/xapi/users")
    assert setup.create_body("pw", HOST) == create["body"]
    assert (
        setup.RESTART_PENDING == RECONCILER_VARS["_xnat_role_reconciler_restart_marker"]
    )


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


class FakeKube:
    def __init__(self, annotations=None):
        self.secrets = {s: dict(a) for s, a in (annotations or {}).items()}
        self.events = []

    def annotations(self, secret):
        return dict(self.secrets.get(secret, {}))

    def annotate(self, secret, key, value):
        self.events.append(("annotate", secret, key, value))
        if value is None:
            self.secrets.get(secret, {}).pop(key, None)
        else:
            self.secrets.setdefault(secret, {})[key] = value

    def restart(self, deployment):
        self.events.append(("restart", deployment))


class FakeXnat:
    """XNAT holding the reconciler's account (healthy unless told) or not."""

    url = "http://xnat"

    def __init__(self, events, exists=True, roles=("Administrator", "non_expiring")):
        self.events, self.exists, self.roles = events, exists, list(roles)
        self.fail_sends = False

    def get_json(self, label, path, kind, required=True):
        if "/authDetails/" in path:
            return [{"authMethod": "localdb"}]
        if path.endswith("/roles"):
            return self.roles
        if path == setup.RECONCILER_PATH:
            return {"enabled": True, "verified": True}
        return ["admin"] + ([setup.RECONCILER] if self.exists else [])

    def signin_status(self, auth):
        return 200

    def send(self, req, secret_body=None):
        self.events.append(("send", req["label"]))
        if self.fail_sends:
            raise setup.SetupError(req["label"])


def run_account(kube, xnat):
    setup.reconciler_account(xnat, kube, "pw", "scout.test")


PENDING = (setup.RECONCILER_SECRET, setup.RESTART_PENDING)


def test_a_due_restart_survives_a_run_with_nothing_to_repair():
    kube = FakeKube({setup.RECONCILER_SECRET: {setup.RESTART_PENDING: "true"}})
    run_account(kube, FakeXnat(kube.events))
    assert kube.events == [
        ("restart", setup.RECONCILER),
        ("annotate", *PENDING, None),
    ]


def test_the_restart_is_noted_before_the_first_write():
    kube = FakeKube()
    run_account(kube, FakeXnat(kube.events, exists=False))
    assert kube.events[0] == ("annotate", *PENDING, "true")
    assert kube.events[1] == ("send", "create the reconciler's XNAT account")
    assert kube.events[-2:] == [
        ("restart", setup.RECONCILER),
        ("annotate", *PENDING, None),
    ]


def test_a_failed_repair_leaves_the_restart_due():
    kube = FakeKube()
    xnat = FakeXnat(kube.events, roles=["non_expiring"])
    xnat.fail_sends = True
    with pytest.raises(setup.SetupError):
        run_account(kube, xnat)
    assert kube.secrets[setup.RECONCILER_SECRET] == {setup.RESTART_PENDING: "true"}
    assert ("restart", setup.RECONCILER) not in kube.events


def test_a_healthy_account_changes_nothing():
    kube = FakeKube()
    run_account(kube, FakeXnat(kube.events))
    assert kube.events == []


@pytest.fixture
def main_env(monkeypatch, tmp_path):
    for name in ("admin", "reconciler"):
        (tmp_path / name).write_text("pw\n")
    for key, value in dict(
        XNAT_URL="http://xnat",
        XNAT_RELEASE="xnat",
        SERVER_HOSTNAME="scout.test",
        ADMIN_PASSWORD_FILE=str(tmp_path / "admin"),
        RECONCILER_PASSWORD_FILE=str(tmp_path / "reconciler"),
        SETUP_REVISION="2",
    ).items():
        monkeypatch.setenv(key, value)

    def run(annotations, wait_error=None):
        kube = FakeKube({setup.ADMIN_SECRET: annotations})
        kube.values = lambda: {}
        waits = []

        class Xnat:
            def __init__(self, url, password):
                pass

            def wait(self):
                waits.append(1)
                if wait_error:
                    raise wait_error("refused")

        monkeypatch.setattr(setup, "Kube", lambda: kube)
        monkeypatch.setattr(setup, "Xnat", Xnat)
        for step in (
            "container_service",
            "site_anonymization",
            "dicom_scp",
            "reconciler_account",
        ):
            monkeypatch.setattr(setup, step, lambda *a: None)
        return setup.main(), kube, waits

    return run


@pytest.mark.parametrize(
    "statuses, error",
    [
        ([401, 401, 401, 401, 0], setup.AdminRefused),  # a refusal, then a timeout
        ([0, 503, 0, 503, 0], setup.SetupError),
    ],
)
def test_any_refused_sign_in_is_a_refusal(monkeypatch, statuses, error):
    answers = iter(statuses)
    monkeypatch.setattr(setup.time, "sleep", lambda s: None)
    monkeypatch.setattr(setup, "http", lambda *a, **k: (200, ""))  # buildInfo
    xnat = setup.Xnat("http://xnat", "pw")
    monkeypatch.setattr(xnat, "signin_status", lambda auth: next(answers))
    with pytest.raises(error) as raised:
        xnat.wait()
    assert type(raised.value) is error


def test_no_admin_sign_in_after_a_refusal_in_the_same_revision(main_env):
    code, kube, waits = main_env({setup.ADMIN_REFUSED: "2"})
    assert (code, waits, kube.events) == (1, [], [])


def test_a_refusal_is_noted_with_the_revision(main_env):
    code, kube, waits = main_env({}, wait_error=setup.AdminRefused)
    assert code == 1 and waits == [1]
    assert kube.secrets[setup.ADMIN_SECRET] == {setup.ADMIN_REFUSED: "2"}


def test_other_wait_failures_note_nothing(main_env):
    code, kube, _ = main_env({}, wait_error=setup.SetupError)
    assert code == 1 and kube.events == []


def test_a_new_revision_signs_in_and_clears_the_old_refusal(main_env):
    code, kube, waits = main_env({setup.ADMIN_REFUSED: "1"})
    assert code == 0 and waits == [1]
    assert kube.secrets[setup.ADMIN_SECRET] == {}


def test_the_job_mounts_and_may_annotate_the_scripts_secrets():
    docs = [d for d in yaml.safe_load_all((SETUP.parent / "job.yaml").read_text()) if d]
    role = next(d for d in docs if d["kind"] == "Role")
    job = next(d for d in docs if d["kind"] == "Job")
    secrets = {setup.ADMIN_SECRET, setup.RECONCILER_SECRET}
    rule = next(r for r in role["rules"] if r["resources"] == ["secrets"])
    assert set(rule["resourceNames"]) == secrets and set(rule["verbs"]) == {
        "get",
        "patch",
    }
    mounted = {
        v["secret"]["secretName"]
        for v in job["spec"]["template"]["spec"]["volumes"]
        if "secret" in v
    }
    assert mounted == secrets


@pytest.mark.parametrize(
    "value", [True, False, None, "true", "True", "yes", "on", "1", 1, 0, "no", "", "x"]
)
def test_to_bool_is_ansibles(value):
    assert setup.to_bool(value) == ar.ansible_bool(value)
