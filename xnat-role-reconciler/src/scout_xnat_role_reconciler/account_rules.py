"""Account sync's decisions (ADR 0049) as pure functions.

Nothing here reads the network or a clock. A profile digest is keyed by a
random value made at import, so it compares only within one process and cannot
be matched against a list of names.
"""

import hashlib
import hmac
import secrets
from collections.abc import Iterable, Mapping
from enum import StrEnum

from .model import (
    APPROVAL_GROUPS,
    XNAT_USER_PATHS,
    AccountAction,
    AccountChange,
    AccountFlags,
    AccountKind,
    AccountPlan,
    AccountSyncMode,
    AuthRows,
    Blocked,
    BlockReason,
    LiveUser,
    UserFacts,
)
from .rules import (
    CopyView,
    account_kind,
    approved,
    derived_login,
    is_valid_login,
    live_facts,
)

_DIGEST_KEY = secrets.token_bytes(32)


class EnableVerdict(StrEnum):
    ENABLE = "enable"
    VERIFY_ONLY = "verify_only"
    NOTHING = "nothing"
    GUARD_BLOCKS = "guard_blocks"
    NOT_APPROVED = "not_approved"


class CreateVerdict(StrEnum):
    """A block is returned as a BlockReason instead. PROFILE_UNREAD: the live
    read left names or email unread, so neither a create nor a block."""

    CREATE = "create"
    ALREADY_LINKED = "already_linked"
    NOT_APPROVED = "not_approved"
    PROFILE_UNREAD = "profile_unread"


def mode(switch: bool, own_dry_run: bool, global_dry_run: bool) -> AccountSyncMode:
    if not switch:
        return AccountSyncMode.OFF
    if own_dry_run or global_dry_run:
        return AccountSyncMode.DRY_RUN
    return AccountSyncMode.LIVE


def is_approved(user: str, facts: UserFacts) -> bool:
    """An enabled approved Scout user."""
    return approved(user, facts) is True and user not in facts.disabled


def live_approved(user: str, users: Mapping[str, LiveUser | None]) -> bool:
    facts = live_facts(frozenset(users), users, frozenset(APPROVAL_GROUPS))
    return is_approved(user, facts)


def profile_digest(first: object, last: object, email: object) -> tuple[bool, str]:
    """Whether first name, last name and email are all non-blank text, and a
    keyed digest of the three as sent; (False, "") otherwise."""
    values = (first, last, email)
    if not all(isinstance(v, str) and v.strip() for v in values):
        return False, ""
    message = "\0".join(values).encode("utf-8", "surrogatepass")
    return True, hmac.new(_DIGEST_KEY, message, hashlib.sha256).hexdigest()


def readable_login(login: str) -> bool:
    return login not in XNAT_USER_PATHS


def guard_passes(created: Iterable[int | None], last_modified: int | None) -> bool:
    """The reuse guard: a user was created before the account's last change.
    An unknown time cannot show "created before"."""
    return last_modified is not None and any(
        c is not None and c < last_modified for c in created
    )


def _is_protected(login: str, protected: frozenset[str]) -> bool:
    return account_kind(login, None, protected) is AccountKind.PROTECTED


def _login_block(login: str, protected: frozenset[str]) -> BlockReason | None:
    """Why no account may be created at `login`, from the login alone."""
    if not is_valid_login(login) or not readable_login(login):
        return BlockReason.INVALID_LOGIN
    if _is_protected(login, protected):
        return BlockReason.PROTECTED_LOGIN
    return None


def retry_key(
    action: AccountAction,
    user: str,
    login: str,
    facts: UserFacts,
    copy: CopyView,
    protected: frozenset[str],
    refreshes: int,
) -> tuple:
    """The inputs whose change could unblock a block; a block is evaluated
    again once its key differs. ENABLE ignores `user`: a change of any
    linked user retries every block on the account."""
    members = facts.approval_members
    if action is AccountAction.CREATE:
        m = members.get(user)
        return (
            m.digest if m else None,
            m.created if m else None,
            m.enabled if m else None,
            copy.links.get(login),
            login in copy.unreadable,
            login in copy.link_retry,
            _is_protected(login, protected),
            refreshes,
        )
    linked = copy.links.get(login, frozenset())
    return (
        tuple(
            sorted(
                (v, members[v].created, members[v].enabled)
                for v in linked
                if v in members
            )
        ),
        copy.links.get(login),
        copy.known_flags(login),
        _is_protected(login, protected),
        refreshes,
    )


