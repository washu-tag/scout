"""One Keycloak check, and the user lookups of a skipped mapping.

Each distinct group is read once per check, however many mappings name it. A
failed top-level read raises: the check is not completed. A failed read of one
group makes only the mappings that need it skipped. Once `expired()` answers
True, the groups not yet read count as failed reads and the users not yet
looked up as failed lookups, so one check cannot hold the worker loop; the next
check starts its lookups after the last user looked up.

With account sync, both approval groups are read after the groups the mappings
need, so a time limit that runs out leaves an approval group unread rather
than skip a mapping.
"""

from collections.abc import Callable, Iterable
from dataclasses import replace
from typing import Protocol

from .errors import BadResponse, RequestFailed, Unavailable
from .model import (
    APPROVAL_GROUPS,
    CheckResult,
    KcMember,
    LiveUser,
    MappingCheck,
    RoleMapping,
    UserFacts,
)
from .rules import counted, readable_groups, skip_reason


class KeycloakReader(Protocol):
    def top_level_groups(self) -> dict[str, str]: ...

    def members(self, group_id: str) -> dict[str, bool]: ...

    def member_rows(self, group_id: str) -> dict[str, KcMember]: ...

    def user(
        self, username: str, details: bool = False, names: bool = False
    ) -> LiveUser | None: ...

    def user_enabled(self, username: str) -> bool | None: ...


def needed_groups(
    mappings: Iterable[RoleMapping], account_sync: bool = False
) -> frozenset[str]:
    active = [m for m in mappings if not m.retire]
    groups = frozenset(m.group for m in active)
    if groups <= frozenset(APPROVAL_GROUPS) and not account_sync:
        return groups
    return groups | frozenset(APPROVAL_GROUPS)


def run_check(
    kc: KeycloakReader,
    expired: Callable[[], bool],
    mappings: tuple[RoleMapping, ...],
    linked_users: Iterable[str],
    lookup_resume: str = "",
    account_sync: bool = False,
) -> CheckResult:
    groups = kc.top_level_groups()
    members: dict[str, frozenset[str]] = {}
    disabled: set[str] = set()
    approval: dict[str, KcMember] = {}
    failures: dict[str, int] = {}
    outage: Unavailable | None = None
    mapped = needed_groups(mappings) & groups.keys()
    extra = (needed_groups(mappings, account_sync) - mapped) & groups.keys()
    for path in sorted(mapped) + sorted(extra):
        if expired():
            failures[path] = 0
            continue
        try:
            if account_sync:
                rows = kc.member_rows(groups[path])
                users = {user: row.enabled for user, row in rows.items()}
                if path in APPROVAL_GROUPS:
                    approval.update(rows)
            else:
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
    facts = UserFacts(
        members=members, disabled=frozenset(disabled), approval_members=approval
    )
    checks = tuple(_check(m, frozenset(groups), facts) for m in mappings)
    if not any(c.skip for c in checks):
        return CheckResult(checks, facts, failures)
    facts, lookup_failures, resume = _lookup(
        kc, expired, linked_users, facts, lookup_resume
    )
    return CheckResult(checks, facts, failures, lookup_failures, resume)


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
    kc: KeycloakReader,
    expired: Callable[[], bool],
    linked_users: Iterable[str],
    facts: UserFacts,
    resume: str,
) -> tuple[UserFacts, frozenset[str], str]:
    """Users that no readable list classifies, looked up one by one, so a
    skipped mapping can still remove for a disabled or deleted user. After a
    timeout or 502-504 the remaining users count as failed lookups."""
    known = frozenset().union(*facts.members.values())
    missing: set[str] = set()
    disabled: set[str] = set()
    failed: set[str] = set()
    ordered = sorted(set(linked_users) - known - facts.disabled)
    pending = [u for u in ordered if u > resume] + [u for u in ordered if u <= resume]
    stopped_at: int | None = None
    for i, user in enumerate(pending):
        if expired():
            stopped_at = i
            break
        try:
            enabled = kc.user_enabled(user)
        except (RequestFailed, BadResponse):
            failed.add(user)
            continue
        except Unavailable:
            stopped_at = i
            break
        if enabled is None:
            missing.add(user)
        elif not enabled:
            disabled.add(user)
    resume_at = ""
    if stopped_at is not None:
        failed.update(pending[stopped_at:])
        resume_at = pending[stopped_at - 1] if stopped_at else resume
    facts = replace(
        facts, missing=frozenset(missing), disabled=facts.disabled | disabled
    )
    return facts, frozenset(failed), resume_at
