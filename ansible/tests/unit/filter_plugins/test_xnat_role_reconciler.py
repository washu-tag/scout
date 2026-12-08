#!/usr/bin/env python3
"""
Unit tests for the xnat_role_reconciler filter plugin.

Run from ansible/: pytest tests/unit/filter_plugins/test_xnat_role_reconciler.py -v
"""

import json
import sys
from pathlib import Path

filter_plugins_path = Path(__file__).parent.parent.parent.parent / "filter_plugins"
sys.path.insert(0, str(filter_plugins_path))

import pytest
from xnat_role_reconciler import (
    FilterModule,
    xnat_role_reconciler_account_state,
    xnat_role_reconciler_needed_repairs,
    xnat_role_reconciler_sso_linked,
)

REQUESTS = [
    {"label": "flags", "repairs": "flags"},
    {"label": "password", "repairs": "password"},
    {"label": "Administrator", "repairs": "role", "role": "Administrator"},
    {"label": "non_expiring", "repairs": "role", "role": "non_expiring"},
]
# XNAT 1.9's answer to GET /xapi/users/{login}/enabled for an unknown login.
UNKNOWN_LOGIN = (
    "404\nThere was an error in the request : Invalid username and/or password"
)
HEALTHY = {
    "account_stdout": '200\n{"username": "r", "enabled": true, "verified": true}',
    "roles_stdout": '200\n["Administrator", "non_expiring", "CustomFormManager"]',
    "signin_stdout": "200",
}


def needed(**change):
    return [
        r["label"]
        for r in xnat_role_reconciler_needed_repairs(REQUESTS, **{**HEALTHY, **change})
    ]


def test_a_healthy_account_needs_no_repair():
    assert needed() == []


@pytest.mark.parametrize(
    ("change", "labels"),
    [
        pytest.param({"signin_stdout": "401"}, ["password"], id="signin-refused"),
        pytest.param({"signin_stdout": ""}, ["password"], id="no-signin-tried"),
        pytest.param({"signin_stdout": None}, ["password"], id="signin-missing"),
        pytest.param(
            {"account_stdout": '200\n{"enabled": false, "verified": true}'},
            ["flags"],
            id="disabled",
        ),
        pytest.param(
            {"account_stdout": '200\n{"enabled": true, "verified": false}'},
            ["flags"],
            id="unverified",
        ),
        pytest.param(
            {"account_stdout": '200\n{"enabled": "true", "verified": true}'},
            ["flags"],
            id="flag-not-a-boolean",
        ),
        pytest.param({"account_stdout": "500\nerror"}, ["flags"], id="account-unread"),
        pytest.param(
            {"account_stdout": "200\n<html>"}, ["flags"], id="account-not-json"
        ),
        pytest.param(
            {"account_stdout": "200\n[]"}, ["flags"], id="account-not-an-object"
        ),
        pytest.param(
            {"roles_stdout": '200\n["non_expiring"]'},
            ["Administrator"],
            id="role-missing",
        ),
        pytest.param(
            {"roles_stdout": "404\n"},
            ["Administrator", "non_expiring"],
            id="roles-unread",
        ),
        pytest.param(
            {"roles_stdout": '200\n{"roles": []}'},
            ["Administrator", "non_expiring"],
            id="roles-not-a-list",
        ),
    ],
)
def test_each_repair_is_sent_only_when_needed_or_unknown(change, labels):
    assert needed(**change) == labels


def test_a_new_account_gets_every_repair_but_the_flags():
    assert needed(
        account_stdout='200\n{"enabled": true, "verified": true}',
        roles_stdout="200\n[]",
        signin_stdout="",
    ) == ["password", "Administrator", "non_expiring"]


def test_an_unknown_repair_kind_raises():
    with pytest.raises(KeyError):
        xnat_role_reconciler_needed_repairs([{"repairs": "other"}], "", "", "")


@pytest.mark.parametrize(
    ("logins", "enabled", "state"),
    [
        pytest.param('200\n["admin"]', UNKNOWN_LOGIN, "absent", id="absent"),
        pytest.param('200\n["admin", "r"]', "200\nfalse", "disabled", id="disabled"),
        pytest.param('200\n["admin", "r"]', "200\ntrue", "enabled", id="enabled"),
        pytest.param("401\n", "401\n", "unknown", id="admin-refused"),
        pytest.param("401\n", "200\ntrue", "enabled", id="list-unread"),
        pytest.param("200\n[]", "200\ntrue", "enabled", id="list-failed-enabled"),
        pytest.param("200\n[]", "200\nfalse", "disabled", id="list-failed-disabled"),
        pytest.param("200\n[]", UNKNOWN_LOGIN, "unknown", id="list-failed-no-account"),
        pytest.param('200\n["admin"]', "200\ntrue", "enabled", id="enabled-decides"),
        pytest.param('200\n["r"]', "500\nerror", "unknown", id="enabled-unread"),
        pytest.param(
            '200\n["r"]', '200\n"true"', "unknown", id="enabled-not-a-boolean"
        ),
        pytest.param("", "", "unknown", id="no-answers"),
    ],
)
def test_account_state(logins, enabled, state):
    assert xnat_role_reconciler_account_state("r", logins, enabled) == state


def test_filters_are_registered():
    assert FilterModule().filters() == {
        "xnat_role_reconciler_needed_repairs": xnat_role_reconciler_needed_repairs,
        "xnat_role_reconciler_account_state": xnat_role_reconciler_account_state,
        "xnat_role_reconciler_sso_linked": xnat_role_reconciler_sso_linked,
    }


LOCAL = {"xdatUsername": "r", "authMethod": "localdb", "authUser": "r"}
KEYCLOAK = {"xdatUsername": "r", "authMethod": "openid", "authMethodId": "keycloak"}
LDAP = {"xdatUsername": "r", "authMethod": "ldap", "authUser": "r"}


@pytest.mark.parametrize(
    ("rows", "linked"),
    [
        pytest.param([], False, id="no-rows"),
        pytest.param([LOCAL], False, id="local"),
        pytest.param([LOCAL, KEYCLOAK], True, id="keycloak"),
        pytest.param([LDAP], True, id="other-sso"),
    ],
)
def test_sso_linked(rows, linked):
    stdout = f"200\n{json.dumps(rows)}"
    assert xnat_role_reconciler_sso_linked(stdout) is linked
    assert xnat_role_reconciler_sso_linked(stdout + "\n") is linked


@pytest.mark.parametrize(
    "stdout",
    [
        pytest.param("200\n<html>Sign in</html>", id="not-json"),
        pytest.param("200\n", id="empty-body"),
        pytest.param("200", id="status-only"),
        pytest.param('200\n{"authMethod": "localdb"}', id="not-a-list"),
        pytest.param("200\nnull", id="null"),
    ],
)
def test_sso_linked_refuses_an_unreadable_answer(stdout):
    with pytest.raises(ValueError):
        xnat_role_reconciler_sso_linked(stdout)
