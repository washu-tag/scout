"""Every decision of the reconciler as a pure function.

The worker orders I/O around these; nothing here reads the network or a clock.
"""

import re
from collections.abc import Iterable, Mapping, Set
from typing import Protocol

from .model import (
    APPROVAL_GROUPS,
    AccountFlags,
    AccountKind,
    Action,
    Change,
    LiveUser,
    MappingCheck,
    MappingPlan,
    PendingReason,
    RemovalReason,
    RoleMapping,
    SkipReason,
    UserFacts,
)

VALID_LOGIN = re.compile(r"[a-zA-Z][a-zA-Z0-9_\-'.]{0,63}")
INVALID_LOGIN_CHAR = re.compile(r"[^a-zA-Z0-9_\-'.]")
ADMINISTRATOR = "Administrator"
BUILTIN_PROTECTED = "admin"


class CopyView(Protocol):
    holders: Mapping[str, frozenset[str]]
    links: Mapping[str, frozenset[str]]
    logins: frozenset[str]
    unreadable: Set[str]
    link_retry: Set[str]
    links_failed: Set[str]
    full_read_done: bool

    def logins_naming(self, user: str) -> frozenset[str]: ...

    def known_flags(self, login: str) -> AccountFlags | None: ...

    def unread(self, logins: frozenset[str]) -> frozenset[str]: ...


def derived_login(username: str) -> str:
    return INVALID_LOGIN_CHAR.sub("_", username)


def is_valid_login(login: str) -> bool:
    return VALID_LOGIN.fullmatch(login) is not None


def protected_logins(settings: Iterable[str], own: str) -> frozenset[str]:
    return frozenset(
        name.strip().casefold() for name in (BUILTIN_PROTECTED, own, *settings)
    )


def approved(user: str, facts: UserFacts) -> bool | None:
    known = [facts.members[g] for g in APPROVAL_GROUPS if g in facts.members]
    if any(user in members for members in known):
        return True
    return False if len(known) == len(APPROVAL_GROUPS) else None


def excluded(user: str, mapping: RoleMapping, facts: UserFacts) -> RemovalReason | None:
    """The removal reason for `user` that `facts` can prove, or None."""
    if user in facts.missing:
        return RemovalReason.USER_MISSING
    if user in facts.disabled:
        return RemovalReason.USER_DISABLED
    group = facts.members.get(mapping.group)
    if group is not None and user not in group:
        return RemovalReason.NOT_MEMBER
    if approved(user, facts) is False:
        return RemovalReason.NOT_APPROVED
    return None


def is_counted(user: str, mapping: RoleMapping, facts: UserFacts) -> bool:
    return (
        user in facts.members.get(mapping.group, ())
        and excluded(user, mapping, facts) is None
        and approved(user, facts) is True
    )


def counted(mapping: RoleMapping, facts: UserFacts) -> frozenset[str]:
    members = facts.members.get(mapping.group, frozenset())
    return frozenset(u for u in members if is_counted(u, mapping, facts))


def skip_reason(
    mapping: RoleMapping, existing: frozenset[str], facts: UserFacts
) -> SkipReason | None:
    if mapping.group not in existing:
        return SkipReason.GROUP_MISSING
    if mapping.group not in facts.members:
        return SkipReason.GROUP_READ_FAILED
    needed = (mapping.group,) if mapping.group in APPROVAL_GROUPS else APPROVAL_GROUPS
    if any(group not in facts.members for group in needed):
        return SkipReason.APPROVAL_GROUP_UNAVAILABLE
    return None


def readable_groups(mapping: RoleMapping, facts: UserFacts) -> frozenset[str]:
    return frozenset(g for g in (mapping.group, *APPROVAL_GROUPS) if g in facts.members)


def account_kind(
    login: str, links: frozenset[str] | None, protected: frozenset[str]
) -> AccountKind:
    if login.strip().casefold() in protected:
        return AccountKind.PROTECTED
    if links is None:
        return AccountKind.UNKNOWN
    return AccountKind.MANAGED if links else AccountKind.LOCAL


def belongs(links: frozenset[str], counted_users: frozenset[str]) -> bool:
    return bool(links) and links <= counted_users


