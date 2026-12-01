#!/usr/bin/env python3
"""CI check (validate-deploy.yaml) that every copy of the Trino principal names
OPA trusts agrees with Ansible's scout_common lists, trino_view_owner_principals
and trino_impersonation_principals (ADR 0045).

Ansible builds its copies from those lists. The GitOps lane and the policy carry
literals: OPA's trino_service_principals, the realm chart's reservedUsernames
default, and the user mapping in deploy/base/trino/ro. The view owners in
deploy/base/opa's data document are checked by the step beside this one.
"""

from __future__ import annotations

import re
import sys
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[2]
COMMON = ROOT / "ansible/roles/scout_common/defaults/main.yaml"
POLICY = ROOT / "helm/scout-opa/files/main.rego"
REALM_VALUES = ROOT / "helm/keycloak-config-cli/values.yaml"
REALM_RELEASE = ROOT / "deploy/base/keycloak/realm/resources.yaml"
TRINO_RELEASE = ROOT / "deploy/base/trino/ro/resources.yaml"

SERVICE_PRINCIPALS = re.compile(r"^trino_service_principals\s*:=\s*\{([^}]*)\}", re.M)
USER_MAPPING = re.compile(
    r"http-server\.authentication\.jwt\.user-mapping\.pattern=(\S+)"
)


def user_mapping(impersonators: list[str], *, dollar: str) -> str:
    """The pattern both lanes render; `dollar` is `$$` where Flux substitutes."""
    names = "|".join(re.escape(name) for name in impersonators)
    return f"(?:service-account-(?=(?:{names}){dollar}))?(.+)"


def helm_release_values(path: Path) -> dict:
    for doc in yaml.safe_load_all(path.read_text()):
        if doc and doc.get("kind") == "HelmRelease":
            return doc["spec"].get("values") or {}
    raise SystemExit(f"{path}: no HelmRelease")


def problems() -> list[str]:
    common = yaml.safe_load(COMMON.read_text())
    owners = common["trino_view_owner_principals"]
    impersonators = common["trino_impersonation_principals"]
    out = []

    found = SERVICE_PRINCIPALS.search(POLICY.read_text())
    policy = sorted(re.findall(r'"([^"]+)"', found.group(1))) if found else None
    if policy != sorted(impersonators):
        out.append(
            f"{POLICY.relative_to(ROOT)}: trino_service_principals is {policy}, "
            f"trino_impersonation_principals is {impersonators}"
        )

    reserved = owners + impersonators
    for path, values in (
        (REALM_VALUES, yaml.safe_load(REALM_VALUES.read_text())),
        (REALM_RELEASE, helm_release_values(REALM_RELEASE)),
    ):
        if "reservedUsernames" not in values and path == REALM_RELEASE:
            continue
        got = [n.strip() for n in str(values.get("reservedUsernames", "")).split(",")]
        if sorted(filter(None, got)) != sorted(reserved):
            out.append(
                f"{path.relative_to(ROOT)}: reservedUsernames is {got}, the view "
                f"owners and impersonators are {reserved}"
            )

    config = helm_release_values(TRINO_RELEASE)["server"]["coordinatorExtraConfig"]
    mapping = USER_MAPPING.search(config)
    want = user_mapping(impersonators, dollar="$$")
    if not mapping or mapping.group(1) != want:
        out.append(
            f"{TRINO_RELEASE.relative_to(ROOT)}: user mapping is "
            f"{mapping.group(1) if mapping else None}, expected {want}"
        )
    return out


def main() -> None:
    found = problems()
    for problem in found:
        print("::error::" + problem)
    if not found:
        print("Trino principal names match scout_common in every copy")
    sys.exit(1 if found else 0)


if __name__ == "__main__":
    main()
