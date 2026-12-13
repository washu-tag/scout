"""Values passed between the modules. All immutable."""

from collections.abc import Mapping
from dataclasses import dataclass, field
from enum import StrEnum

SCOUT_USER = "/scout-user"
SCOUT_ADMIN = "/scout-admin"
# Must equal approved_groups in policy/trino/main.rego, Scout's other approval check.
APPROVAL_GROUPS = (SCOUT_USER, SCOUT_ADMIN)
# The single-segment GET routes of XNAT's user REST API: XNAT answers
# GET /xapi/users/<one of these>/ from another endpoint than the account's.
XNAT_USER_PATHS = frozenset(
    {
        "profiles",
        "profile",
        "authProviders",
        "current",
        "active",
        "rolemap",
        "roles",
        "projects",
        "username",
    }
)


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


class AccountSyncMode(StrEnum):
    OFF = "off"
    DRY_RUN = "dry_run"
    LIVE = "live"


class AccountAction(StrEnum):
    DISABLE = "disable"
    ENABLE = "enable"
    CREATE = "create"


class BlockReason(StrEnum):
    NO_PROFILE = "no_profile"
    # Fails VALID_LOGIN, or a fixed-path login.
    INVALID_LOGIN = "invalid_login"
    PROTECTED_LOGIN = "protected_login"
    # Unreadable, unlinked, or linked to another Keycloak user.
    LOGIN_TAKEN = "login_taken"
    # A create call answered 4xx other than 409.
    CREATE_REJECTED = "create_rejected"
    REUSE_GUARD = "reuse_guard"
    REPEATED_FAILURE = "repeated_failure"


class Outcome(StrEnum):
    APPLIED = "applied"
    DROPPED = "dropped"
    FAILED = "failed"
    NOT_CONFIRMED = "not_confirmed"
    # XNAT accepted the write, but the read that confirms it failed.
    SENT = "sent"
    # Account sync only: the item found a block.
    BLOCKED = "blocked"


@dataclass(frozen=True)
class RoleMapping:
    group: str
    role: str
    dry_run: bool = False
    retire: bool = False


@dataclass(frozen=True, slots=True)
class KcMember:
    """One approval-group member. `created` is None unless Keycloak sent an
    integer. `digest` is `account_rules.profile_digest` of the names and
    email, "" when `complete` is False; the values themselves are not kept."""

    enabled: bool
    created: int | None
    complete: bool
    digest: str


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
    # Every member of either approval group by username; account sync only.
    approval_members: Mapping[str, KcMember] = field(default_factory=dict)


@dataclass(frozen=True)
class LiveUser:
    """A live read of one Keycloak user. `created` is Keycloak's
    createdTimestamp in epoch milliseconds; names and email are read only for
    a create call, None when not read, and kept out of `repr`."""

    enabled: bool
    paths: frozenset[str]
    created: int | None = None
    first_name: str | None = field(default=None, repr=False)
    last_name: str | None = field(default=None, repr=False)
    email: str | None = field(default=None, repr=False)


@dataclass(frozen=True, slots=True)
class AuthRows:
    keycloak_users: frozenset[str]
    # XNAT returned at least one auth row of any method.
    any_row: bool


@dataclass(frozen=True, slots=True)
class AccountFlags:
    enabled: bool
    verified: bool
    # Epoch milliseconds; None when XNAT left it out or sent another format.
    last_modified: int | None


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


@dataclass(frozen=True, slots=True)
class AccountChange:
    """`login` is the account's XNAT login, for a create call the derived one;
    `user` is the Keycloak username of a create call. `users` names the linked
    usernames: every one for a disable, the approved ones for an enable."""

    action: AccountAction
    login: str
    user: str = ""
    users: frozenset[str] = frozenset()

    @property
    def subject(self) -> str:
        """The Keycloak username of a create call, else the XNAT login."""
        return self.user if self.action is AccountAction.CREATE else self.login


@dataclass(frozen=True, slots=True)
class Blocked:
    """CREATE: found before or by a create call; ENABLE: an existing account.
    `key` is the retry key the block was found under."""

    action: AccountAction
    reason: BlockReason
    key: tuple


@dataclass(frozen=True, slots=True)
class AccountPlan:
    """Blocks are keyed by (Keycloak username, XNAT login). `evaluated` is
    False when the inputs were not all known, so nothing was planned."""

    disables: tuple[AccountChange, ...] = ()
    enables: tuple[AccountChange, ...] = ()
    creates: tuple[AccountChange, ...] = ()
    blocked: Mapping[tuple[str, str], Blocked] = field(default_factory=dict)
    evaluated: bool = False
