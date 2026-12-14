#!/usr/bin/env python3
"""Custom Jinja2 filter for the xnat role's tasks/xnat_api.yaml.

``xnat_api_responses`` turns the registered results of the XNAT REST API calls
into results that hold no secret, and ``xnat_api_failures`` lists those whose
status the request does not accept. Each registered result holds its loop item,
the request, whose body can carry a password, and a failed call's message, which
Ansible would print with the admin password and the request body if the message
quoted the command.
"""

import base64
import re

MASK = "********"
DEFAULT_OK = "2[0-9][0-9]"
BODY = re.compile(r"echo \S+ \| base64 -d")


def _basic(user, password):
    return base64.b64encode(f"{user}:{password}".encode()).decode()


def _status(stdout):
    return (stdout or "").split("\n", 1)[0]


def xnat_api_responses(calls, admin_password):
    """One result per call: method, path, label, ok, stdout and msg.

    stdout is the status line, then the response body. A request with a body gets
    the status line only, because XNAT may echo a body that holds a password,
    unless the request sets show_response. msg is a failed call's message with
    the admin password masked, in plain text and in the Basic authorization
    header, and with the base64 request body masked.
    """
    results = []
    for call in (calls or {}).get("results", []):
        request = call.get("item") or {}
        stdout = call.get("stdout") or ""
        msg = BODY.sub(f"echo {MASK} | base64 -d", call.get("msg") or "")
        if admin_password:
            for secret in (admin_password, _basic("admin", admin_password)):
                msg = msg.replace(secret, MASK)
        results.append(
            {
                "method": request.get("method", ""),
                "path": request.get("path", ""),
                "label": request.get("label") or request.get("path", ""),
                "ok": request.get("ok") or DEFAULT_OK,
                "stdout": (
                    _status(stdout)
                    if "body" in request and not request.get("show_response")
                    else stdout
                ),
                "msg": msg,
            }
        )
    return {"results": results}


def xnat_api_failures(responses):
    """One line per result whose status does not match its ok regex in full,
    led by the request's label when it has one."""
    return [
        ("" if r["label"] == r["path"] else f"{r['label']}: ")
        + f"{r['method']} {r['path']} failed: {r['stdout'] or r['msg']}"
        for r in responses["results"]
        if not re.match(f"(?:{r['ok']})$", _status(r["stdout"]))
    ]


class FilterModule(object):
    """Ansible filter plugin class."""

    def filters(self):
        return {
            "xnat_api_responses": xnat_api_responses,
            "xnat_api_failures": xnat_api_failures,
        }
