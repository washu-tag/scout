"""The chart render checks flag what they claim to, on made-up input."""

import copy
import importlib.util
import json
import runpy
import subprocess
import sys
from pathlib import Path

import pytest
import yaml

HERE = Path(__file__).resolve().parent


def load(name: str):
    spec = importlib.util.spec_from_file_location(
        name.replace("-", "_"), HERE / f"{name}.py"
    )
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


renders = load("check-chart-renders")
realm_check = load("check-realm-clients")


def configmap(name: str, **data: str) -> dict:
    return {"kind": "ConfigMap", "metadata": {"name": name}, "data": data}


def test_valid_render_has_no_problems():
    assert (
        renders.problems([configmap("a", **{"r.json": '{"x": 1}'}), configmap("b")])
        == []
    )


@pytest.mark.parametrize(
    ("docs", "expected"),
    [
        ([configmap("a", **{"r.json": '{"x": 1,}'})], "ConfigMap a r.json"),
        ([configmap("a", **{"r.json": '{"x": 1, "x": 2}'})], "duplicate key 'x'"),
        (
            [configmap("a", **{"r.json": '{"o": {"y": 1, "y": 1}}'})],
            "duplicate key 'y'",
        ),
        ([configmap("a"), configmap("a")], "duplicate resource"),
    ],
    ids=["invalid-json", "duplicate-key", "nested-duplicate-key", "duplicate-resource"],
)
def test_render_problems(docs, expected):
    assert any(expected in problem for problem in renders.problems(docs))


def test_json_check_applies_only_to_json_entries():
    assert renders.problems([configmap("a", **{"r.txt": "{not json"})]) == []


def test_non_mapping_documents_are_skipped():
    assert renders.documents("---\n- a list\n---\nkind: ConfigMap\n") == [
        {"kind": "ConfigMap"}
    ]


@pytest.mark.parametrize(
    ("stderr", "expected"),
    [
        ("Error: bad value\nUse --debug flag\n", "Error: bad value"),
        ("Error: " + "x" * 400 + "incompatible types", "...x"),
        ("", "helm template failed"),
    ],
    ids=["error-line", "long-error-keeps-the-end", "empty"],
)
def test_helm_error(stderr, expected):
    message = renders.helm_error(stderr)
    assert message.startswith(expected) and len(message) <= 303
    if "incompatible" in stderr:
        assert message.endswith("incompatible types")


def test_charts_with_ci_values_are_found_but_not_subcharts(tmp_path):
    for path in ("a/ci/x-values.yaml", "b/values.yaml", "c/charts/d/ci/x-values.yaml"):
        (tmp_path / path).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / path).write_text("")
    assert renders.charts(tmp_path) == [tmp_path / "a"]


RECONCILER = realm_check.RECONCILER
LEGACY = realm_check.LEGACY
OFF = {
    "roles": {"realm": [{"name": "scout-admin"}, {"name": "scout-user"}]},
    "groups": [
        {
            "name": "scout-admin",
            "realmRoles": ["scout-admin"],
            "clientRoles": {"grafana": ["grafana-admin"]},
        },
        {"name": "scout-user", "realmRoles": ["scout-user"], "clientRoles": {}},
    ],
    "clients": [
        {"clientId": "base"},
        {"clientId": "launchpad", "defaultClientScopes": ["roles"]},
    ],
    "users": [],
    "clientScopeMappings": {"realm-management": []},
}
ON = {
    "roles": {
        "realm": [{"name": "scout-admin"}, {"name": "scout-user"}, {"name": LEGACY}]
    },
    "groups": [
        {
            "name": "scout-admin",
            "realmRoles": ["scout-admin", LEGACY],
            "clientRoles": {"grafana": ["grafana-admin"], "xnat": ["xnat-access"]},
        },
        {
            "name": "scout-user",
            "realmRoles": ["scout-user"],
            "clientRoles": {"xnat": ["xnat-access"]},
        },
    ],
    "clients": [
        {"clientId": "base"},
        {"clientId": "xnat"},
        {"clientId": "xnat-tools"},
        {"clientId": RECONCILER, **realm_check.RECONCILER_CLIENT},
        {"clientId": "launchpad", "defaultClientScopes": ["roles", LEGACY]},
    ],
    "scopeMappings": [{"clientScope": LEGACY, "roles": [LEGACY]}],
    "users": [
        {
            "serviceAccountClientId": RECONCILER,
            "clientRoles": {"realm-management": ["view-users"]},
        }
    ],
    "clientScopeMappings": {
        "realm-management": [{"client": RECONCILER, "roles": ["view-users"]}]
    },
}


