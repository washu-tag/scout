#!/usr/bin/env python3
"""Custom Jinja2 filter for the xnat role's tasks/xnat_api.yaml.

``xnat_api_responses`` turns the registered results of the XNAT REST API calls
into results that hold no secret. Each registered result holds its loop item,
the request, whose body can carry a password, and a failed call's message, which
Ansible would print with the admin password if the message quoted the command.
"""

import base64

MASK = "********"
DEFAULT_OK = "2[0-9][0-9]"


def _basic(user, password):
    return base64.b64encode(f"{user}:{password}".encode()).decode()


def _status(stdout):
    return (stdout or "").split("\n", 1)[0]


def xnat_api_responses(calls, admin_password):
    """One result per call: method, path, label, ok, stdout and msg.

    stdout is the status line, then the response body for a request without a
    body; a request with a body gets the status line only, because XNAT may echo
    the body. msg is a failed call's message with the admin password masked, in
    plain text and in the Basic authorization header.
    """
    results = []
    for call in (calls or {}).get("results", []):
        request = call.get("item") or {}
        stdout = call.get("stdout") or ""
        msg = call.get("msg") or ""
        if admin_password:
            for secret in (admin_password, _basic("admin", admin_password)):
                msg = msg.replace(secret, MASK)
        results.append(
            {
                "method": request.get("method", ""),
                "path": request.get("path", ""),
                "label": request.get("label") or request.get("path", ""),
                "ok": request.get("ok") or DEFAULT_OK,
                "stdout": _status(stdout) if "body" in request else stdout,
                "msg": msg,
            }
        )
    return {"results": results}


class FilterModule(object):
    """Ansible filter plugin class."""

    def filters(self):
        return {"xnat_api_responses": xnat_api_responses}
