#!/usr/bin/env python3
"""Check what the enableXnat setting adds to Scout's Keycloak realm.

Renders helm/keycloak-config-cli with the four ci/xnat-*-values.yaml cases (on and
off, each as a string and as a boolean) and requires that:
- the string and boolean forms of each setting render the same realm;
- off renders none of XNAT_CLIENTS, and on adds exactly XNAT_CLIENTS;
- the groups scout-admin and scout-user hold the xnat client role xnat-access
  when on and no xnat client role when off;
- the XNAT role reconciler's Keycloak client is confidential with only a service
  account, and both that account and the client's token scope hold only
  realm-management view-users.
"""

import json
import subprocess
import sys
from pathlib import Path

import yaml

CHART = Path("helm/keycloak-config-cli")
CASES = ("off-string", "off-bool", "on-string", "on-bool")
XNAT_CLIENTS = {"xnat", "xnat-tools", "xnat_role_reconciler_svc"}
RECONCILER = "xnat_role_reconciler_svc"
VIEW_USERS = ["view-users"]
XNAT_ACCESS_GROUPS = ("scout-admin", "scout-user")
RECONCILER_CLIENT = {
    "publicClient": False,
    "serviceAccountsEnabled": True,
    "standardFlowEnabled": False,
    "directAccessGrantsEnabled": False,
    "fullScopeAllowed": False,
}


def realm(case: str) -> dict:
    values = CHART / "ci" / f"xnat-{case}-values.yaml"
    out = subprocess.run(
        ["helm", "template", "t", str(CHART), "-f", str(values)],
        check=True,
        capture_output=True,
        text=True,
    ).stdout
    for doc in yaml.safe_load_all(out):
        if isinstance(doc, dict) and "scout-realm.json" in (doc.get("data") or {}):
            return json.loads(doc["data"]["scout-realm.json"])
    raise ValueError(f"{case}: no ConfigMap holds scout-realm.json")


def client_ids(realm: dict) -> list[str]:
    return [client["clientId"] for client in realm.get("clients", [])]


def xnat_group_roles(realm: dict, group: str) -> list[str] | None:
    found = [g for g in realm.get("groups", []) if g.get("name") == group]
    return (found[0].get("clientRoles") or {}).get("xnat") if found else None


def problems(realms: dict[str, dict]) -> list[str]:
    found = []
    for setting in ("off", "on"):
        if realms[f"{setting}-string"] != realms[f"{setting}-bool"]:
            found.append(f"enableXnat {setting}: string and boolean differ")
    xnat = realms["on-string"]
    off, on = client_ids(realms["off-string"]), client_ids(xnat)
    for setting, ids in (("off", off), ("on", on)):
        if len(ids) != len(set(ids)):
            found.append(f"enableXnat {setting}: a clientId appears twice")
    if set(off) & XNAT_CLIENTS:
        found.append(f"enableXnat off renders {sorted(set(off) & XNAT_CLIENTS)}")
    added = set(on) - set(off)
    if added != XNAT_CLIENTS or not set(off) <= set(on):
        found.append(f"enableXnat on adds {sorted(added)}, not {sorted(XNAT_CLIENTS)}")
    for group in XNAT_ACCESS_GROUPS:
        if xnat_group_roles(realms["off-string"], group) is not None:
            found.append(f"enableXnat off gives {group} an xnat client role")
        if xnat_group_roles(xnat, group) != ["xnat-access"]:
            found.append(f"enableXnat on must give {group} only xnat-access")
    client = next((c for c in xnat["clients"] if c["clientId"] == RECONCILER), {})
    wrong = {
        k: client.get(k) for k, v in RECONCILER_CLIENT.items() if client.get(k) is not v
    }
    if wrong:
        found.append(f"{RECONCILER} settings differ: {wrong}")
    accounts = [
        u for u in xnat["users"] if u.get("serviceAccountClientId") == RECONCILER
    ]
    account = accounts[0] if len(accounts) == 1 else {}
    extra = account.get("realmRoles") or account.get("groups")
    if account.get("clientRoles") != {"realm-management": VIEW_USERS} or extra:
        found.append(f"{RECONCILER}'s service account must hold only {VIEW_USERS}")
    scope = xnat.get("clientScopeMappings", {}).get("realm-management", [])
    if [m.get("roles") for m in scope if m.get("client") == RECONCILER] != [VIEW_USERS]:
        found.append(f"{RECONCILER}'s token scope must hold only {VIEW_USERS}")
    return found


def main() -> int:
    try:
        found = problems({case: realm(case) for case in CASES})
    except subprocess.CalledProcessError:
        found = ["helm template failed; the chart render step shows the error"]
    except ValueError as exc:
        found = [str(exc)]
    for problem in found:
        print(f"::error::{problem}")
    print(f"  {'FAIL' if found else 'ok  '} what enableXnat adds to the realm")
    return 1 if found else 0


if __name__ == "__main__":
    sys.exit(main())
