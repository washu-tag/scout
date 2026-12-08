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

from xnat_api import FilterModule, xnat_api_failures, xnat_api_responses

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


def test_keeps_the_reply_of_a_request_with_a_body_that_holds_no_secret():
    request = {
        "method": "POST",
        "path": "/xapi/dicomscp",
        "body": {"aeTitle": "XNAT", "port": 8104},
        "show_response": True,
    }
    calls = {"results": [call(request, stdout="400\nport 8104 is in use")]}
    (result,) = xnat_api_responses(calls, ADMIN)["results"]
    assert result["stdout"] == "400\nport 8104 is in use"
    assert "show_response" not in result
    assert "aeTitle" not in repr(result)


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


def test_masks_the_request_body_in_a_failed_call_message():
    body = base64.b64encode(b'{"password": "body-secret"}').decode()
    calls = {
        "results": [
            call(
                {"method": "PUT", "path": "/x", "body": {"password": "body-secret"}},
                msg=f'Failed: sh -c "echo {body} | base64 -d > /tmp/xnat-api.json"',
            )
        ]
    }
    (result,) = xnat_api_responses(calls, ADMIN)["results"]
    assert (
        result["msg"]
        == 'Failed: sh -c "echo ******** | base64 -d > /tmp/xnat-api.json"'
    )


def test_no_calls_and_no_admin_password():
    assert xnat_api_responses({}, "") == {"results": []}
    (result,) = xnat_api_responses(
        {"results": [call({"method": "GET", "path": "/x"}, msg="down")]}, ""
    )["results"]
    assert result["msg"] == "down"
    (result,) = xnat_api_responses(
        {
            "results": [
                call({"method": "GET", "path": "/x"}, msg="echo e30= | base64 -d")
            ]
        },
        "",
    )["results"]
    assert result["msg"] == "echo ******** | base64 -d"


def result(stdout, ok="2[0-9][0-9]", msg="", label="/x"):
    return {
        "method": "PUT",
        "path": "/x",
        "label": label,
        "ok": ok,
        "stdout": stdout,
        "msg": msg,
    }


def test_failures_list_only_the_refused_responses():
    responses = {
        "results": [
            result('200\n["admin"]'),
            result("304", ok="(2[0-9][0-9]|304)"),
            result("400\nport 8104 is in use"),
            result("", msg="pod not found"),
        ]
    }
    assert xnat_api_failures(responses) == [
        "PUT /x failed: 400\nport 8104 is in use",
        "PUT /x failed: pod not found",
    ]


def test_failure_names_the_label():
    assert xnat_api_failures({"results": [result("409", label="grant X")]}) == [
        "grant X: PUT /x failed: 409"
    ]


def test_failures_match_the_whole_status():
    assert xnat_api_failures({"results": [result("3040", ok="304")]}) == [
        "PUT /x failed: 3040"
    ]
    assert xnat_api_failures({"results": [result("200", ok="2[0-9][0-9]|304")]}) == []


def test_filter_module_registers_the_filters():
    assert FilterModule().filters() == {
        "xnat_api_responses": xnat_api_responses,
        "xnat_api_failures": xnat_api_failures,
    }
