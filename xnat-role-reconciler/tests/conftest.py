"""Stateful fakes of XNAT and Keycloak behind `httpx.MockTransport`, and builders.

The fakes copy the behaviour the reconciler depends on:
XNAT answers an unknown login's roles with an empty body, removes from
the old role table first, answers 400 for a badly formed login, and opens a
new session for every Basic request; Keycloak pages member lists and returns
profile fields. Any endpoint the reconciler is not meant to call fails the
test, and every request is logged so a test can assert what was *not* sent.
"""

from __future__ import annotations

import base64
import itertools
import json
import re
from collections.abc import Iterator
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
    Change,
    MappingCheck,
    RoleMapping,
    UserFacts,
)
from scout_xnat_role_reconciler.state import InMemoryCopy
from scout_xnat_role_reconciler.tuning import Tuning
from scout_xnat_role_reconciler.worker import Worker
from scout_xnat_role_reconciler.xnat import Xnat

OWN = "xnat-role-reconciler"
XNAT_PASSWORD = "xnat-secret"
KC_SECRET = "kc-secret"
VALID_LOGIN = re.compile(r"[a-zA-Z][a-zA-Z0-9_\-'.]{0,63}")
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


# --- fake XNAT ----------------------------------------------------------


@dataclass
class Account:
    roles: set[str] = field(default_factory=set)
    old_roles: set[str] = field(default_factory=set)
    links: list[tuple[str, str, str]] = field(default_factory=list)
    enabled: bool = True
    verified: bool = True

    def all_roles(self) -> set[str]:
        return self.roles | self.old_roles


class FakeXnat:
    def __init__(self) -> None:
        self.unexpected: list[str] = []
        self.read_timeouts: dict[str, float | None] = {}
        self.accounts: dict[str, Account] = {
            "admin": Account({"Administrator"}),
            OWN: Account({"Administrator", "non_expiring"}),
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
        account = Account(set(roles), set(old), links)
        self.accounts[login] = account
        return account

    def roles_of(self, login: str) -> set[str]:
        return self.accounts[login].all_roles()

    def writes(self) -> list[tuple[str, str]]:
        return [(m, p) for m, p in self.log if m in ("PUT", "DELETE")]

    def reads(self, fragment: str) -> int:
        return sum(1 for m, p in self.log if m == "GET" and fragment in p)

    def expire_sessions(self) -> None:
        self.sessions.clear()

    # transport
    def __call__(self, request: httpx.Request) -> httpx.Response:
        raw, _, query = request.url.raw_path.decode().partition("?")
        self.log.append((request.method, unquote(raw)))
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
            ("GET", r"/xapi/users", self._logins),
            ("GET", r"/xapi/users/(?P<login>[^/]+)", self._account),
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
        if account:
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
            account.old_roles.discard(role)
        else:
            account.roles.discard(role)
        return httpx.Response(200, content=b"")

    def _account(self, login: str) -> httpx.Response:
        if login not in self.accounts:
            return httpx.Response(500, text="An error occurred initializing the user")
        return httpx.Response(
            200, json={"username": login, "enabled": self.accounts[login].enabled}
        )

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


class FakeKeycloak:
    def __init__(self) -> None:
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
        self.users.setdefault(username, KcUser(f"u{next(self._ids)}", enabled))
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

    # transport
    def __call__(self, request: httpx.Request) -> httpx.Response:
        raw, _, raw_query = request.url.raw_path.decode().partition("?")
        query = {k: v[0] for k, v in parse_qs(raw_query).items()}
        path = unquote(raw)
        self.log.append((request.method, path))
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
        user = self.users[username]
        return {
            "id": user.id,
            "username": username,
            "enabled": user.enabled,
            "email": f"{username}@example.org",
            "firstName": "Pat",
        }


# --- the world ----------------------------------------------------------


@dataclass
class World:
    xnat: FakeXnat
    kc: FakeKeycloak
    clock: FakeClock
    tuning: Tuning
    tmp: object
    mappings: tuple[RoleMapping, ...] = (ADMIN,)
    dry_run: bool = False
    _worker: Worker | None = None
    metrics: Metrics | None = None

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
            self.metrics = Metrics([m.role for m in self.mappings])
            self._worker = Worker(
                self.mappings,
                self.dry_run,
                self.xnat_client(),
                self.kc_client(),
                self.tuning,
                self.clock,
                self.metrics,
            )
        return self._worker

    def settle(self, max_steps: int = 500) -> None:
        """Run steps until nothing is due before the next Keycloak check."""
        for _ in range(max_steps):
            wait = self.worker.step()
            if wait > 0:
                return
        raise AssertionError("worker did not settle")

    def tick(self, seconds: float | None = None) -> None:
        """Advance to the next Keycloak check and settle."""
        self.clock.advance(self.tuning.check_interval if seconds is None else seconds)
        self.settle()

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


@pytest.fixture
def world(tmp_path) -> Iterator[World]:
    world = World(
        FakeXnat(),
        FakeKeycloak(),
        FakeClock(),
        Tuning(xnat_request_delay=0.1),
        tmp_path,
    )
    yield world
    no_unexpected_calls(world)


def json_body(response: httpx.Response) -> object:
    return json.loads(response.content)