def removal_reason(
    links: frozenset[str], mapping: RoleMapping, facts: UserFacts
) -> RemovalReason | None:
    if mapping.retire:
        return RemovalReason.RETIRED
    for user in sorted(links):
        reason = excluded(user, mapping, facts)
        if reason is not None:
            return reason
    return None


def pending_reason(user: str, copy: CopyView) -> PendingReason:
    """Why no Keycloak auth link names `user`; an account whose auth links
    are unread counts as no account yet."""
    login = derived_login(user)
    if not is_valid_login(login):
        return PendingReason.INVALID_LOGIN
    if login not in copy.links:
        return PendingReason.NO_ACCOUNT
    return PendingReason.LOGIN_TAKEN


def plan_mapping(
    check: MappingCheck, facts: UserFacts, copy: CopyView, protected: frozenset[str]
) -> MappingPlan:
    mapping = check.mapping
    holders = copy.holders.get(mapping.role)
    if holders is None:
        return MappingPlan()
    removals: list[Change] = []
    local: set[str] = set()
    managed = 0
    for login in sorted(holders):
        links = copy.links.get(login)
        kind = account_kind(login, links, protected)
        if kind is AccountKind.LOCAL:
            local.add(login)
        elif kind is AccountKind.MANAGED:
            managed += 1
            reason = removal_reason(links, mapping, facts)
            if reason is not None:
                removals.append(Change(Action.REMOVE, login, mapping, reason))
    grant_logins: set[str] = set()
    pending: dict[str, PendingReason] = {}
    report_pending = copy.full_read_done and not copy.unread(holders)
    if check.skip is None and not mapping.retire:
        for user in sorted(check.counted):
            logins = copy.logins_naming(user)
            for login in logins - holders:
                links = copy.links[login]
                if account_kind(
                    login, links, protected
                ) is AccountKind.MANAGED and belongs(links, check.counted):
                    grant_logins.add(login)
            if not logins and report_pending:
                pending[user] = pending_reason(user, copy)
    return MappingPlan(
        removals=tuple(removals),
        grants=tuple(
            Change(Action.GRANT, login, mapping) for login in sorted(grant_logins)
        ),
        pending=pending,
        local_holders=frozenset(local) if copy.full_read_done else frozenset(),
        managed_holders=managed,
    )


def live_facts(
    links: frozenset[str],
    users: Mapping[str, LiveUser | None],
    groups: frozenset[str],
) -> UserFacts:
    present = {u: lu for u, lu in users.items() if lu is not None}
    return UserFacts(
        members={
            g: frozenset(u for u, lu in present.items() if g in lu.paths)
            for g in groups
        },
        disabled=frozenset(u for u, lu in present.items() if not lu.enabled),
        missing=frozenset(u for u, lu in users.items() if lu is None),
        unknown=links.difference(users),
    )


def live_removal_reason(
    change: Change,
    links: frozenset[str],
    roles: frozenset[str],
    facts: UserFacts,
    protected: frozenset[str],
) -> RemovalReason | None:
    if account_kind(change.login, links, protected) is not AccountKind.MANAGED:
        return None
    if change.role not in roles:
        return None
    if facts.unknown and not change.mapping.retire:
        return None
    return removal_reason(links, change.mapping, facts)


def live_grant_ok(
    change: Change,
    links: frozenset[str],
    roles: frozenset[str],
    facts: UserFacts,
    protected: frozenset[str],
) -> bool:
    return (
        account_kind(change.login, links, protected) is AccountKind.MANAGED
        and change.role not in roles
        and all(is_counted(user, change.mapping, facts) for user in links)
    )


def effective_dry_run(global_dry_run: bool, mapping: RoleMapping) -> bool:
    return global_dry_run or mapping.dry_run


def changes_allowed(protected_settings: frozenset[str] | None) -> bool:
    return protected_settings is not None


def is_complete_login_list(logins: frozenset[str], own: str) -> bool:
    return own in logins


def is_complete_holder_list(role: str, holders: frozenset[str], own: str) -> bool:
    return role != ADMINISTRATOR or own in holders
