"""The XNAT side of the work: list reads, auth links, live read, change.

`Unavailable`, `SigninRejected` and `SigninFailed` propagate to the worker; a
`RequestFailed` or `BadResponse` affects only the item at hand. What a live
read finds is written into the in-memory copy before the verdict, so a dropped
change is not planned again. An account item records each read of an account
too, except that a create item never records an answer with no auth row: a
first sign-in in progress saves the account before its link.
"""

from collections.abc import Callable
from dataclasses import dataclass, field, replace
from typing import Protocol

from .account_rules import (
    CreateVerdict,
    EnableVerdict,
    live_approved,
    live_create_verdict,
    live_disable_ok,
    live_enable_verdict,
)
from .errors import (
    BadResponse,
    ReconcilerError,
    RequestFailed,
    SigninFailed,
    SigninRejected,
    Unavailable,
    UnusableSetting,
)
from .keycloak import SERVICE as KEYCLOAK
from .keycloak_check import KeycloakReader
from .metrics import OUTCOME_UNKNOWN
from .model import (
    AccountAction,
    AccountChange,
    AccountFlags,
    AccountKind,
    Action,
    AuthRows,
    BlockReason,
    Change,
    LiveUser,
    MappingCheck,
    Outcome,
    RemovalReason,
)
from .rules import (
    ADMINISTRATOR,
    account_kind,
    is_complete_holder_list,
    is_complete_login_list,
    is_valid_login,
    live_facts,
    live_grant_ok,
    live_removal_reason,
    protected_logins,
)
from .state import InMemoryCopy

PROTECTED_SETTINGS = ("primaryAdminUsername", "receivedFileUser")
BAD_LOGIN_STATUS = 400
# XNAT answers a single-account read of an unknown login with 500.
NO_ACCOUNT_STATUS = 500
LOGIN_EXISTS_STATUS = 409


class XnatApi(Protocol):
    username: str

    def holders(self, role: str) -> frozenset[str]: ...

    def logins(self) -> frozenset[str]: ...

    def defined_roles(self) -> frozenset[str]: ...

    def password_fingerprint(self) -> str | None: ...

    def account_roles(self, login: str) -> frozenset[str]: ...

    def auth_links(self, login: str) -> frozenset[str]: ...

    def site_setting(self, name: str) -> str: ...

    def grant(self, login: str, role: str) -> None: ...

    def remove(self, login: str, role: str) -> None: ...

    def auth_rows(self, login: str) -> AuthRows: ...

    def account(self, login: str) -> AccountFlags: ...

    def profiles(self) -> dict[str, AccountFlags]: ...

    def create(
        self, login: str, user: str, first_name: str, last_name: str, email: str
    ) -> None: ...

    def set_enabled(self, login: str, flag: bool) -> None: ...

    def set_verified(self, login: str, flag: bool) -> None: ...


@dataclass(frozen=True)
class ChangeResult:
    outcome: Outcome
    reason: RemovalReason | None = None
    status: int = 0
    keycloak_users: frozenset[str] = frozenset()
    failure: str = ""
    error: ReconcilerError | None = None


@dataclass(frozen=True, slots=True)
class AccountResult:
    """`users`: the approved Keycloak users the live read found;
    `keycloak_users`: every Keycloak user the account's links name. `counted`
    marks a failure toward the repeated-failure block. `retry_links` names a
    login whose auth links to read again. `keycloak_read` is True once
    Keycloak answered every request of the live read; `xnat_sent` once the
    item sent XNAT a request."""

    outcome: Outcome
    blocked: BlockReason | None = None
    users: frozenset[str] = frozenset()
    keycloak_users: frozenset[str] = frozenset()
    failure: str = ""
    status: int = 0
    counted: bool = False
    retry_links: str = ""
    last_write: str = ""
    enable_confirmed: bool = False
    verify_confirmed: bool = False
    keycloak_read: bool = False
    xnat_sent: bool = False
    error: ReconcilerError | None = None


class _Sent(Exception):
    """A confirming read failed after a write: the result is SENT."""

    def __init__(self, result: AccountResult) -> None:
        self.result = result


@dataclass
class _Progress:
    keycloak_read: bool = False
    xnat_sent: bool = False


@dataclass(frozen=True)
class _LiveAccount:
    """A disable or enable item's live read; `flags` is None unless the
    account is managed."""

    kind: AccountKind
    links: frozenset[str]
    flags: AccountFlags | None = None
    users: dict[str, LiveUser | None] = field(default_factory=dict)


