"""XNAT's REST API, as narrowly as the reconciler needs it.

One session, signed in with HTTP Basic once: every Basic request without a
cookie opens a new XNAT session. XNAT marks the session cookie `Secure` when its
site URL is https, and a cookie jar would not send it over the in-cluster http
connection, so the session ID travels in an explicit `Cookie` header and the
client keeps no cookie that XNAT sets. An
expired session answers 401 (never a redirect); the client then signs in once
more with Basic and repeats the request.

Timeouts: 5 s for a request about one account, 30 s for a list; each is the
same for connect, read, write and pool. Requests are paced by
`Tuning.xnat_request_delay`.
"""

import hashlib
from http.cookiejar import CookieJar
from pathlib import Path

import httpx2 as httpx

from . import __version__
from .errors import (
    AccessRefused,
    BadResponse,
    SigninFailed,
    SigninRejected,
    UnusableSetting,
)
from .httpio import (
    Clock,
    Observe,
    checked,
    decoded,
    json_int,
    no_observe,
    segment,
    send,
    string_list,
)
from .model import AccountFlags, AuthRows
from .rules import is_valid_login
from .tuning import Tuning

SERVICE = "xnat"
SESSION_COOKIE = "JSESSIONID"
SIGNIN_PATH = "/xapi/siteConfig/buildInfo"
KEYCLOAK_LINK = ("openid", "keycloak")
# A 403 on these is about one account; on any other call it means the
# reconciler lost its access.
ACCOUNT_CALLS = frozenset({"account_roles", "auth_links", "grant", "remove", "account"})


def create_body(
    login: str, user: str, first_name: str, last_name: str, email: str
) -> dict:
    """An enabled, verified account with no password and one Keycloak auth
    link; `type: default` selects XNAT's XdatUserAuth, and
    `failedLoginAttempts` matches the openid plugin's auth row."""
    return {
        "username": login,
        "firstName": first_name,
        "lastName": last_name,
        "email": email,
        "enabled": True,
        "verified": True,
        "authorization": {
            "type": "default",
            "authUser": user,
            "authMethod": KEYCLOAK_LINK[0],
            "authMethodId": KEYCLOAK_LINK[1],
            "failedLoginAttempts": 0,
        },
    }


def session_id(response: httpx.Response) -> str | None:
    for header in response.headers.get_list("set-cookie"):
        name, _, rest = header.partition("=")
        if name.strip() == SESSION_COOKIE:
            value = rest.split(";", 1)[0].strip()
            return value or None
    return None


class NoCookies(CookieJar):
    def extract_cookies(self, response, request) -> None:
        return None


