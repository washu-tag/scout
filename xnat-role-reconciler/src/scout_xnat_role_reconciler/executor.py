"""The XNAT side of the work: list reads, auth links, live read, change.

`Unavailable`, `SigninRejected` and `SigninFailed` propagate to the worker; a
`RequestFailed` or `BadResponse` affects only the item at hand. What a live
read finds is written into the in-memory copy before the verdict, so a dropped
change is not planned again.
"""

from dataclasses import dataclass
from typing import Protocol

from .errors import BadResponse, ReconcilerError, RequestFailed, UnusableSetting
from .keycloak import SERVICE as KEYCLOAK
from .keycloak_check import KeycloakReader
from .model import Action, Change, MappingCheck, Outcome, RemovalReason
from .rules import (
    ADMINISTRATOR,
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


@dataclass(frozen=True)
class ChangeResult:
    outcome: Outcome
    reason: RemovalReason | None = None
    status: int = 0
    keycloak_users: frozenset[str] = frozenset()
    failure: str = ""
    error: ReconcilerError | None = None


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

    def apply(
        self, change: Change, check: MappingCheck, protected: frozenset[str]
    ) -> ChangeResult:
        try:
            return self._apply(change, check, protected)
        except RequestFailed as exc:
            failure = "keycloak_failed" if exc.service == KEYCLOAK else "xnat_refused"
            return ChangeResult(Outcome.FAILED, status=exc.status, failure=failure)
        except BadResponse as exc:
            failure = "keycloak_failed" if exc.service == KEYCLOAK else "bad_response"
            return ChangeResult(Outcome.FAILED, status=exc.status, failure=failure)

    def _apply(
        self, change: Change, check: MappingCheck, protected: frozenset[str]
    ) -> ChangeResult:
        links = self.xnat.auth_links(change.login)
        roles = self.xnat.account_roles(change.login)
        self.copy.set_links(change.login, links)
        self.copy.set_role(change.login, change.role, change.role in roles)
        users = (
            {} if change.mapping.retire else {u: self.kc.user(u) for u in sorted(links)}
        )
        facts = live_facts(links, users, check.readable)
        if change.action is Action.REMOVE:
            reason = live_removal_reason(change, links, roles, facts, protected)
            if reason is None:
                return ChangeResult(Outcome.DROPPED, keycloak_users=links)
            return self._remove(change, reason, links)
        if not live_grant_ok(change, links, roles, facts, protected):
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