# legacy-xnat for scout-admin and one site group, as ci/legacy-xnat-groups-values.yaml asks.
GROUPS = {
    "groups": [
        {"name": "scout-admin", "realmRoles": ["scout-admin", LEGACY]},
        {"name": "scout-user", "realmRoles": ["scout-user"]},
        {"name": "data-manager", "realmRoles": [LEGACY]},
        {"name": "xnat-form-manager", "realmRoles": []},
    ]
}


def realms(off: dict = OFF, on: dict = ON, **overrides: dict) -> dict:
    cases = {"off-string": off, "off-bool": off, "on-string": on, "on-bool": on}
    return copy.deepcopy({**cases, **overrides})


def edited(change) -> dict:
    realm = copy.deepcopy(ON)
    change(realm)
    return realm


def test_expected_realms_have_no_problems():
    assert realm_check.problems(realms()) == []


@pytest.mark.parametrize(
    ("cases", "expected"),
    [
        (realms(**{"on-bool": OFF}), "on: string and boolean"),
        (realms(**{"off-bool": ON}), "off: string and boolean"),
        (realms(off=ON), "off renders"),
        (
            realms(on=edited(lambda r: r["clients"].append({"clientId": "extra"}))),
            "on adds",
        ),
        (
            realms(on=edited(lambda r: r["clients"].append({"clientId": "base"}))),
            "appears twice",
        ),
        (
            realms(on=edited(lambda r: r["clients"][3].update(fullScopeAllowed=True))),
            "settings differ",
        ),
        (
            realms(
                on=edited(
                    lambda r: r["users"][0]["clientRoles"]["realm-management"].append(
                        "manage-users"
                    )
                )
            ),
            "service account",
        ),
        (
            realms(on=edited(lambda r: r["users"][0].update(groups=["/scout-admin"]))),
            "service account",
        ),
        (
            realms(
                on=edited(
                    lambda r: r["clientScopeMappings"]["realm-management"][0].update(
                        roles=["manage-users"]
                    )
                )
            ),
            "token scope",
        ),
        (
            realms(on=edited(lambda r: r["groups"][0]["clientRoles"].pop("xnat"))),
            "give scout-admin only xnat-access",
        ),
        (
            realms(on=edited(lambda r: r["groups"][1]["clientRoles"].pop("xnat"))),
            "give scout-user only xnat-access",
        ),
        (
            realms(off={**OFF, "groups": ON["groups"]}),
            "off gives scout-admin",
        ),
    ],
    ids=[
        "boolean-on-renders-off",
        "boolean-off-renders-on",
        "xnat-clients-when-off",
        "extra-client-when-on",
        "duplicate-client-id",
        "full-scope-allowed",
        "extra-account-role",
        "account-in-a-group",
        "token-scope-role",
        "scout-admin-without-xnat-access",
        "scout-user-without-xnat-access",
        "xnat-access-when-off",
    ],
)
def test_realm_problems(cases, expected):
    assert any(expected in problem for problem in realm_check.problems(cases))


def test_only_configmaps_get_the_json_check():
    secret = {"kind": "Secret", "metadata": {"name": "a"}, "data": {"r.json": "{"}}
    assert renders.problems([secret]) == []
    assert renders.problems([secret, secret]) != []


def completed(returncode: int = 0, stdout: str = "", stderr: str = ""):
    return subprocess.CompletedProcess([], returncode, stdout, stderr)


@pytest.mark.parametrize(
    ("result", "expected"),
    [
        (completed(1, stderr="Error: bad value\n"), ["Error: bad value"]),
        (completed(stdout="a: [b\n"), ["not YAML"]),
        (completed(stdout="kind: A\n---\nkind: A\n"), ["duplicate resource"]),
        (completed(stdout="kind: A\n"), []),
    ],
    ids=["helm-error", "not-yaml", "problem", "clean"],
)
def test_check_reports_what_helm_renders(monkeypatch, result, expected):
    calls = []
    monkeypatch.setattr(
        renders.subprocess, "run", lambda args, **_: calls.append(args) or result
    )
    found = renders.check(Path("c"), Path("c/ci/x-values.yaml"))
    assert len(found) == len(expected)
    assert all(e in f for e, f in zip(expected, found))
    assert calls == [["helm", "template", "t", "c", "-f", "c/ci/x-values.yaml"]]