def failure_reason(exc: RequestFailed | BadResponse) -> str:
    if exc.service == KEYCLOAK:
        return "keycloak_failed"
    return "xnat_refused" if isinstance(exc, RequestFailed) else "bad_response"


@dataclass(frozen=True)
class ReadResult:
    ok: bool
    status: int = 0
    value: frozenset[str] = frozenset()
    setting: str = ""
    reason: str = ""


class Executor:
    def __init__(self, xnat: XnatApi, kc: KeycloakReader, copy: InMemoryCopy) -> None:
        self.xnat = xnat
        self.kc = kc
        self.copy = copy

    @property
    def own(self) -> str:
        return self.xnat.username

    def holders(self, role: str) -> ReadResult:
        """The holder list alone, recorded in the copy."""
        try:
            holders = self.xnat.holders(role)
        except (RequestFailed, BadResponse) as exc:
            return ReadResult(False, exc.status)
        if not is_complete_holder_list(role, holders, self.own):
            return ReadResult(False)
        self.copy.set_holders(role, holders)
        return ReadResult(True, value=holders)

    def links(self, login: str) -> int | None:
        """Record one login's auth links; the status of a failed read, else None.

        The worker puts a failed login in the copy's `link_retry`; a login
        XNAT rejects as badly formed is marked unreadable instead.
        """
        if not is_valid_login(login):
            self.copy.mark_unreadable(login)
            return None
        try:
            self.copy.set_links(login, self.xnat.auth_links(login))
        except RequestFailed as exc:
            if exc.status == BAD_LOGIN_STATUS:
                self.copy.mark_unreadable(login)
                return None
            return exc.status
        except BadResponse as exc:
            return exc.status
        return None

    def logins(self) -> ReadResult:
        try:
            logins = self.xnat.logins()
        except (RequestFailed, BadResponse) as exc:
            return ReadResult(False, exc.status)
        if not is_complete_login_list(logins, self.own):
            return ReadResult(False)
        return ReadResult(True, value=logins)

    def defined_roles(self) -> ReadResult:
        try:
            roles = self.xnat.defined_roles()
        except (RequestFailed, BadResponse) as exc:
            return ReadResult(False, exc.status)
        if ADMINISTRATOR not in roles:
            return ReadResult(False)
        self.copy.defined_roles = roles
        return ReadResult(True, value=roles)

    def protected(self) -> ReadResult:
        values = []
        for name in PROTECTED_SETTINGS:
            try:
                values.append(self.xnat.site_setting(name))
            except (RequestFailed, BadResponse) as exc:
                self.copy.protected_settings = None
                reason = (
                    exc.reason
                    if isinstance(exc, UnusableSetting)
                    else "refused" if isinstance(exc, RequestFailed) else "bad_response"
                )
                return ReadResult(False, exc.status, setting=name, reason=reason)
        self.copy.protected_settings = protected_logins(values, self.own)
        return ReadResult(True, value=self.copy.protected_settings)

    def profiles(self) -> dict[str, AccountFlags]:
        return self.xnat.profiles()

    def apply(
        self,
        change: Change,
        check: MappingCheck,
        protected: frozenset[str],
        require_enabled: bool = False,
    ) -> ChangeResult:
        """`require_enabled` also reads the account and drops the change
        unless the account is enabled."""
        try:
            return self._apply(change, check, protected, require_enabled)
        except (RequestFailed, BadResponse) as exc:
            return ChangeResult(
                Outcome.FAILED, status=exc.status, failure=failure_reason(exc)
            )

    def _apply(
        self,
        change: Change,
        check: MappingCheck,
        protected: frozenset[str],
        require_enabled: bool,
    ) -> ChangeResult:
        links = self.xnat.auth_links(change.login)
        roles = self.xnat.account_roles(change.login)
        self.copy.set_links(change.login, links)
        self.copy.set_role(change.login, change.role, change.role in roles)
        enabled = self._flags(change.login).enabled if require_enabled else True
        users = (
            {} if change.mapping.retire else {u: self.kc.user(u) for u in sorted(links)}
        )
        facts = live_facts(links, users, check.readable)
        if change.action is Action.REMOVE:
            reason = live_removal_reason(change, links, roles, facts, protected)
            if reason is None:
                return ChangeResult(Outcome.DROPPED, keycloak_users=links)
            return self._remove(change, reason, links)
        if not enabled or not live_grant_ok(change, links, roles, facts, protected):
            return ChangeResult(Outcome.DROPPED, keycloak_users=links)
        self.xnat.grant(change.login, change.role)
        return self._confirm(change, True, None, links)

    def _remove(
        self, change: Change, reason: RemovalReason, links: frozenset[str]
    ) -> ChangeResult:
        """One DELETE per Keycloak check: XNAT 1.10.2.1 removes a role from one of
        its two role tables per request, so a role still listed stays due."""
        self.xnat.remove(change.login, change.role)
        return self._confirm(change, False, reason, links)

    def _confirm(
        self,
        change: Change,
        held: bool,
        reason: RemovalReason | None,
        links: frozenset[str],
    ) -> ChangeResult:
        """Read the account's roles after the write. The write already happened,
        so a failed read still returns a result, with the error for the worker."""
        try:
            roles = self.xnat.account_roles(change.login)
        except ReconcilerError as exc:
            return ChangeResult(
                Outcome.SENT, reason, exc.status, links, failure="", error=exc
            )
        self.copy.set_role(change.login, change.role, change.role in roles)
        confirmed = (change.role in roles) == held
        outcome = Outcome.APPLIED if confirmed else Outcome.NOT_CONFIRMED
        return ChangeResult(outcome, reason, keycloak_users=links)

    # --- account sync -------------------------------------------------------

    def apply_account(
        self, change: AccountChange, protected: frozenset[str]
    ) -> AccountResult:
        """A live read, then the writes, each followed by a confirming read.
        A failed read, live or confirming, is never counted."""
        progress = _Progress()
        items = {
            AccountAction.DISABLE: self._disable,
            AccountAction.ENABLE: self._enable,
            AccountAction.CREATE: self._create,
        }
        try:
            found = items[change.action](change, protected, progress)
        except _Sent as sent:
            found = sent.result
        except (RequestFailed, BadResponse) as exc:
            found = AccountResult(
                Outcome.FAILED,
                failure=failure_reason(exc),
                status=exc.status,
                keycloak_read=progress.keycloak_read,
            )
        return replace(found, xnat_sent=progress.xnat_sent)

    def _flags(self, login: str) -> AccountFlags:
        flags = self.xnat.account(login)
        self.copy.set_flags(login, flags)
        return flags

    def _confirming[
        T
    ](self, base: AccountResult, write: str, read: Callable[[], T]) -> T:
        try:
            return read()
        except ReconcilerError as exc:
            sent = replace(
                base, outcome=Outcome.SENT, status=exc.status, last_write=write
            )
            raise _Sent(replace(sent, error=exc)) from None

    def _live_account(
        self, login: str, protected: frozenset[str], progress: _Progress
    ) -> _LiveAccount:
        """Disable and enable items record every auth-link answer, no row
        included: the copy held links for the account."""
        progress.xnat_sent = True
        links = self.xnat.auth_rows(login).keycloak_users
        self.copy.set_links(login, links)
        kind = account_kind(login, links, protected)
        if kind is not AccountKind.MANAGED:
            return _LiveAccount(kind, links)
        flags = self._flags(login)
        users = {u: self.kc.user(u) for u in sorted(links)}
        progress.keycloak_read = True
        return _LiveAccount(kind, links, flags, users)

    def _disable(
        self, change: AccountChange, protected: frozenset[str], progress: _Progress
    ) -> AccountResult:
        live = self._live_account(change.login, protected, progress)
        base = AccountResult(
            Outcome.DROPPED,
            keycloak_users=live.links,
            keycloak_read=progress.keycloak_read,
        )
        if live.flags is None or not live_disable_ok(live.kind, live.flags, live.users):
            return base
        self.xnat.set_enabled(change.login, False)
        flags = self._confirming(base, "set_enabled", lambda: self._flags(change.login))
        return replace(
            base,
            outcome=Outcome.NOT_CONFIRMED if flags.enabled else Outcome.APPLIED,
        )

    def _enable(
        self, change: AccountChange, protected: frozenset[str], progress: _Progress
    ) -> AccountResult:
        """The verified flag is set only on an account a read shows enabled.
        Once an enable is confirmed no exception propagates, so the enable is
        always reported; the exception is kept in `error`."""
        login = change.login
        live = self._live_account(login, protected, progress)
        base = AccountResult(
            Outcome.DROPPED,
            keycloak_users=live.links,
            keycloak_read=progress.keycloak_read,
        )
        if live.flags is None:
            return base
        users = live.users
        base = replace(
            base, users=frozenset(u for u in users if live_approved(u, users))
        )
        verdict = live_enable_verdict(live.kind, live.flags, users)
        if verdict in (EnableVerdict.NOT_APPROVED, EnableVerdict.NOTHING):
            return base
        flags = live.flags
        if verdict is EnableVerdict.ENABLE:
            try:
                self.xnat.set_enabled(login, True)
            except RequestFailed as exc:
                return _refused(base, exc)
            flags = self._confirming(base, "set_enabled", lambda: self._flags(login))
            if not flags.enabled:
                return replace(base, outcome=Outcome.NOT_CONFIRMED, counted=True)
            base = replace(base, enable_confirmed=True)
            if flags.verified:
                return replace(base, outcome=Outcome.APPLIED)
        try:
            self.xnat.set_verified(login, True)
        except RequestFailed as exc:
            return _refused(base, exc)
        except Unavailable as exc:
            if not base.enable_confirmed:
                raise
            unknown = replace(base, outcome=Outcome.FAILED, failure=OUTCOME_UNKNOWN)
            return replace(unknown, status=exc.status, error=exc)
        except (SigninRejected, SigninFailed) as exc:
            if not base.enable_confirmed:
                raise
            return replace(base, outcome=Outcome.APPLIED, error=exc)
        flags = self._confirming(base, "set_verified", lambda: self._flags(login))
        if not flags.verified:
            return replace(base, outcome=Outcome.NOT_CONFIRMED, counted=True)
        return replace(base, outcome=Outcome.APPLIED, verify_confirmed=True)

    def _create(
        self, change: AccountChange, protected: frozenset[str], progress: _Progress
    ) -> AccountResult:
        user, login = change.user, change.login
        live = self.kc.user(user, names=True)
        progress.keycloak_read = True
        base = AccountResult(Outcome.DROPPED, keycloak_read=True)
        verdict = live_create_verdict(user, live, login, None, False, False, protected)
        if verdict is CreateVerdict.CREATE:
            progress.xnat_sent = True
            rows, exists, unreadable, retry = self._create_live_read(login)
            base = replace(base, retry_links=retry)
            verdict = live_create_verdict(
                user, live, login, rows, exists, unreadable, protected
            )
        if isinstance(verdict, BlockReason):
            return replace(base, outcome=Outcome.BLOCKED, blocked=verdict)
        if verdict is not CreateVerdict.CREATE:
            return base
        assert live is not None
        try:
            self.xnat.create(
                login,
                user,
                live.first_name.strip() or user,
                live.last_name.strip() or user,
                live.email.strip(),
            )
        except RequestFailed as exc:
            return self._create_refused(user, login, base, exc)
        rows = self._confirming(base, "create", lambda: self.xnat.auth_rows(login))
        if rows.any_row:
            self.copy.set_links(login, rows.keycloak_users)
        self._confirming(base, "create", lambda: self._flags(login))
        if user in rows.keycloak_users:
            return replace(base, outcome=Outcome.APPLIED)
        return replace(base, outcome=Outcome.NOT_CONFIRMED)

    def _create_live_read(self, login: str) -> tuple[AuthRows | None, bool, bool, str]:
        """(auth rows, an account exists, unreadable, login to read again)."""
        try:
            rows = self.xnat.auth_rows(login)
        except RequestFailed as exc:
            if exc.status != BAD_LOGIN_STATUS:
                raise
            self.copy.mark_unreadable(login)
            return None, False, True, ""
        if rows.any_row:
            self.copy.set_links(login, rows.keycloak_users)
            return rows, True, False, ""
        try:
            self._flags(login)
        except RequestFailed as exc:
            if exc.status != NO_ACCOUNT_STATUS:
                raise
            return rows, False, False, ""
        return rows, True, False, login

    def _create_refused(
        self, user: str, login: str, base: AccountResult, exc: RequestFailed
    ) -> AccountResult:
        """409: the login exists, and its auth rows tell whose it is. Another
        4xx: XNAT rejected the create call as invalid. Else counted."""
        if exc.status == LOGIN_EXISTS_STATUS:
            rows = self.xnat.auth_rows(login)
            if not rows.any_row:
                return replace(_refused(base, exc), counted=False)
            self.copy.set_links(login, rows.keycloak_users)
            if user in rows.keycloak_users:
                return base
            return replace(
                base, outcome=Outcome.BLOCKED, blocked=BlockReason.LOGIN_TAKEN
            )
        if 400 <= exc.status < 500:
            return replace(
                base,
                outcome=Outcome.BLOCKED,
                blocked=BlockReason.CREATE_REJECTED,
                status=exc.status,
            )
        return _refused(base, exc)


def _refused(base: AccountResult, exc: RequestFailed) -> AccountResult:
    """A write XNAT answered with an error: counted."""
    failed = replace(base, outcome=Outcome.FAILED, failure=failure_reason(exc))
    return replace(failed, status=exc.status, counted=True)
