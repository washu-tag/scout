"""Stateful fakes of XNAT and Keycloak behind `httpx.MockTransport`, and builders.

The fakes copy the behaviour the reconciler depends on:
XNAT answers an unknown login's roles with an empty body, removes from
the old role table first, answers 400 for a badly formed login, and opens a
new session for every Basic request; Keycloak pages member lists and returns
profile fields. Any endpoint the reconciler is not meant to call fails the
test, and every request is logged so a test can assert what was *not* sent.
Both fakes also append each request to one shared list (`expect_requests`),
and `before` runs another writer's action between two of the reconciler's
requests. The contract cases of `contract_cases.py` bind each route to the
real service's answer: recorded for the role reconciler's routes, expected
from the XNAT 1.10.2.1 source for the account-sync routes until the
CONTRACT_REAL=1 run against a real XNAT and Keycloak binds them.
"""

from __future__ import annotations

import base64
import itertools
import json
import re
from collections.abc import Callable, Iterable, Iterator, Mapping
from dataclasses import dataclass, field
from urllib.parse import parse_qs, unquote

import httpx2 as httpx
import pytest

from scout_xnat_role_reconciler import shutdown
from scout_xnat_role_reconciler.keycloak import Keycloak
from scout_xnat_role_reconciler.metrics import Metrics
from scout_xnat_role_reconciler.model import (
    SCOUT_ADMIN,
    SCOUT_USER,
    AccountFlags,
    AccountSyncMode,
    Change,
    KcMember,
    LiveUser,
    MappingCheck,
    RoleMapping,
    UserFacts,
)
from scout_xnat_role_reconciler.rules import derived_login
from scout_xnat_role_reconciler.state import InMemoryCopy
from scout_xnat_role_reconciler.tuning import Tuning
from scout_xnat_role_reconciler.worker import Worker
from scout_xnat_role_reconciler.xnat import Xnat

OWN = "xnat-role-reconciler"
XNAT_PASSWORD = "xnat-secret"
KC_SECRET = "kc-secret"
VALID_LOGIN = re.compile(r"[a-zA-Z][a-zA-Z0-9_\-'.]{0,63}")
# Users.PATTERN_EMAIL and Patterns.LIMIT_XSS_CHARS of XNAT 1.10.2.1.
VALID_EMAIL = re.compile(
    r"[A-Za-z0-9_!#$%&'*+/=?`{|}~^-]+(?:\.[A-Za-z0-9_!#$%&'*+/=?`{|}~^-]+)*"
    r"@[A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)*"
)
VALID_NAME = re.compile(r'[^&<>"/]+')
# The fakes' wall time, in seconds, when a test passes no clock.
FIXED_WALL = 1_700_000_000.0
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
    holders=None,
    links=None,
    logins=(),
    unreadable=(),
    done=True,
    protected=None,
    flags=None,
    link_retry=(),
    links_failed=(),
) -> InMemoryCopy:
    copy = InMemoryCopy()
    for role, logins_of_role in (holders or {}).items():
        copy.set_holders(role, frozenset(logins_of_role))
    for login, users in (links or {}).items():
        copy.set_links(login, frozenset(users))
    copy.logins |= frozenset(logins)
    for login in unreadable:
        copy.mark_unreadable(login)
    for login in link_retry:
        copy.read_links_again(login)
    for login in links_failed:
        copy.link_read_failed(login)
    if flags is not None:
        copy.set_all_flags(flags)
    copy.full_read_done = done
    copy.protected_settings = protected
    return copy


def member(enabled: bool = True, complete: bool = True, digest="d") -> KcMember:
    return KcMember(enabled, complete, digest if complete else "")


def flags(enabled: bool = True, verified: bool = True) -> AccountFlags:
    return AccountFlags(enabled, verified)