@pytest.mark.parametrize("found", [[], ["boom"]], ids=["clean", "problem"])
def test_main_renders_defaults_and_each_values_file(
    tmp_path, monkeypatch, capsys, found
):
    (tmp_path / "a/ci").mkdir(parents=True)
    (tmp_path / "a/ci/x-values.yaml").write_text("")
    seen = []
    monkeypatch.setattr(
        renders, "check", lambda chart, values: seen.append(values) or found
    )
    assert renders.main(tmp_path) == (1 if found else 0)
    assert seen == [None, tmp_path / "a/ci/x-values.yaml"]
    assert ("::error::" in capsys.readouterr().out) == bool(found)


def test_script_fails_when_no_chart_has_ci_values(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(sys, "argv", ["check-chart-renders.py", str(tmp_path)])
    with pytest.raises(SystemExit) as exit_:
        runpy.run_path(str(HERE / "check-chart-renders.py"), run_name="__main__")
    assert exit_.value.code == 1
    assert "no chart has a ci/" in capsys.readouterr().out


def realm_render(realm: dict) -> str:
    return yaml.safe_dump(
        {"kind": "ConfigMap", "data": {"scout-realm.json": json.dumps(realm)}}
    )


def test_realm_reads_the_rendered_realm(monkeypatch):
    calls = []
    monkeypatch.setattr(
        realm_check.subprocess,
        "run",
        lambda args, **_: calls.append(args) or completed(stdout=realm_render(ON)),
    )
    assert realm_check.realm("on-bool") == ON
    assert calls[0][-1].endswith("ci/xnat-on-bool-values.yaml")


def test_realm_fails_without_a_realm_configmap(monkeypatch):
    monkeypatch.setattr(
        realm_check.subprocess, "run", lambda *_, **__: completed(stdout="kind: A\n")
    )
    with pytest.raises(ValueError, match="no ConfigMap holds scout-realm.json"):
        realm_check.realm("off-string")


def test_expected_realms_have_no_legacy_xnat_problems():
    assert realm_check.legacy_problems(realms(), GROUPS) == []


@pytest.mark.parametrize(
    ("change", "expected"),
    [
        (
            lambda r: r["scopeMappings"].append(
                {"clientScope": "xnat-audience", "roles": [LEGACY]}
            ),
            "into its own scope only",
        ),
        (
            lambda r: r["clients"][4]["defaultClientScopes"].remove(LEGACY),
            "launchpad must link",
        ),
        (
            lambda r: r["groups"][1]["realmRoles"].append(LEGACY),
            "must go to exactly",
        ),
    ],
    ids=["mapped-into-xnat-audience", "launchpad-without-scope", "role-to-everyone"],
)
def test_legacy_xnat_problems_are_reported(change, expected):
    found = realm_check.legacy_problems(realms(on=edited(change)), GROUPS)
    assert any(expected in problem for problem in found)


def test_realm_main_passes_on_the_expected_realms(monkeypatch, capsys):
    cases = {**realms(), "groups": GROUPS}
    monkeypatch.setattr(realm_check, "realm", lambda case, values=None: cases[case])
    assert realm_check.main() == 0
    assert "ok" in capsys.readouterr().out


def test_realm_main_reports_a_missing_realm(monkeypatch, capsys):
    def no_realm(case):
        raise ValueError(f"{case}: no ConfigMap holds scout-realm.json")

    monkeypatch.setattr(realm_check, "realm", no_realm)
    assert realm_check.main() == 1
    assert "::error::off-string: no ConfigMap" in capsys.readouterr().out


def test_realm_script_reports_a_failed_helm_render(monkeypatch, capsys):
    def failing(args, **_):
        raise subprocess.CalledProcessError(1, args)

    monkeypatch.setattr(subprocess, "run", failing)
    with pytest.raises(SystemExit) as exit_:
        runpy.run_path(str(HERE / "check-realm-clients.py"), run_name="__main__")
    assert exit_.value.code == 1
    assert "::error::helm template failed" in capsys.readouterr().out
