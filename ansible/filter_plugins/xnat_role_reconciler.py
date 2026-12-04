#!/usr/bin/env python3
"""Custom Jinja2 filters for the xnat_role_reconciler role.

``xnat_role_reconciler_account_changed`` decides whether a deploy restarts the
reconciler: a reconciler that XNAT refused stops sending requests until its
password file changes or it restarts, so a deploy that created or repaired
its XNAT account restarts it.

``xnat_role_reconciler_sso_linked`` tells whether an XNAT account's auth links
(the response to ``GET /xapi/users/authDetails/{login}/``) hold any link other
than XNAT's own password (``localdb``).
"""

import json

REQUIRED_ROLES = ("Administrator", "non_expiring")


def _status(stdout):
    return (stdout or "").split("\n", 1)[0].strip()


def xnat_role_reconciler_account_changed(
    account_existed, signin_probe_stdout, enable_response_stdout, roles_before
):
    """True when the deploy created or changed the reconciler's XNAT account.

    account_existed: the login was in XNAT's login list before the deploy.
    signin_probe_stdout: the HTTP status of one sign-in with the reconciler's
      credentials; empty when no probe ran.
    enable_response_stdout: the response to the "enabled and verified" PUT, status
      on the first line; XNAT answers 304 when neither flag changed, 200 when one did.
    roles_before: the account's XNAT site roles read before the repair.
    """
    return (
        not account_existed
        or _status(signin_probe_stdout) != "200"
        or _status(enable_response_stdout) == "200"
        or any(role not in (roles_before or []) for role in REQUIRED_ROLES)
    )


def xnat_role_reconciler_sso_linked(response_stdout):
    """True when any auth-details row is not XNAT's own password.

    response_stdout: the response to the auth-details GET, status on the first
      line, then the JSON list of rows. Any other body raises, so an answer that
      cannot be read is never taken for an account without SSO links.
    """
    rows = json.loads(response_stdout.partition("\n")[2])
    if not isinstance(rows, list):
        raise ValueError("XNAT's auth details are not a JSON list")
    return any(row.get("authMethod") != "localdb" for row in rows)


class FilterModule(object):
    """Ansible filter plugin class."""

    def filters(self):
        return {
            "xnat_role_reconciler_account_changed": xnat_role_reconciler_account_changed,
            "xnat_role_reconciler_sso_linked": xnat_role_reconciler_sso_linked,
        }
