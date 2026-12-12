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
  realm-management view-users;
- the realm role legacy-xnat exists only when on, goes to exactly the groups in
  legacyXnatGroups (scout-admin by default, plus ci/legacy-xnat-groups-values.yaml),
  and is mapped only into its own client scope, which the launchpad links by default,
  and xnat-audience. Keycloak applies a client scope that has role mappings only to
  users holding one of them, so a role mapped into `roles` strips every other user's
  roles from their tokens.
"""

import json
import subprocess
import sys
from pathlib import Path

import yaml

CHART = Path("helm/keycloak-config-cli")
CASES = ("off-string", "off-bool", "on-string", "on-bool")
LEGACY = "legacy-xnat"
LEGACY_SCOPE = [
    {"clientScope": LEGACY, "roles": [LEGACY]},
    {"clientScope": "xnat-audience", "roles": [LEGACY]},
]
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


def realm(case: str, values: Path | None = None) -> dict:
    values = values or CHART / "ci" / f"xnat-{case}-values.yaml"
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


def legacy_holders(realm: dict) -> set[str]:
    return {
        g["name"]
        for g in realm.get("groups", [])
        if LEGACY in (g.get("realmRoles") or [])
    }


def legacy_problems(realms: dict[str, dict], groups: dict) -> list[str]:
    found = []
    for case, holders in (("off-string", set()), ("on-string", {"scout-admin"})):
        declared = LEGACY in [r["name"] for r in realms[case]["roles"]["realm"]]
        if declared != bool(holders) or legacy_holders(realms[case]) != holders:
            found.append(f"{case}: {LEGACY} must go to exactly {sorted(holders)}")
    if realms["on-string"].get("scopeMappings") != LEGACY_SCOPE:
        found.append(
            f"enableXnat on must map {LEGACY} into its own scope and xnat-audience only"
        )
    if "scopeMappings" in realms["off-string"]:
        found.append("enableXnat off must not render scopeMappings")
    for case in ("off-string", "on-string"):
        clients = realms[case]["clients"]
        launchpad = next(c for c in clients if c["clientId"] == "launchpad")
        if (LEGACY in launchpad.get("defaultClientScopes", [])) != (
            case == "on-string"
        ):
            found.append(
                f"{case}: the launchpad must link the {LEGACY} scope only when on"
            )
    if legacy_holders(groups) != {"scout-admin", "data-manager"}:
        found.append(
            f"legacyXnatGroups: {LEGACY} went to {sorted(legacy_holders(groups))}"
        )
    return found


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
        realms = {case: realm(case) for case in CASES}
        groups = realm("groups", CHART / "ci" / "legacy-xnat-groups-values.yaml")
        found = problems(realms) + legacy_problems(realms, groups)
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