class Xnat:
    def __init__(
        self,
        base_url: str,
        username: str,
        password_file: str | Path,
        tuning: Tuning,
        clock: Clock,
        transport: httpx.BaseTransport | None = None,
        observe: Observe = no_observe,
    ) -> None:
        self.username = username
        self._password_file = Path(password_file)
        self._tuning = tuning
        self._clock = clock
        self._observe = observe
        self._session: str | None = None
        self._last_sent: float | None = None
        self._http = httpx.Client(
            base_url=base_url.rstrip("/"),
            follow_redirects=False,
            transport=transport,
            cookies=NoCookies(),
            headers={"User-Agent": f"scout-xnat-role-reconciler/{__version__}"},
        )

    def _password(self) -> str:
        try:
            password = self._password_file.read_text(encoding="utf-8").strip()
        except OSError:
            raise SigninFailed(SERVICE, "signin") from None
        if not password:
            raise SigninFailed(SERVICE, "signin")
        return password

    def password_fingerprint(self) -> str | None:
        """A digest of the password file, to notice when an operator changes
        it; None when the file cannot be read."""
        try:
            return hashlib.sha256(self._password_file.read_bytes()).hexdigest()
        except OSError:
            return None

    def _pace(self) -> None:
        if self._last_sent is not None:
            self._clock.sleep(
                self._last_sent + self._tuning.xnat_request_delay - self._clock.now()
            )
        self._last_sent = self._clock.now()

    def _send(
        self, call: str, method: str, path: str, timeout: float, **kwargs
    ) -> httpx.Response:
        self._pace()
        return send(
            self._http,
            SERVICE,
            call,
            self._clock,
            self._observe,
            method,
            path,
            timeout=timeout,
            **kwargs,
        )

    def _signin(self) -> None:
        self._session = None
        response = self._send(
            "signin",
            "GET",
            SIGNIN_PATH,
            self._tuning.xnat_account_timeout,
            auth=(self.username, self._password()),
        )
        if response.status_code in (401, 403):
            raise SigninRejected(SERVICE, "signin", response.status_code)
        self._session = session_id(response) if response.is_success else None
        if self._session is None:
            raise SigninFailed(SERVICE, "signin", response.status_code)

    def _with_session(
        self,
        call: str,
        method: str,
        path: str,
        timeout: float,
        json_body: object | None = None,
    ) -> httpx.Response:
        if self._session is None:
            self._signin()
        headers = {"Cookie": f"{SESSION_COOKIE}={self._session}"}
        return self._send(call, method, path, timeout, headers=headers, json=json_body)

    def _request(
        self,
        call: str,
        method: str,
        path: str,
        *,
        list_call: bool = False,
        json_body: object | None = None,
    ) -> httpx.Response:
        timeout = (
            self._tuning.xnat_list_timeout
            if list_call
            else self._tuning.xnat_account_timeout
        )
        response = self._with_session(call, method, path, timeout, json_body)
        if _session_lost(response):
            self._session = None
            response = self._with_session(call, method, path, timeout, json_body)
            if _session_lost(response):
                raise SigninRejected(SERVICE, call, response.status_code)
        if response.status_code == 403 and call not in ACCOUNT_CALLS:
            raise AccessRefused(SERVICE, call, 403)
        return checked(response, SERVICE, call)

    def holders(self, role: str) -> frozenset[str]:
        response = self._request(
            "holders", "GET", f"/xapi/users/roles/{segment(role)}", list_call=True
        )
        return string_list(decoded(response, SERVICE, "holders"), SERVICE, "holders")

    def defined_roles(self) -> frozenset[str]:
        """The XNAT site roles that XNAT core and the installed plugins define.

        XNAT answers JSON as text/plain: one group per role, `isRole` true and
        `id` "role:<key>". A name only granted, never defined, is not listed.
        """
        response = self._request(
            "roles", "GET", "/data/services/features?type=admin", list_call=True
        )
        body = decoded(response, SERVICE, "roles")
        if not isinstance(body, list) or not all(isinstance(e, dict) for e in body):
            raise BadResponse(SERVICE, "roles")
        lists = [entry.get("groups") or [] for entry in body]
        if not all(isinstance(groups, list) for groups in lists):
            raise BadResponse(SERVICE, "roles")
        groups = [g for entry_groups in lists for g in entry_groups]
        if not all(isinstance(g, dict) for g in groups):
            raise BadResponse(SERVICE, "roles")
        ids = [g.get("id") for g in groups if g.get("isRole") is True]
        if not ids or not all(
            isinstance(i, str) and i.startswith("role:") for i in ids
        ):
            raise BadResponse(SERVICE, "roles")
        return frozenset(i.removeprefix("role:") for i in ids)

    def logins(self) -> frozenset[str]:
        response = self._request("logins", "GET", "/xapi/users", list_call=True)
        return string_list(decoded(response, SERVICE, "logins"), SERVICE, "logins")

    def account_roles(self, login: str) -> frozenset[str]:
        response = self._request(
            "account_roles", "GET", f"/xapi/users/{segment(login)}/roles"
        )
        if not response.content.strip():
            return frozenset()
        return string_list(
            decoded(response, SERVICE, "account_roles"), SERVICE, "account_roles"
        )

    def auth_links(self, login: str) -> frozenset[str]:
        return self.auth_rows(login).keycloak_users

    def auth_rows(self, login: str) -> AuthRows:
        # Without the trailing slash XNAT drops a .json or .xml ending from the
        # login and answers for another account.
        response = self._request(
            "auth_links", "GET", f"/xapi/users/authDetails/{segment(login)}/"
        )
        return _auth_rows(decoded(response, SERVICE, "auth_links"), login)

    def account(self, login: str) -> AccountFlags:
        """One account's flags. XNAT answers an unknown login with 500, and a
        fixed-path login from another endpoint, which the username check
        refuses."""
        response = self._request("account", "GET", f"/xapi/users/{segment(login)}/")
        body = decoded(response, SERVICE, "account")
        flags = _flags(body) if isinstance(body, dict) else None
        if flags is None or body.get("username") != login:
            raise BadResponse(SERVICE, "account")
        return flags

    def profiles(self) -> dict[str, AccountFlags]:
        """Every account with an auth row and a valid login; a hand-made login
        outside that rule can never be a managed account. One row whose login
        or flags cannot be read fails the whole read."""
        response = self._request(
            "profiles", "GET", "/xapi/users/profiles", list_call=True
        )
        body = decoded(response, SERVICE, "profiles")
        if not isinstance(body, list) or not all(isinstance(r, dict) for r in body):
            raise BadResponse(SERVICE, "profiles")
        found = {}
        for row in body:
            login, flags = row.get("username"), _flags(row)
            if not isinstance(login, str) or flags is None:
                raise BadResponse(SERVICE, "profiles")
            if is_valid_login(login):
                found[login] = flags
        return found

    def create(
        self, login: str, user: str, first_name: str, last_name: str, email: str
    ) -> None:
        self._request(
            "create",
            "POST",
            "/xapi/users",
            json_body=create_body(login, user, first_name, last_name, email),
        )

    def set_enabled(self, login: str, flag: bool) -> None:
        self._set_flag("set_enabled", "enabled", login, flag)

    def set_verified(self, login: str, flag: bool) -> None:
        self._set_flag("set_verified", "verified", login, flag)

    def _set_flag(self, call: str, name: str, login: str, flag: bool) -> None:
        value = "true" if flag else "false"
        self._request(call, "PUT", f"/xapi/users/{segment(login)}/{name}/{value}")

    def site_setting(self, name: str) -> str:
        response = self._request(
            "site_setting", "GET", f"/xapi/siteConfig/{segment(name)}"
        )
        # XNAT answers raw text under a JSON content type; a JSON string is accepted too.
        try:
            body = decoded(response, SERVICE, "site_setting")
        except BadResponse:
            body = response.text
        if not isinstance(body, str):
            reason = "not_text"
        elif not body.strip():
            reason = "empty"
        elif not is_valid_login(body.strip()):
            reason = "not_a_login"
        else:
            return body.strip()
        raise UnusableSetting(SERVICE, "site_setting", response.status_code, reason)

    def grant(self, login: str, role: str) -> None:
        self._request(
            "grant", "PUT", f"/xapi/users/{segment(login)}/roles/{segment(role)}"
        )

    def remove(self, login: str, role: str) -> None:
        self._request(
            "remove", "DELETE", f"/xapi/users/{segment(login)}/roles/{segment(role)}"
        )


def _session_lost(response: httpx.Response) -> bool:
    return response.status_code == 401


def _auth_rows(body: object, login: str) -> AuthRows:
    if not isinstance(body, list) or not all(
        isinstance(row, dict) and row.get("xdatUsername") == login for row in body
    ):
        raise BadResponse(SERVICE, "auth_links")
    users = [
        row.get("authUser")
        for row in body
        if (row.get("authMethod"), row.get("authMethodId")) == KEYCLOAK_LINK
    ]
    if not all(isinstance(user, str) and user for user in users):
        raise BadResponse(SERVICE, "auth_links")
    return AuthRows(frozenset(users), bool(body))


def _flags(row: dict) -> AccountFlags | None:
    enabled, verified = row.get("enabled"), row.get("verified")
    if not isinstance(enabled, bool) or not isinstance(verified, bool):
        return None
    return AccountFlags(enabled, verified, _last_modified(row.get("lastModified")))


def _last_modified(value: object) -> int | None:
    """Epoch milliseconds, as XNAT's JSON mapper writes a java.util.Date."""
    return json_int(value)
