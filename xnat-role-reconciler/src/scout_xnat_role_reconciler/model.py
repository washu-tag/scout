"""Values passed between the modules. All immutable."""

from collections.abc import Mapping
from dataclasses import dataclass, field
from enum import StrEnum

SCOUT_USER = "/scout-user"
SCOUT_ADMIN = "/scout-admin"
# Must equal approved_groups in policy/trino/main.rego, Scout's other approval check.
APPROVAL_GROUPS = (SCOUT_USER, SCOUT_ADMIN)


class SkipReason(StrEnum):
    GROUP_MISSING = "group_missing"
    GROUP_READ_FAILED = "group_read_failed"
    APPROVAL_GROUP_UNAVAILABLE = "approval_group_unavailable"
    ROLE_UNDEFINED = "role_undefined"


class RemovalReason(StrEnum):
    USER_MISSING = "user_missing"
    USER_DISABLED = "user_disabled"
    NOT_MEMBER = "not_member"
    NOT_APPROVED = "not_approved"
    RETIRED = "retired"


class PendingReason(StrEnum):
    NO_ACCOUNT = "no_account"
    LOGIN_TAKEN = "login_taken"
    INVALID_LOGIN = "invalid_login"


class Action(StrEnum):
    GRANT = "grant"
    REMOVE = "remove"


class AccountKind(StrEnum):
    """How the reconciler treats an XNAT account.

    PROTECTED: never changed (admin, the reconciler's own account, and the
    accounts the site settings primaryAdminUsername and receivedFileUser name).
    MANAGED: linked to a Keycloak user; the only kind the reconciler changes.
    LOCAL: no Keycloak link; reported, never changed.
    UNKNOWN: the account's links are not read yet, so nothing is decided.
    """

    PROTECTED = "protected"
    LOCAL = "local"
    MANAGED = "managed"
    UNKNOWN = "unknown"


class Outcome(StrEnum):
    APPLIED = "applied"
    DROPPED = "dropped"
    FAILED = "failed"
    NOT_CONFIRMED = "not_confirmed"
    # XNAT accepted the write, but the read that confirms it failed.
    SENT = "sent"


@dataclass(frozen=True)
class RoleMapping:
    group: str
    role: str
    dry_run: bool = False
    retire: bool = False


@dataclass(frozen=True)
class UserFacts:
    """What one Keycloak check knows about users.

    `members` holds the direct members of every readable group, by path; a path
    that is absent was missing or unreadable. `disabled` and `missing` hold
    usernames seen disabled, or known not to exist. `unknown` holds the usernames
    of an account's auth links that were not looked up: nothing is known of them.
    """

    members: Mapping[str, frozenset[str]] = field(default_factory=dict)
    disabled: frozenset[str] = frozenset()
    missing: frozenset[str] = frozenset()
    unknown: frozenset[str] = frozenset()


@dataclass(frozen=True)
class LiveUser:
    enabled: bool
    paths: frozenset[str]


@dataclass(frozen=True)
class MappingCheck:
    """One mapping's result of a Keycloak check.

    `readable` names the groups this mapping depends on that the check could
    read; a live read may only use a removal reason those groups support.
    """

    mapping: RoleMapping
    skip: SkipReason | None
    counted: frozenset[str]
    readable: frozenset[str] = frozenset()


@dataclass(frozen=True)
class CheckResult:
    """One completed Keycloak check. `read_failures` maps an unreadable group
    path to its status; `lookup_failures` names users a lookup could not read."""

    checks: tuple[MappingCheck, ...]
    facts: UserFacts
    read_failures: Mapping[str, int] = field(default_factory=dict)
    lookup_failures: frozenset[str] = frozenset()
    # The last user looked up before the lookups stopped; empty when all were.
    lookup_resume: str = ""


@dataclass(frozen=True)
class Change:
    action: Action
    login: str
    mapping: RoleMapping
    reason: RemovalReason | None = None

    @property
    def role(self) -> str:
        return self.mapping.role


@dataclass(frozen=True)
class MappingPlan:
    removals: tuple[Change, ...] = ()
    grants: tuple[Change, ...] = ()
    pending: Mapping[str, PendingReason] = field(default_factory=dict)
    local_holders: frozenset[str] = frozenset()
    managed_holders: int = 0
