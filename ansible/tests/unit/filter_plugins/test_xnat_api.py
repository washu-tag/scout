#!/usr/bin/env python3
"""
Unit tests for the xnat_api filter plugin.

Run from ansible/: pytest tests/unit/filter_plugins/test_xnat_api.py -v
"""

import base64
import sys
from pathlib import Path

filter_plugins_path = Path(__file__).parent.parent.parent.parent / "filter_plugins"
sys.path.insert(0, str(filter_plugins_path))

from xnat_api import FilterModule, xnat_api_responses

ADMIN = "admin-secret"


def call(request, **result):
    return {"item": request, "cmd": f"curl -u admin:{ADMIN}", **result}


def test_keeps_status_and_body_of_a_request_without_a_body():
    calls = {
        "results": [
            call(
                {"method": "GET", "path": "/xapi/users", "label": "list logins"},
                stdout='200\n["admin"]',
            )
        ]
    }
    assert xnat_api_responses(calls, ADMIN) == {
        "results": [
            {
                "method": "GET",
                "path": "/xapi/users",
                "label": "list logins",
                "ok": "2[0-9][0-9]",
                "stdout": '200\n["admin"]',
                "msg": "",
            }
        ]
    }


def test_drops_secrets_of_a_request_with_a_body():
    request = {
        "method": "PUT",
        "path": "/xapi/users/r",
        "ok": "(2[0-9][0-9]|304)",
        "body": {"password": "body-secret"},
    }
    calls = {"results": [call(request, stdout="400\nbad password body-secret")]}
    (result,) = xnat_api_responses(calls, ADMIN)["results"]
    assert result["stdout"] == "400"
    assert result["label"] == "/xapi/users/r"
    assert result["ok"] == "(2[0-9][0-9]|304)"
    assert "secret" not in repr(result)


def test_masks_the_admin_password_in_a_failed_call_message():
    calls = {
        "results": [
            call(
                {"method": "GET", "path": "/x"},
                failed=True,
                msg=f"Failed to execute: admin:{ADMIN}",
            )
        ]
    }
    (result,) = xnat_api_responses(calls, ADMIN)["results"]
    assert result["stdout"] == ""
    assert result["msg"] == "Failed to execute: admin:********"


def test_masks_the_admin_password_in_its_authorization_header():
    header = base64.b64encode(f"admin:{ADMIN}".encode()).decode()
    calls = {"results": [call({"method": "GET", "path": "/x"}, msg=f"Basic {header}")]}
    (result,) = xnat_api_responses(calls, ADMIN)["results"]
    assert result["msg"] == "Basic ********"


def test_no_calls_and_no_admin_password():
    assert xnat_api_responses({}, "") == {"results": []}
    (result,) = xnat_api_responses(
        {"results": [call({"method": "GET", "path": "/x"}, msg="down")]}, ""
    )["results"]
    assert result["msg"] == "down"


def test_filter_module_registers_the_filter():
    assert FilterModule().filters() == {"xnat_api_responses": xnat_api_responses}
