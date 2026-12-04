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
    xnat_role_reconciler_account_changed,
    xnat_role_reconciler_sso_linked,
)

HEALTHY = {
    "account_existed": True,
    "signin_probe_stdout": "200",
    "enable_response_stdout": "304\n",
    "roles_before": ["Administrator", "non_expiring"],
}


@pytest.mark.parametrize(
    "change",
    [
        pytest.param(
            {"account_existed": False, "signin_probe_stdout": ""}, id="created"
        ),
        pytest.param({"signin_probe_stdout": "401"}, id="signin-refused"),
        pytest.param({"signin_probe_stdout": "000"}, id="signin-no-answer"),
        pytest.param({"signin_probe_stdout": ""}, id="signin-no-output"),
        pytest.param({"signin_probe_stdout": None}, id="signin-missing"),
        pytest.param(
            {"enable_response_stdout": "200\n{}"}, id="enabled-or-verified-set"
        ),
        pytest.param({"roles_before": ["non_expiring"]}, id="administrator-missing"),
        pytest.param({"roles_before": ["Administrator"]}, id="non-expiring-missing"),
        pytest.param({"roles_before": []}, id="roles-unread"),
        pytest.param({"roles_before": None}, id="roles-none"),
    ],
)
def test_each_condition_alone_restarts(change):
    assert xnat_role_reconciler_account_changed(**{**HEALTHY, **change}) is True


def test_no_condition_keeps_the_pod():
    assert xnat_role_reconciler_account_changed(**HEALTHY) is False


def test_extra_roles_do_not_restart():
    roles = ["Administrator", "non_expiring", "CustomFormManager"]
    assert (
        xnat_role_reconciler_account_changed(**{**HEALTHY, "roles_before": roles})
        is False
    )


def test_status_is_read_from_the_first_line_only():
    body_with_200 = '304\n{"note": "200"}'
    assert (
        xnat_role_reconciler_account_changed(
            **{**HEALTHY, "enable_response_stdout": body_with_200}
        )
        is False
    )


def test_filter_is_registered():
    assert (
        FilterModule().filters()["xnat_role_reconciler_account_changed"]
        is xnat_role_reconciler_account_changed
    )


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