def live_user(
    *paths: str,
    enabled: bool = True,
    names=("Ann", "Lee", "a@x.org"),
) -> LiveUser:
    """A live read of a Keycloak user; with no paths, a member of /scout-user."""
    first, last, email = names
    return LiveUser(enabled, frozenset(paths or (SCOUT_USER,)), first, last, email)


def sync_facts(
    users: Mapping[str, KcMember] | Iterable[str], admins=(), unread=()
) -> UserFacts:
    """Every user in /scout-user, `admins` also in /scout-admin, the groups in
    `unread` absent; a member whose `enabled` is False is a disabled user."""
    rows = dict(users) if isinstance(users, Mapping) else {u: member() for u in users}
    groups = {SCOUT_USER: frozenset(rows), SCOUT_ADMIN: frozenset(admins)}
    read = {g: m for g, m in groups.items() if g not in unread}
    seen = frozenset().union(*read.values())
    return UserFacts(
        members=read,
        disabled=frozenset(u for u in seen if not rows[u].enabled),
        approval_members={u: rows[u] for u in seen},
    )


@dataclass(frozen=True)
class Person:
    """A Keycloak user and the XNAT account at `login` (default: the derived
    login) linked to it. `account`: "enabled", "disabled", "unverified",
    "no-row" (saved without any auth row), or None (no account). Without
    `profile` the user has no names or email."""

    user: str
    login: str | None = None
    groups: tuple[str, ...] = (SCOUT_USER,)
    account: str | None = "enabled"
    profile: bool = True

    @property
    def xnat_login(self) -> str:
        return self.login or derived_login(self.user)


def events(caplog, name: str) -> list[str]:
    """The log lines of one event."""
    return [
        m
        for m in caplog.messages
        if m == f"event={name}" or m.startswith(f"event={name} ")
    ]


def remove(login: str, m: RoleMapping = ADMIN, reason=None) -> Change:
    from scout_xnat_role_reconciler.model import Action

    return Change(Action.REMOVE, login, m, reason)


def grant(login: str, m: RoleMapping = ADMIN) -> Change:
    from scout_xnat_role_reconciler.model import Action

    return Change(Action.GRANT, login, m)


# --- clock --------------------------------------------------------------


CORE_ROLES = {"Administrator", "non_expiring", "CustomFormManager", "Privileged"}


class FakeClock:
    def __init__(self) -> None:
        self.t = 1000.0
        self.slept: list[float] = []

    def now(self) -> float:
        return self.t

    def wall(self) -> float:
        return 1_700_000_000.0 + self.t

    def sleep(self, seconds: float) -> bool:
        self.slept.append(seconds)
        self.t += max(0.0, seconds)
        return not shutdown.requested.is_set()

    def advance(self, seconds: float) -> None:
        self.t += seconds


@pytest.fixture(autouse=True)
def _reset_shutdown():
    shutdown.requested.clear()
    yield
    shutdown.requested.clear()


# --- failure knobs ------------------------------------------------------


@dataclass
class Fault:
    method: str
    pattern: str
    answer: int | Exception
    times: int = 1


class Faults:
    def __init__(self) -> None:
        self.rules: list[Fault] = []

    def add(
        self, method: str, pattern: str, answer: int | Exception, times: int = 1
    ) -> None:
        self.rules.append(Fault(method, pattern, answer, times))

    def match(self, request: httpx.Request) -> httpx.Response | None:
        for rule in self.rules:
            if (
                rule.times
                and rule.method == request.method
                and re.search(rule.pattern, request.url.path)
            ):
                rule.times -= 1
                if isinstance(rule.answer, Exception):
                    raise rule.answer
                return httpx.Response(
                    rule.answer, text="fault body with secret@example.org"
                )
        return None


# --- another writer ------------------------------------------------------


@dataclass
class Before:
    method: str
    pattern: str
    action: Callable[[], None]


