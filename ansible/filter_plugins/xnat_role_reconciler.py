#!/usr/bin/env python3
"""Custom Jinja2 filters for the xnat_role_reconciler role.

``xnat_role_reconciler_needed_repairs`` picks the repair requests for the
reconciler's XNAT account that XNAT's answers show are needed, so that a deploy
with no change sends none.

``xnat_role_reconciler_account_state`` reads whether the reconciler's XNAT
account exists and is enabled, for the remove tasks.

``xnat_role_reconciler_sso_linked`` tells whether an XNAT account's auth links
(the response to ``GET /xapi/users/authDetails/{login}/``) hold any link other
than XNAT's own password (``localdb``).

Each ``*_stdout`` argument is an XNAT REST API response as the xnat role's
tasks/xnat_api.yaml stores it: the HTTP status on the first line, then the body.
"""

import json


def _status(stdout):
    return (stdout or "").split("\n", 1)[0].strip()


def _body(stdout, kind):
    """The JSON body of a 200 response if it is of type kind, else None (unknown)."""
    if _status(stdout) != "200":
        return None
    try:
        body = json.loads((stdout or "").partition("\n")[2])
    except ValueError:
        return None
    return body if isinstance(body, kind) else None


def xnat_role_reconciler_needed_repairs(
    requests, account_stdout, roles_stdout, signin_stdout
):
    """The repair requests whose fix XNAT's answers show is needed.

    requests: the repair requests, each with `repairs`: flags, password or role
      (with `role`).
    account_stdout: the response to GET /xapi/users/{login}.
    roles_stdout: the response to GET /xapi/users/{login}/roles.
    signin_stdout: the HTTP status of one sign-in with the reconciler's
      credentials; empty when no sign-in was tried.

    An answer that cannot be read keeps the request: sending it again is safe.
    """
    account = _body(account_stdout, dict) or {}
    roles = _body(roles_stdout, list)
    needed = {
        "flags": lambda r: not (
            account.get("enabled") is True and account.get("verified") is True
        ),
        "password": lambda r: _status(signin_stdout) != "200",
        "role": lambda r: roles is None or r["role"] not in roles,
    }
    return [r for r in requests if needed[r["repairs"]](r)]


def xnat_role_reconciler_account_state(login, logins_stdout, enabled_stdout):
    """absent, disabled, enabled, or unknown when XNAT's answers do not tell.

    logins_stdout: the response to GET /xapi/users. XNAT answers an empty list
      when its query fails, so an empty list shows nothing.
    enabled_stdout: the response to GET /xapi/users/{login}/enabled, which
      decides whenever it is a boolean.
    """
    enabled = _body(enabled_stdout, bool)
    if enabled is not None:
        return "enabled" if enabled else "disabled"
    logins = _body(logins_stdout, list)
    if logins and login not in logins:
        return "absent"
    return "unknown"


def xnat_role_reconciler_sso_linked(response_stdout):
    """True when any auth-details row is not XNAT's own password.

    response_stdout: the response to the auth-details GET. Any other body raises,
      so an answer that cannot be read is never taken for an account without SSO
      links.
    """
    rows = json.loads(response_stdout.partition("\n")[2])
    if not isinstance(rows, list):
        raise ValueError("XNAT's auth details are not a JSON list")
    return any(row.get("authMethod") != "localdb" for row in rows)


class FilterModule(object):
    """Ansible filter plugin class."""

    def filters(self):
        return {
            "xnat_role_reconciler_needed_repairs": xnat_role_reconciler_needed_repairs,
            "xnat_role_reconciler_account_state": xnat_role_reconciler_account_state,
            "xnat_role_reconciler_sso_linked": xnat_role_reconciler_sso_linked,
        }
