from __future__ import annotations

from scout_xnat_role_reconciler.model import (
    SCOUT_ADMIN,
    SCOUT_USER,
    Change,
    MappingCheck,
    RoleMapping,
    UserFacts,
)
from scout_xnat_role_reconciler.state import InMemoryCopy

ADMIN = RoleMapping(SCOUT_ADMIN, "Administrator")
FORMS = RoleMapping("/form-manager", "CustomFormManager")


# --- builders -----------------------------------------------------------


def mapping(
    group: str = SCOUT_ADMIN, role: str = "Administrator", **flags: bool
) -> RoleMapping:
    return RoleMapping(group, role, **flags)


def facts(
    members: dict[str, set[str]] | None = None, disabled=(), missing=()
) -> UserFacts:
    return UserFacts(
        members={path: frozenset(users) for path, users in (members or {}).items()},
        disabled=frozenset(disabled),
        missing=frozenset(missing),
    )


def check(m: RoleMapping = ADMIN, skip=None, counted=(), readable=None) -> MappingCheck:
    groups = readable if readable is not None else {m.group, SCOUT_USER, SCOUT_ADMIN}
    return MappingCheck(m, skip, frozenset(counted), frozenset(groups))


def copy_with(
    holders=None, links=None, logins=(), unreadable=(), done=True, protected=None
) -> InMemoryCopy:
    copy = InMemoryCopy()
    for role, logins_of_role in (holders or {}).items():
        copy.set_holders(role, frozenset(logins_of_role))
    for login, users in (links or {}).items():
        copy.set_links(login, frozenset(users))
    copy.logins |= frozenset(logins)
    for login in unreadable:
        copy.mark_unreadable(login)
    copy.full_read_done = done
    copy.protected_settings = protected
    return copy


def remove(login: str, m: RoleMapping = ADMIN, reason=None) -> Change:
    from scout_xnat_role_reconciler.model import Action

    return Change(Action.REMOVE, login, m, reason)


def grant(login: str, m: RoleMapping = ADMIN) -> Change:
    from scout_xnat_role_reconciler.model import Action

    return Change(Action.GRANT, login, m)