class Writers:
    """Actions of another writer (a browser sign-in, an XNAT site
    administrator, a Keycloak admin), each run once before the first request
    whose method matches and whose path with query matches `pattern`."""

    def __init__(self) -> None:
        self.waiting: list[Before] = []

    def add(self, method: str, pattern: str, action: Callable[[], None]) -> None:
        self.waiting.append(Before(method, pattern, action))

    def run(self, method: str, target: str) -> None:
        for hook in list(self.waiting):
            if hook.method == method and re.search(hook.pattern, target):
                self.waiting.remove(hook)
                hook.action()


def wall_ms(clock: FakeClock | None) -> int:
    return int((clock.wall() if clock else FIXED_WALL) * 1000)


# --- fake XNAT ----------------------------------------------------------


@dataclass
class Account:
    roles: set[str] = field(default_factory=set)
    old_roles: set[str] = field(default_factory=set)
    links: list[tuple[str, str, str]] = field(default_factory=list)
    enabled: bool = True
    verified: bool = True
    # Epoch milliseconds of the last save (XNAT's xdat_user_meta_data.last_modified).
    last_modified: int = 0
    # A localdb auth row; an account created through POST /xapi/users with an
    # openid authorization has none.
    local_row: bool = True
    names: tuple[str, str, str] = ("Pat", "Doe", "pat@example.org")

    def all_roles(self) -> set[str]:
        return self.roles | self.old_roles


