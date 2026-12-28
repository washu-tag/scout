"""The mapping list, settings, tuning and the log line format."""

import json
import logging
from pathlib import Path

import pytest

from scout_xnat_role_reconciler import logfmt
from scout_xnat_role_reconciler.config import parse_mappings
from scout_xnat_role_reconciler.model import RoleMapping
from scout_xnat_role_reconciler.settings import ENV_PREFIX, RequiredSettings, Settings
from scout_xnat_role_reconciler.tuning import HIDDEN, Tuning

CASES = json.loads((Path(__file__).parent / "data" / "mapping-cases.json").read_text())


@pytest.mark.parametrize("case", CASES, ids=[c["id"] for c in CASES])
def test_mapping_cases(case):
    mappings, problems = parse_mappings(json.dumps(case["mappings"]))
    if case["valid"]:
        assert problems == []
        assert len(mappings) == len(case["mappings"])
    else:
        assert mappings == ()
        assert any(case["problem"] in p for p in problems), problems


def test_parsed_values():
    text = (
        '[{"keycloak_group": "/g", "xnat_role": "R", "dry_run": true, "retire": true}]'
    )
    assert parse_mappings(text) == ((RoleMapping("/g", "R", True, True),), [])


@pytest.mark.parametrize(
    ("text", "problem"),
    [
        ("{not json", "not valid JSON"),
        ('{"a": 1}', "must be a JSON list"),
        ("[5]", "entry 0"),
    ],
    ids=["invalid-json", "not-a-list", "entry-not-object"],
)
def test_malformed_lists(text, problem):
    mappings, problems = parse_mappings(text)
    assert mappings == () and problem in problems[0]


class TestSettings:
    def test_defaults(self):
        s = Settings()
        assert (s.client_id, s.xnat_username, s.dry_run, s.mappings) == (
            "xnat_role_reconciler_svc",
            "xnat-role-reconciler",
            False,
            "[]",
        )
        assert s.tuning() == Tuning()
        assert s.changed_tuning() == []

    @pytest.mark.parametrize(("raw", "expected"), [("true", True), (" FALSE ", False)])
    def test_dry_run_strict_strings(self, monkeypatch, raw, expected):
        monkeypatch.setenv(f"{ENV_PREFIX}DRY_RUN", raw)
        assert Settings().dry_run is expected

    @pytest.mark.parametrize("raw", ["yes", "1", ""])
    def test_dry_run_rejects_loose_values(self, monkeypatch, raw):
        monkeypatch.setenv(f"{ENV_PREFIX}DRY_RUN", raw)
        with pytest.raises(SystemExit, match=f"{ENV_PREFIX}DRY_RUN"):
            Settings()

    def test_dry_run_accepts_a_bool(self):
        assert Settings(dry_run=False).dry_run is False

    def test_hidden_tuning(self, monkeypatch):
        monkeypatch.setenv(f"{ENV_PREFIX}CHECK_INTERVAL_SECONDS", "3")
        s = Settings()
        assert s.tuning().check_interval == 3.0
        assert s.changed_tuning() == [f"{ENV_PREFIX}CHECK_INTERVAL_SECONDS"]

    @pytest.mark.parametrize("name", HIDDEN)
    def test_hidden_tuning_must_be_positive(self, monkeypatch, name):
        monkeypatch.setenv(f"{ENV_PREFIX}{name.upper()}_SECONDS", "0")
        with pytest.raises(SystemExit, match=f"{name.upper()}_SECONDS"):
            Settings()

    def test_required_names_the_variable(self):
        with pytest.raises(SystemExit, match=f"{ENV_PREFIX}CLIENT_SECRET_FILE"):
            RequiredSettings()


def test_tuning_defaults():
    t = Tuning()
    assert (t.check_interval, t.pending_read_interval, t.daily_refresh_interval) == (
        60,
        900,
        86400,
    )
    assert (
        t.xnat_request_delay,
        t.xnat_account_timeout,
        t.xnat_list_timeout,
        t.keycloak_timeout,
    ) == (0.1, 5, 30, 10)
    assert (t.group_page_size, t.member_page_size) == (100, 500)
    assert t.credentials_stop == 21600


class TestLogfmt:
    def test_bare_and_quoted_values(self):
        assert logfmt.line(
            "role_granted", login="j_d", dry_run=False, note="two words"
        ) == ('event=role_granted login=j_d dry_run=false note="two words"')

    def test_forged_username_stays_one_line(self):
        text = logfmt.line(
            "pending_user", keycloak_user='x"\nevent=role_granted login=admin'
        )
        assert (
            "\n" not in text
            and text.count("event=") == 2
            and text.startswith("event=pending_user ")
        )

    def test_event_logs(self, caplog):
        with caplog.at_level(logging.INFO, logger="xnat-role-reconciler"):
            logfmt.event(logging.INFO, "start", version="1")
        assert caplog.messages == ["event=start version=1"]


@pytest.mark.parametrize(
    ("name", "value", "changed"),
    [
        pytest.param(
            "ACCOUNT_SYNC", "true", {"account_sync": True}, id="account-sync-switch"
        ),
        pytest.param(
            "ACCOUNT_SYNC_DRY_RUN",
            "true",
            {"account_sync_dry_run": True},
            id="account-sync-dry-run",
        ),
        pytest.param("NOT_A_SETTING", "x", {}, id="any-other-name"),
    ],
)
def test_unknown_prefixed_variable_ignored(monkeypatch, name, value, changed):
    """An image older than a setting starts with the setting's variable set;
    this image reads the account sync variables."""
    monkeypatch.setenv(f"{ENV_PREFIX}{name}", value)
    assert Settings().model_dump() == {
        **Settings.model_construct().model_dump(),
        **changed,
    }


@pytest.mark.parametrize(
    ("variables", "expected"),
    [
        pytest.param({}, (False, False), id="both-off-by-default"),
        pytest.param({"ACCOUNT_SYNC": " TRUE "}, (True, False), id="switch-on"),
        pytest.param(
            {"ACCOUNT_SYNC": "true", "ACCOUNT_SYNC_DRY_RUN": "true"},
            (True, True),
            id="switch-and-dry-run-on",
        ),
        pytest.param({"ACCOUNT_SYNC": "yes"}, "ACCOUNT_SYNC", id="switch-loose-value"),
        pytest.param(
            {"ACCOUNT_SYNC_DRY_RUN": "maybe"},
            "ACCOUNT_SYNC_DRY_RUN",
            id="dry-run-loose-value",
        ),
    ],
)
def test_account_sync_settings(monkeypatch, variables, expected):
    for name, value in variables.items():
        monkeypatch.setenv(f"{ENV_PREFIX}{name}", value)
    if isinstance(expected, str):
        with pytest.raises(SystemExit, match=f"{ENV_PREFIX}{expected}:"):
            Settings()
        return
    s = Settings()
    assert (s.account_sync, s.account_sync_dry_run) == expected


def test_account_failure_tuning_is_not_a_setting():
    names = ("account_failures_before_block", "account_failure_window")
    assert ([getattr(Tuning(), n) for n in names], set(names) & set(HIDDEN)) == (
        [3, 1800],
        set(),
    )
