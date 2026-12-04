"""One Keycloak check, and the user lookups of a skipped mapping.

Each distinct group is read once per check, however many mappings name it. A
failed top-level read raises: the check is not completed. A failed read of one
group makes only the mappings that need it skipped.
"""

from collections.abc import Iterable
from dataclasses import replace
from typing import Protocol

from .errors import BadResponse, RequestFailed, Unavailable
from .model import (
    APPROVAL_GROUPS,
    SCOUT_ADMIN,
    CheckResult,
    LiveUser,
    MappingCheck,
    RoleMapping,
    UserFacts,
)
from .rules import counted, readable_groups, skip_reason


class KeycloakReader(Protocol):
    def top_level_groups(self) -> dict[str, str]: ...

    def members(self, group_id: str) -> dict[str, bool]: ...

    def user(self, username: str) -> LiveUser | None: ...

    def user_enabled(self, username: str) -> bool | None: ...


def needed_groups(mappings: Iterable[RoleMapping]) -> frozenset[str]:
    active = [m for m in mappings if not m.retire]
    approvals = (
        (SCOUT_ADMIN,)
        if all(m.group == SCOUT_ADMIN for m in active)
        else APPROVAL_GROUPS
    )
    return frozenset(m.group for m in active) | (
        frozenset(approvals) if active else frozenset()
    )


def run_check(
    kc: KeycloakReader, mappings: tuple[RoleMapping, ...], linked_users: Iterable[str]
) -> CheckResult:
    groups = kc.top_level_groups()
    members: dict[str, frozenset[str]] = {}
    disabled: set[str] = set()
    failures: dict[str, int] = {}
    outage: Unavailable | None = None
    for path in sorted(needed_groups(mappings) & groups.keys()):
        try:
            users = kc.members(groups[path])
        except (RequestFailed, BadResponse, Unavailable) as exc:
            failures[path] = exc.status
            if isinstance(exc, Unavailable):
                outage = exc
            continue
        members[path] = frozenset(users)
        disabled |= {user for user, enabled in users.items() if not enabled}
    if outage is not None and not members:
        raise outage
    facts = UserFacts(members=members, disabled=frozenset(disabled))
    checks = tuple(_check(m, frozenset(groups), facts) for m in mappings)
    if not any(c.skip for c in checks):
        return CheckResult(checks, facts, failures)
    facts, lookup_failures = _lookup(kc, linked_users, facts)
    return CheckResult(checks, facts, failures, lookup_failures)


def _check(
    mapping: RoleMapping, existing: frozenset[str], facts: UserFacts
) -> MappingCheck:
    if mapping.retire:
        return MappingCheck(mapping, None, frozenset())
    return MappingCheck(
        mapping,
        skip_reason(mapping, existing, facts),
        counted(mapping, facts),
        readable_groups(mapping, facts),
    )


def _lookup(
    kc: KeycloakReader, linked_users: Iterable[str], facts: UserFacts
) -> tuple[UserFacts, frozenset[str]]:
    """Users that no readable list classifies, looked up one by one, so a
    skipped mapping can still remove for a disabled or deleted user. After a
    timeout or 502-504 the remaining users count as failed lookups."""
    known = frozenset().union(*facts.members.values())
    missing: set[str] = set()
    disabled: set[str] = set()
    failed: set[str] = set()
    pending = sorted(set(linked_users) - known - facts.disabled)
    for i, user in enumerate(pending):
        try:
            enabled = kc.user_enabled(user)
        except (RequestFailed, BadResponse):
            failed.add(user)
            continue
        except Unavailable:
            failed.update(pending[i:])
            break
        if enabled is None:
            missing.add(user)
        elif not enabled:
            disabled.add(user)
    facts = replace(
        facts, missing=frozenset(missing), disabled=facts.disabled | disabled
    )
    return facts, frozenset(failed)