class FakeXnat:
    def __init__(
        self, clock: FakeClock | None = None, requests: list[str] | None = None
    ) -> None:
        self.clock = clock
        self.requests = [] if requests is None else requests
        self.writers = Writers()
        self.fail_link_save = False
        self.body = b""
        self.unexpected: list[str] = []
        self.read_timeouts: dict[str, float | None] = {}
        self.accounts: dict[str, Account] = {
            "admin": self._saved(Account({"Administrator"})),
            OWN: self._saved(Account({"Administrator", "non_expiring"})),
        }
        self.settings = {"primaryAdminUsername": "admin", "receivedFileUser": "admin"}
        self.json_string_settings = False
        self.password = XNAT_PASSWORD
        self.sessions: set[str] = set()
        self.session_ids = itertools.count(1)
        self.empty_login_list = False
        self.null_holder = False
        self.refuse_admin_removal: int | None = None
        self.defined: set[str] | None = None
        self.faults = Faults()
        self.log: list[tuple[str, str]] = []

    # seeding
    def add(
        self, login: str, *roles: str, user: str | None = None, users=(), old=()
    ) -> Account:
        links = [
            ("openid", "keycloak", u) for u in ([user] if user else []) + list(users)
        ]
        account = self._saved(Account(set(roles), set(old), links))
        self.accounts[login] = account
        return account

    def before(self, method: str, pattern: str, action: Callable[[], None]) -> None:
        self.writers.add(method, pattern, action)

    def _saved(self, account: Account) -> Account:
        account.last_modified = wall_ms(self.clock)
        return account

    def roles_of(self, login: str) -> set[str]:
        return self.accounts[login].all_roles()

    def writes(self) -> list[tuple[str, str]]:
        return [(m, p) for m, p in self.log if m in ("PUT", "DELETE", "POST")]

    def reads(self, fragment: str) -> int:
        return sum(1 for m, p in self.log if m == "GET" and fragment in p)

    def expire_sessions(self) -> None:
        self.sessions.clear()

    # transport
    def __call__(self, request: httpx.Request) -> httpx.Response:
        target = request.url.raw_path.decode()
        raw, _, query = target.partition("?")
        self.writers.run(request.method, target)
        self.log.append((request.method, unquote(raw)))
        self.requests.append(f"XNAT {request.method} {target}")
        self.read_timeouts[unquote(raw)] = request.extensions["timeout"]["read"]
        fault = self.faults.match(request)
        if fault is not None:
            return fault
        if raw == "/xapi/siteConfig/buildInfo" and "authorization" in request.headers:
            return self._signin(request)
        if not self._session_ok(request):
            sid = f"s{next(self.session_ids)}"
            return httpx.Response(
                401,
                text="<html>401</html>",
                headers={"Set-Cookie": f"JSESSIONID={sid}; Path=/; HttpOnly"},
            )
        if raw == "/data/services/features" and parse_qs(query).get("type") != [
            "admin"
        ]:
            # XNAT lists the site roles only under type=admin.
            self.unexpected.append(f"{request.method} {raw}?{query}")
            raise AssertionError(f"unexpected XNAT call {raw}?{query}")
        self.body = request.content
        return self._route(request.method, raw)

    def _signin(self, request: httpx.Request) -> httpx.Response:
        user, _, password = (
            base64.b64decode(request.headers["authorization"].split()[1])
            .decode()
            .partition(":")
        )
        if user != OWN or password != self.password:
            return httpx.Response(401)
        sid = f"s{next(self.session_ids)}"
        self.sessions.add(sid)
        return httpx.Response(
            200,
            json={},
            headers={"Set-Cookie": f"JSESSIONID={sid}; Path=/; Secure; HttpOnly"},
        )

    def _session_ok(self, request: httpx.Request) -> bool:
        cookie = request.headers.get("cookie", "")
        return (
            cookie.startswith("JSESSIONID=")
            and cookie.split("=", 1)[1] in self.sessions
        )

    def _route(self, method: str, path: str) -> httpx.Response:
        routes = [
            ("GET", r"/xapi/users/roles/(?P<role>[^/]+)", self._holders),
            (
                "GET",
                r"/xapi/users/authDetails/(?P<login>[^/]+?)(?P<slash>/?)",
                self._auth_details,
            ),
            ("GET", r"/xapi/users/(?P<login>[^/]+)/roles", self._account_roles),
            ("PUT", r"/xapi/users/(?P<login>[^/]+)/roles/(?P<role>[^/]+)", self._put),
            (
                "DELETE",
                r"/xapi/users/(?P<login>[^/]+)/roles/(?P<role>[^/]+)",
                self._delete,
            ),
            (
                "PUT",
                r"/xapi/users/(?P<login>[^/]+)/(?P<name>enabled|verified)/(?P<flag>true|false)",
                self._put_flag,
            ),
            ("GET", r"/xapi/users", self._logins),
            ("POST", r"/xapi/users", self._create),
            ("GET", r"/xapi/users/profiles", self._profiles),
            ("GET", r"/xapi/users/(?P<login>[^/]+)/?", self._account),
            ("GET", r"/xapi/siteConfig/(?P<name>[^/]+)", self._setting),
            ("GET", r"/data/services/features", self._features),
        ]
        for verb, pattern, handler in routes:
            match = re.fullmatch(pattern, path)
            if verb == method and match:
                return handler(**{k: unquote(v) for k, v in match.groupdict().items()})
        self.unexpected.append(f"{method} {path}")
        raise AssertionError(f"unexpected XNAT call {method} {path}")

    def _features(self) -> httpx.Response:
        groups = [
            {"features": [], "blocked": [], "isRole": True, "id": f"role:{role}"}
            for role in sorted(self.defined or ())
        ]
        groups.append({"features": [], "isRole": False, "id": "other"})
        body = [{"groups": groups, "id": "_SITE_WIDE", "banned": []}]
        return httpx.Response(
            200,
            content=json.dumps(body).encode(),
            headers={"content-type": "text/plain"},
        )

    def _holders(self, role: str) -> httpx.Response:
        holders = sorted(
            login for login, a in self.accounts.items() if role in a.all_roles()
        )
        return httpx.Response(200, json=holders + ([None] if self.null_holder else []))

    def _auth_details(self, login: str, slash: str = "") -> httpx.Response:
        if not slash:
            login = re.sub(r"\.(json|xml)$", "", login)
        if not VALID_LOGIN.fullmatch(login):
            return httpx.Response(400, text="Invalid username")
        account = self.accounts.get(login)
        rows = [
            {
                "xdatUsername": login,
                "authMethod": m,
                "authMethodId": mid,
                "authUser": u,
                "email": "x@example.org",
            }
            for m, mid, u in (account.links if account else [])
        ]
        if account and account.local_row:
            rows.append(
                {
                    "xdatUsername": login,
                    "authMethod": "localdb",
                    "authUser": login,
                }
            )
        return httpx.Response(200, json=rows)

    def _account_roles(self, login: str) -> httpx.Response:
        account = self.accounts.get(login)
        if account is None:
            return httpx.Response(200, content=b"")
        return httpx.Response(200, json=sorted(account.all_roles()))

    def _put(self, login: str, role: str) -> httpx.Response:
        if login not in self.accounts:
            return httpx.Response(404)
        self.accounts[login].roles.add(role)
        return httpx.Response(200, content=b"")

    def _delete(self, login: str, role: str) -> httpx.Response:
        account = self.accounts.get(login)
        if account is None:
            return httpx.Response(404)
        if role == "Administrator" and self.refuse_admin_removal:
            return httpx.Response(self.refuse_admin_removal)
        if role in account.old_roles:
            # XNAT saves the account when it removes a row of the older role table.
            account.old_roles.discard(role)
            self._saved(account)
        else:
            account.roles.discard(role)
        return httpx.Response(200, content=b"")

    def _profile(self, login: str) -> dict:
        account = self.accounts[login]
        first, last, email = account.names
        return {
            "username": login,
            "firstName": first,
            "lastName": last,
            "email": email,
            "enabled": account.enabled,
            "verified": account.verified,
            "lastModified": account.last_modified,
        }

    def _account(self, login: str) -> httpx.Response:
        if login not in self.accounts:
            return httpx.Response(500, text="An error occurred initializing the user")
        return httpx.Response(200, json=self._profile(login))

    def _profiles(self) -> httpx.Response:
        """XNAT's profile query joins the auth table: an account without an
        auth row is left out."""
        return httpx.Response(
            200,
            json=[
                self._profile(login)
                for login, account in self.accounts.items()
                if account.links or account.local_row
            ],
        )

    def _put_flag(self, login: str, name: str, flag: str) -> httpx.Response:
        """XNAT saves only a changed flag; it answers 200 with no body."""
        account = self.accounts[login]
        if getattr(account, name) != (flag == "true"):
            setattr(account, name, flag == "true")
            self._saved(account)
        return httpx.Response(200, content=b"")

    def _create(self) -> httpx.Response:
        """In the order of XNAT's validateUser: names, email and login (400),
        an existing login (409), the authorization (400). The account is saved
        before its auth link; a link whose Keycloak username another account
        holds fails (500) and leaves the account without an auth row."""
        user = json.loads(self.body)
        login, auth = user["username"], user["authorization"]
        if not (
            VALID_LOGIN.fullmatch(login)
            and VALID_EMAIL.fullmatch(user["email"])
            and all(
                user[k].strip() and VALID_NAME.fullmatch(user[k])
                for k in ("firstName", "lastName")
            )
        ):
            return httpx.Response(400, text="Invalid user")
        if login in self.accounts:
            return httpx.Response(409, text="The resource already exists.")
        if (auth["authMethod"], auth["authMethodId"]) != ("openid", "keycloak"):
            return httpx.Response(400, text="Invalid authorization information")
        account = self._saved(
            Account(
                enabled=user["enabled"],
                verified=user["verified"],
                local_row=False,
                names=(user["firstName"], user["lastName"], user["email"]),
            )
        )
        self.accounts[login] = account
        link = ("openid", "keycloak", auth["authUser"])
        if self.fail_link_save or any(link in a.links for a in self.accounts.values()):
            return httpx.Response(500, text="Error occurred creating user")
        account.links.append(link)
        return httpx.Response(201, json=self._profile(login))

    def _logins(self) -> httpx.Response:
        return httpx.Response(
            200, json=[] if self.empty_login_list else sorted(self.accounts)
        )

    def _setting(self, name: str) -> httpx.Response:
        value = self.settings[name]
        body = json.dumps(value) if self.json_string_settings else value
        return httpx.Response(
            200, content=body.encode(), headers={"Content-Type": "application/json"}
        )