def plan_accounts(
    facts: UserFacts,
    copy: CopyView,
    protected: frozenset[str] | None,
    blocked: Mapping[tuple[str, str], Blocked],
    refreshes: int,
) -> AccountPlan:
    if (
        not copy.full_read_done
        or protected is None
        or any(group not in facts.members for group in APPROVAL_GROUPS)
    ):
        return AccountPlan(blocked=blocked)
    approved_users = frozenset(
        u for u in facts.approval_members if is_approved(u, facts)
    )

    def key(action: AccountAction, user: str, login: str) -> tuple:
        return retry_key(action, user, login, facts, copy, protected, refreshes)

    def holds(user: str, login: str, block: Blocked) -> bool:
        if block.action is AccountAction.CREATE:
            return not copy.logins_naming(user)
        return user in copy.links.get(login, frozenset())

    blocks = {
        (user, login): block
        for (user, login), block in blocked.items()
        if user in approved_users
        and holds(user, login, block)
        and (
            block.key == key(block.action, user, login)
            or (
                block.action is AccountAction.ENABLE and copy.known_flags(login) is None
            )
        )
    }
    kept_creates = {
        u for (u, _), b in blocks.items() if b.action is AccountAction.CREATE
    }
    kept_enables = {
        login for (_, login), b in blocks.items() if b.action is AccountAction.ENABLE
    }

    def block(
        users: Iterable[str], login: str, action: AccountAction, reason: BlockReason
    ) -> None:
        for user in users:
            blocks[(user, login)] = Blocked(action, reason, key(action, user, login))

    disables: list[AccountChange] = []
    enables: list[AccountChange] = []
    for login in sorted(copy.links):
        links = copy.links[login]
        flags = copy.known_flags(login)
        if (
            login in kept_enables
            or flags is None
            or account_kind(login, links, protected) is not AccountKind.MANAGED
        ):
            continue
        users = links & approved_users
        if not readable_login(login):
            if users and not flags.enabled:
                block(users, login, AccountAction.ENABLE, BlockReason.INVALID_LOGIN)
        elif not users:
            if flags.enabled:
                disables.append(
                    AccountChange(AccountAction.DISABLE, login, users=links)
                )
        elif not flags.enabled and not guard_passes(
            (facts.approval_members[u].created for u in users), flags.last_modified
        ):
            block(users, login, AccountAction.ENABLE, BlockReason.REUSE_GUARD)
        elif not flags.enabled or not flags.verified:
            enables.append(AccountChange(AccountAction.ENABLE, login, users=users))

    creates: list[AccountChange] = []
    for user in sorted(approved_users - kept_creates):
        if copy.logins_naming(user):
            continue
        login = derived_login(user)
        reason = (
            BlockReason.NO_PROFILE
            if not facts.approval_members[user].complete
            else _login_block(login, protected)
        )
        if reason is None and (
            login in copy.unreadable or copy.links.get(login) is not None
        ):
            reason = BlockReason.LOGIN_TAKEN
        if reason is None:
            creates.append(AccountChange(AccountAction.CREATE, login, user=user))
        else:
            block([user], login, AccountAction.CREATE, reason)
    return AccountPlan(
        tuple(disables), tuple(enables), tuple(creates), blocks, evaluated=True
    )


def live_disable_ok(
    kind: AccountKind, flags: AccountFlags, users: Mapping[str, LiveUser | None]
) -> bool:
    return (
        kind is AccountKind.MANAGED
        and flags.enabled
        and not any(live_approved(u, users) for u in users)
    )


def live_enable_verdict(
    kind: AccountKind, flags: AccountFlags, users: Mapping[str, LiveUser | None]
) -> EnableVerdict:
    """The reuse guard applies only to enabling a disabled account."""
    if kind is not AccountKind.MANAGED:
        return EnableVerdict.NOTHING
    approved_users = [u for u in users if live_approved(u, users)]
    if not approved_users:
        return EnableVerdict.NOT_APPROVED
    if flags.enabled:
        return EnableVerdict.NOTHING if flags.verified else EnableVerdict.VERIFY_ONLY
    created = [users[u].created for u in approved_users]
    if not guard_passes(created, flags.last_modified):
        return EnableVerdict.GUARD_BLOCKS
    return EnableVerdict.ENABLE


def live_create_verdict(
    user: str,
    live: LiveUser | None,
    login: str,
    rows: AuthRows | None,
    exists: bool,
    unreadable: bool,
    protected: frozenset[str],
) -> CreateVerdict | BlockReason:
    """`rows` is None when the XNAT reads were skipped or answered 400."""
    if live is None or not live_approved(user, {user: live}):
        return CreateVerdict.NOT_APPROVED
    if None in (live.first_name, live.last_name, live.email):
        return CreateVerdict.PROFILE_UNREAD
    if not profile_digest(live.first_name, live.last_name, live.email)[0]:
        return BlockReason.NO_PROFILE
    reason = _login_block(login, protected)
    if reason is not None:
        return reason
    if rows is not None and user in rows.keycloak_users:
        return CreateVerdict.ALREADY_LINKED
    if unreadable or (rows is not None and rows.any_row) or exists:
        return BlockReason.LOGIN_TAKEN
    return CreateVerdict.CREATE