# --- fake Keycloak ------------------------------------------------------


@dataclass
class KcUser:
    id: str
    enabled: bool = True
    # createdTimestamp: epoch milliseconds.
    created: int = 0
    first_name: str = "Pat"
    last_name: str = "Doe"
    email: str = ""


class FakeKeycloak:
    def __init__(
        self, clock: FakeClock | None = None, requests: list[str] | None = None
    ) -> None:
        self.clock = clock
        self.requests = [] if requests is None else requests
        self.writers = Writers()
        self.unexpected: list[str] = []
        self.read_timeouts: dict[str, float | None] = {}
        self.users: dict[str, KcUser] = {}
        self.groups: dict[str, str] = {}
        self.members: dict[str, set[str]] = {}
        self.secret = KC_SECRET
        self.tokens: set[str] = set()
        self.token_ids = itertools.count(1)
        self.expires_in: object = 300
        self.default_max = 100
        self.faults = Faults()
        self.log: list[tuple[str, str]] = []
        self._ids = itertools.count(1)
        for path in (SCOUT_USER, SCOUT_ADMIN):
            self.add_group(path)

    # seeding
    def add_group(self, path: str) -> None:
        self.groups[path] = f"g{next(self._ids)}"
        self.members[path] = set()

    def drop_group(self, path: str) -> None:
        del self.groups[path]
        del self.members[path]

    def add_user(self, username: str, *groups: str, enabled: bool = True) -> None:
        self.users.setdefault(
            username,
            KcUser(
                f"u{next(self._ids)}",
                enabled,
                created=wall_ms(self.clock),
                email=f"{username}@example.org",
            ),
        )
        self.users[username].enabled = enabled
        for group in groups:
            self.members[group].add(username)

    def leave(self, username: str, group: str) -> None:
        self.members[group].discard(username)

    def delete_user(self, username: str) -> None:
        del self.users[username]
        for members in self.members.values():
            members.discard(username)

    def calls(self, fragment: str) -> int:
        return sum(1 for _, p in self.log if fragment in p)

    def before(self, method: str, pattern: str, action: Callable[[], None]) -> None:
        """Also between two member pages: `pattern` sees the query."""
        self.writers.add(method, pattern, action)

    # transport
    def __call__(self, request: httpx.Request) -> httpx.Response:
        target = request.url.raw_path.decode()
        raw, _, raw_query = target.partition("?")
        query = {k: v[0] for k, v in parse_qs(raw_query).items()}
        path = unquote(raw)
        self.writers.run(request.method, target)
        self.log.append((request.method, path))
        self.requests.append(f"KEYCLOAK {request.method} {target}")
        self.read_timeouts[path] = request.extensions["timeout"]["read"]
        fault = self.faults.match(request)
        if fault is not None:
            return fault
        if path == "/realms/scout/protocol/openid-connect/token":
            return self._token(request)
        if (
            request.headers.get("authorization", "").removeprefix("Bearer ")
            not in self.tokens
        ):
            return httpx.Response(401)
        return self._route(raw, query)

    def _token(self, request: httpx.Request) -> httpx.Response:
        form = parse_qs(request.content.decode())
        if form.get("client_secret") != [self.secret]:
            return httpx.Response(401, json={"error": "unauthorized_client"})
        token = f"t{next(self.token_ids)}"
        self.tokens.add(token)
        body = {"access_token": token}
        if self.expires_in is not None:
            body["expires_in"] = self.expires_in
        return httpx.Response(200, json=body)

    def _route(self, path: str, query: dict[str, str]) -> httpx.Response:
        prefix = "/admin/realms/scout"
        assert path.startswith(prefix), path
        rest = path[len(prefix) :]
        first, size = int(query.get("first", 0)), int(
            query.get("max", self.default_max)
        )
        if rest == "/groups":
            rows = [
                {"id": gid, "name": p[1:], "path": p}
                for p, gid in sorted(self.groups.items())
                if p.count("/") == 1
            ]
            return httpx.Response(200, json=rows[first : first + size])
        match = re.fullmatch(r"/groups/([^/]+)/members", rest)
        if match:
            path_of = {gid: p for p, gid in self.groups.items()}[
                unquote(match.group(1))
            ]
            rows = [self._brief(u) for u in sorted(self.members[path_of])]
            return httpx.Response(200, json=rows[first : first + size])
        if rest == "/users":
            # Keycloak lower-cases the search value; without exact=true it
            # matches substrings, sorted by username, one default page.
            name = query["username"].lower()
            if query.get("exact") == "true":
                found = [u for u in sorted(self.users) if u == name]
            else:
                found = [u for u in sorted(self.users) if name in u]
            rows = [self._brief(u) for u in found]
            return httpx.Response(200, json=rows[first : first + size])
        match = re.fullmatch(r"/users/([^/]+)/groups", rest)
        if match:
            user_id = unquote(match.group(1))
            name = next((u for u, kc in self.users.items() if kc.id == user_id), None)
            if name is None:
                return httpx.Response(404)
            rows = [
                {"id": gid, "path": p}
                for p, gid in sorted(self.groups.items())
                if name in self.members[p]
            ]
            return httpx.Response(200, json=rows[first : first + size])
        self.unexpected.append(path)
        raise AssertionError(f"unexpected Keycloak call {path}")

    def _brief(self, username: str) -> dict:
        """Keycloak leaves out a name or email that is not set."""
        user = self.users[username]
        profile = {
            "firstName": user.first_name,
            "lastName": user.last_name,
            "email": user.email,
        }
        return {
            "id": user.id,
            "username": username,
            "enabled": user.enabled,
            "createdTimestamp": user.created,
            **{k: v for k, v in profile.items() if v},
        }


# --- the world ----------------------------------------------------------


@dataclass
class World:
    xnat: FakeXnat
    kc: FakeKeycloak
    clock: FakeClock
    tuning: Tuning
    tmp: object
    requests: list[str]
    mappings: tuple[RoleMapping, ...] = (ADMIN,)
    dry_run: bool = False
    _worker: Worker | None = None
    metrics: Metrics | None = None
    mode: AccountSyncMode = AccountSyncMode.OFF

    def xnat_client(self) -> Xnat:
        path = self.tmp / "xnat-password"
        path.write_text(XNAT_PASSWORD)
        return Xnat(
            "http://xnat:8080",
            OWN,
            path,
            self.tuning,
            self.clock,
            httpx.MockTransport(self.xnat),
        )

    def kc_client(self) -> Keycloak:
        path = self.tmp / "kc-secret"
        path.write_text(KC_SECRET)
        return Keycloak(
            "http://kc:8080",
            "scout",
            "svc",
            path,
            self.tuning,
            self.clock,
            httpx.MockTransport(self.kc),
        )

    @property
    def worker(self) -> Worker:
        if self._worker is None:
            if self.xnat.defined is None:
                self.xnat.defined = CORE_ROLES | {m.role for m in self.mappings}
            self._worker = self.new_worker()
        return self._worker

    def new_worker(self) -> Worker:
        """A worker on both fakes; `metrics` becomes the new worker's."""
        self.metrics = Metrics(
            [m.role for m in self.mappings],
            account_sync=self.mode is not AccountSyncMode.OFF,
        )
        return Worker(
            self.mappings,
            self.dry_run,
            self.xnat_client(),
            self.kc_client(),
            self.tuning,
            self.clock,
            self.metrics,
            self.mode,
        )

    def settle(self, max_steps: int = 500) -> None:
        """Run steps until nothing is due before the next Keycloak check."""
        self.step_until(lambda wait: wait > 0, max_steps=max_steps)

    def step_until(
        self,
        predicate: Callable[[float], bool],
        worker: Worker | None = None,
        max_steps: int = 500,
    ) -> None:
        """Step `worker` (default the World's) until `predicate` is true of a
        step's return value."""
        worker = worker or self.worker
        for _ in range(max_steps):
            if predicate(worker.step()):
                return
        raise AssertionError("condition not reached")

    def tick(self, seconds: float | None = None) -> None:
        """Advance to the next Keycloak check and settle."""
        self.clock.advance(self.tuning.check_interval if seconds is None else seconds)
        self.settle()

    def later(self, seconds: float = 1) -> None:
        """Move the clock on."""
        self.clock.advance(seconds)

    def people(self, *persons: Person) -> None:
        """The Keycloak users, then a second later their XNAT accounts."""
        for person in persons:
            self.kc.add_user(person.user, *person.groups)
            if not person.profile:
                kc_user = self.kc.users[person.user]
                kc_user.first_name = kc_user.last_name = kc_user.email = ""
        self.later()
        for person in persons:
            if person.account is None:
                continue
            account = self.xnat.add(person.xnat_login, user=person.user)
            if person.account == "no-row":
                account.links.clear()
                account.local_row = False
            account.enabled = person.account != "disabled"
            account.verified = person.account != "unverified"

    def play(self, *steps: Callable[[World], None]) -> None:
        """A scripted run: each step changes a fake or calls `World.tick`."""
        for step in steps:
            step(self)

    def samples(self, name: str) -> dict[str, float]:
        """One metric family as {"label=value,...": value}."""
        found: dict[str, float] = {}
        for line in self.metrics.render().decode().splitlines():
            series, _, value = line.rpartition(" ")
            metric_name, _, label_text = series.partition("{")
            if line.startswith("#") or metric_name != (
                f"scout_xnat_role_reconciler_{name}"
            ):
                continue
            labels = sorted(re.findall(r'(\w+)="([^"]*)"', label_text))
            found[",".join(f"{k}={v}" for k, v in labels)] = float(value)
        return found

    def metric(self, name: str, **labels: str) -> float | None:
        text = self.metrics.render().decode()
        for line in text.splitlines():
            if line.startswith("#"):
                continue
            series, _, value = line.rpartition(" ")
            metric_name, _, label_text = series.partition("{")
            if metric_name != f"scout_xnat_role_reconciler_{name}":
                continue
            found = dict(re.findall(r'(\w+)="([^"]*)"', label_text))
            if all(found.get(k) == v for k, v in labels.items()):
                return float(value)
        return None


def no_unexpected_calls(world: World) -> None:
    """The worker catches every exception in a step, so a fake's
    AssertionError alone cannot fail a test; this check runs after each one."""
    calls = world.xnat.unexpected + world.kc.unexpected
    if calls:
        pytest.fail(f"unexpected calls to a fake: {calls}")


def expect_requests(world: World, *lines: str) -> None:
    """The requests both fakes answered since the last call, in order."""
    assert world.requests == list(lines)
    world.requests.clear()


def make_world(path: object) -> World:
    clock, requests = FakeClock(), []
    return World(
        FakeXnat(clock, requests),
        FakeKeycloak(clock, requests),
        clock,
        Tuning(xnat_request_delay=0.1),
        path,
        requests,
    )


@pytest.fixture
def world(tmp_path) -> Iterator[World]:
    world = make_world(tmp_path)
    yield world
    no_unexpected_calls(world)


def json_body(response: httpx.Response) -> object:
    return json.loads(response.content)
