"""The endpoint contract asserted against the fakes.

`contract_cases.py` holds the answers of XNAT and Keycloak, so a passing run
means the fakes answer as those services do. The account-sync cases also run
against the real XNAT and Keycloak with CONTRACT_REAL=1, XNAT_URL,
XNAT_ADMIN_PASSWORD, KC_URL, KC_ADMIN_PASSWORD, and KUBECTL and
XNAT_NAMESPACE for the SQL setups; they change data, so only on a throwaway install.
XNAT_URL must reach XNAT's Service directly, for example
`kubectl port-forward -n xnat svc/<XNAT service> 8080:80` with
XNAT_URL=http://localhost:8080, because Scout's ingress sends every request
that is not a bearer request through oauth2-proxy, which refuses the
runner's Basic sign-in and session cookie.
"""

import base64
import os
import secrets
import shlex
import subprocess
import time

import httpx2 as httpx
import pytest

from conftest import (
    KC_SECRET,
    OWN,
    XNAT_PASSWORD,
    FakeClock,
    FakeKeycloak,
    FakeXnat,
    wall_ms,
)
from contract_cases import (
    KC_ACCOUNT_CASES,
    KC_BRIEF_MEMBER_FIELDS,
    KC_BRIEF_USER_FIELDS,
    KC_SEARCH_CASES,
    SESSION_CASES,
    XNAT_CASES,
    XNAT_SEQUENCE_CASES,
    SequenceCase,
    create,
)
from scout_xnat_role_reconciler.model import SCOUT_ADMIN
from scout_xnat_role_reconciler.xnat import NoCookies, session_id

ROLE = "CustomFormManager"


@pytest.fixture
def fx() -> FakeXnat:
    return FakeXnat()


@pytest.fixture
def xnat(fx) -> httpx.Client:
    return httpx.Client(
        base_url="http://xnat",
        transport=httpx.MockTransport(fx),
        follow_redirects=False,
    )


def basic() -> dict[str, str]:
    return {
        "Authorization": "Basic "
        + base64.b64encode(f"{OWN}:{XNAT_PASSWORD}".encode()).decode()
    }


def sid(response: httpx.Response) -> str:
    return response.headers["set-cookie"].split(";")[0].split("=", 1)[1]


def session(xnat: httpx.Client) -> dict[str, str]:
    return {
        "Cookie": f"JSESSIONID={sid(xnat.get('/xapi/siteConfig/buildInfo', headers=basic()))}"
    }


def check_auth_rows(rows: list[dict], linked: bool) -> None:
    local = [r for r in rows if r.get("authMethod") == "localdb"]
    assert len(local) == 1 and "authMethodId" not in local[0]
    links = [r for r in rows if r.get("authMethod") != "localdb"]
    assert [(r.get("authMethod"), r.get("authMethodId")) for r in links] == (
        [("openid", "keycloak")] if linked else []
    )
    assert all(isinstance(r.get("authUser"), str) and r["authUser"] for r in rows)
    assert {r.get("xdatUsername") for r in rows} == {"t-contract"}


def check_body(rule: str, response: httpx.Response) -> None:
    if rule == "empty":
        assert response.content.strip() == b""
    elif rule == "json-list":
        assert isinstance(response.json(), list)
    elif rule == "json-empty-list":
        assert response.json() == []
    elif rule == "raw-login":
        assert response.headers.get("content-type", "").startswith("application/json")
        assert response.text.strip() and not response.text.startswith('"')
    elif rule in ("local-auth", "keycloak-link"):
        check_auth_rows(response.json(), linked=rule == "keycloak-link")
    elif rule == "site-roles":
        groups = [g for entry in response.json() for g in entry["groups"]]
        roles = {g["id"] for g in groups if g.get("isRole") is True}
        assert "role:Administrator" in roles
        assert all(r.startswith("role:") for r in roles)


@pytest.mark.parametrize(
    ("case_id", "setup", "method", "path", "status", "body"),
    XNAT_CASES,
    ids=[c[0] for c in XNAT_CASES],
)
def test_xnat_contract(fx, xnat, case_id, setup, method, path, status, body):
    if setup.startswith("account"):
        fx.add("t-contract", user="t-kc-user" if setup == "account+link" else None)
    if setup == "account+role":
        fx.accounts["t-contract"].roles.add(ROLE)
    if setup == "roles":
        fx.defined = {"Administrator", ROLE}
    response = xnat.request(
        method,
        path.format(login="t-contract", missing="t-nobody"),
        headers=session(xnat),
    )
    assert response.status_code == status
    check_body(body, response)


@pytest.mark.parametrize(
    ("case_id", "cookie", "status"), SESSION_CASES, ids=[c[0] for c in SESSION_CASES]
)
def test_session_contract(xnat, case_id, cookie, status):
    """401 with a new session cookie, never a redirect."""
    headers = {"Cookie": f"JSESSIONID={cookie}"} if cookie else {}
    response = xnat.get("/xapi/users", headers=headers)
    assert response.status_code == status
    assert "location" not in response.headers


def test_basic_sign_in_refused_for_an_unknown_login(xnat):
    headers = {"Authorization": "Basic " + base64.b64encode(b"t-nobody:x").decode()}
    response = xnat.get("/xapi/siteConfig/buildInfo", headers=headers)
    assert response.status_code == 401


def test_basic_without_cookie_opens_a_new_session(xnat):
    first = sid(xnat.get("/xapi/siteConfig/buildInfo", headers=basic()))
    assert sid(xnat.get("/xapi/siteConfig/buildInfo", headers=basic())) != first


def test_two_role_rows_need_two_deletes(fx, xnat):
    """The first DELETE removes only the old-table row."""
    fx.add("t-two", ROLE, old=(ROLE,))
    headers = session(xnat)
    xnat.delete(f"/xapi/users/t-two/roles/{ROLE}", headers=headers)
    assert ROLE in xnat.get("/xapi/users/t-two/roles", headers=headers).json()
    xnat.delete(f"/xapi/users/t-two/roles/{ROLE}", headers=headers)
    assert ROLE not in xnat.get("/xapi/users/t-two/roles", headers=headers).json()


def kc_session(fk: FakeKeycloak) -> tuple[httpx.Client, dict[str, str]]:
    kc = httpx.Client(base_url="http://kc", transport=httpx.MockTransport(fk))
    token = kc.post(
        "/realms/scout/protocol/openid-connect/token",
        data={
            "grant_type": "client_credentials",
            "client_id": "svc",
            "client_secret": KC_SECRET,
        },
    ).json()
    return kc, {"Authorization": f"Bearer {token['access_token']}"}


@pytest.mark.parametrize(
    ("case_id", "value", "exact", "expected"),
    KC_SEARCH_CASES,
    ids=[c[0] for c in KC_SEARCH_CASES],
)
def test_keycloak_user_search_contract(case_id, value, exact, expected):
    fk = FakeKeycloak()
    fk.add_user("t-contract-ann", SCOUT_ADMIN)
    fk.add_user("t-contract-joann")
    kc, headers = kc_session(fk)
    params = {"username": value, "briefRepresentation": "true"}
    if exact:
        params["exact"] = "true"
    rows = kc.get("/admin/realms/scout/users", params=params, headers=headers).json()
    assert [r["username"] for r in rows] == expected
    assert all(KC_BRIEF_USER_FIELDS <= r.keys() for r in rows)


def test_keycloak_member_rows_and_unknown_user_contract():
    fk = FakeKeycloak()
    fk.add_user("t-contract-ann", SCOUT_ADMIN)
    kc, headers = kc_session(fk)
    members = kc.get(
        f"/admin/realms/scout/groups/{fk.groups[SCOUT_ADMIN]}/members",
        params={"briefRepresentation": "true"},
        headers=headers,
    ).json()
    assert all(KC_BRIEF_MEMBER_FIELDS <= m.keys() for m in members)
    unknown = kc.get("/admin/realms/scout/users/not-a-real-id/groups", headers=headers)
    assert unknown.status_code == 404


def test_keycloak_default_page_email_and_subgroup_paths():
    fk = FakeKeycloak()
    fk.add_group(f"{SCOUT_ADMIN}/sub")
    for i in range(105):
        fk.add_user(f"m{i:03}", SCOUT_ADMIN)
    fk.add_user("ann", SCOUT_ADMIN, f"{SCOUT_ADMIN}/sub")
    kc = httpx.Client(base_url="http://kc", transport=httpx.MockTransport(fk))
    token = kc.post(
        "/realms/scout/protocol/openid-connect/token",
        data={
            "grant_type": "client_credentials",
            "client_id": "svc",
            "client_secret": KC_SECRET,
        },
    ).json()
    assert token["expires_in"] == 300
    headers = {"Authorization": f"Bearer {token['access_token']}"}
    members = kc.get(
        f"/admin/realms/scout/groups/{fk.groups[SCOUT_ADMIN]}/members", headers=headers
    ).json()
    assert len(members) == 100 and "email" in members[0]
    user = kc.get(
        "/admin/realms/scout/users",
        params={"username": "ann", "exact": "true"},
        headers=headers,
    ).json()[0]
    paths = {
        g["path"]
        for g in kc.get(
            f"/admin/realms/scout/users/{user['id']}/groups", headers=headers
        ).json()
    }
    assert paths == {SCOUT_ADMIN, f"{SCOUT_ADMIN}/sub"}


# --- account sync (ADR 0049): fakes, and with CONTRACT_REAL=1 the real services

REAL = os.environ.get("CONTRACT_REAL") == "1"
TIMEOUT = 30.0
NEAR_NOW_MS = 120_000


def fill(value, names: dict[str, str]):
    """`value` with every placeholder of every string replaced."""
    if isinstance(value, str):
        return value.format(**names)
    if isinstance(value, dict):
        return {k: fill(v, names) for k, v in value.items()}
    return value


class FakeTarget:
    """Both fakes on one FakeClock; a wait moves the clock one second."""

    real = False

    def __init__(self) -> None:
        self.clock = FakeClock()
        self.fx = FakeXnat(self.clock)
        self.fk = FakeKeycloak(self.clock)
        self.xnat = httpx.Client(
            base_url="http://xnat", transport=httpx.MockTransport(self.fx)
        )
        self.xnat_headers = session(self.xnat)
        self.kc, self.kc_headers = kc_session(self.fk)
        self.admin = OWN
        self.logins: list[str] = []

    def names(self) -> dict[str, str]:
        return names("fake")

    def wait(self) -> None:
        self.clock.advance(1)

    def now_ms(self) -> int:
        return wall_ms(self.clock)

    def remove_auth_rows(self, login: str) -> None:
        account = self.fx.accounts[login]
        account.links.clear()
        account.local_row = False

    def add_kc_user(self, user: str, group: str, last_name: bool) -> str:
        self.fk.add_group(group)
        self.fk.add_user(user, group)
        if not last_name:
            self.fk.users[user].last_name = ""
        return self.fk.groups[group]

    def cleanup(self) -> None:
        return None


class RealTarget:
    """The real XNAT and Keycloak under test, as XNAT's `admin` and Keycloak's
    master-realm `admin`; SQL runs through psql in the XNAT database pod, as
    `xnat_sql` of tests/xnat/reconciler-smoke.sh does."""

    real = True

    def __init__(self) -> None:
        self.admin = "admin"
        self.xnat = httpx.Client(
            base_url=os.environ["XNAT_URL"], timeout=TIMEOUT, cookies=NoCookies()
        )
        signin = self.xnat.get(
            "/xapi/siteConfig/buildInfo",
            auth=(self.admin, os.environ["XNAT_ADMIN_PASSWORD"]),
        )
        sid = session_id(signin)
        assert signin.status_code == 200 and sid, signin.status_code
        self.xnat_headers = {"Cookie": f"JSESSIONID={sid}"}
        kc_url = os.environ["KC_URL"].rstrip("/")
        token = httpx.post(
            f"{kc_url}/realms/master/protocol/openid-connect/token",
            data={
                "grant_type": "password",
                "client_id": "admin-cli",
                "username": "admin",
                "password": os.environ["KC_ADMIN_PASSWORD"],
            },
            timeout=TIMEOUT,
        ).json()["access_token"]
        self.kc = httpx.Client(base_url=kc_url, timeout=TIMEOUT)
        self.kc_headers = {"Authorization": f"Bearer {token}"}
        self.created: list[tuple[str, str]] = []
        self.logins: list[str] = []
        self.projects: list[str] = []

    def names(self) -> dict[str, str]:
        return names(secrets.token_hex(4))

    def wait(self) -> None:
        time.sleep(1)

    def now_ms(self) -> int:
        return int(time.time() * 1000)

    def sql(self, statement: str) -> None:
        kubectl = shlex.split(os.environ.get("KUBECTL", "kubectl"))
        namespace = os.environ.get("XNAT_NAMESPACE", "xnat")
        pod = run(
            [
                *kubectl,
                "get",
                "pod",
                "-n",
                namespace,
                "-l",
                "cnpg.io/cluster=xnat-postgres,cnpg.io/instanceRole=primary",
                "-o",
                "name",
            ]
        ).strip()
        assert pod, "no primary pod of the XNAT PostgreSQL cluster"
        run(
            [
                *kubectl,
                "exec",
                "-n",
                namespace,
                pod,
                "-c",
                "postgres",
                "--",
                "psql",
                "-v",
                "ON_ERROR_STOP=1",
                "-qtA",
                "-d",
                "xnat",
                "-c",
                statement,
            ]
        )

    def remove_auth_rows(self, login: str) -> None:
        self.sql(f"DELETE FROM xhbm_xdat_user_auth WHERE xdat_username = '{login}'")

    def user_sql(self, login: str, statement: str) -> None:
        """XNAT reads xdat:user from xs_item_cache; XnatHttpUtils.java:47 clears it the same way."""
        self.sql(statement)
        self.sql(
            "DELETE FROM xs_item_cache WHERE contents LIKE"
            f" 'Item:(0(xdat:user)((login:string)=({login})%'"
        )

    def clear_enabled(self, login: str) -> None:
        self.user_sql(
            login, f"UPDATE xdat_user SET enabled = NULL WHERE login = '{login}'"
        )

    def add_old_role(self, login: str) -> None:
        self.user_sql(
            login,
            "INSERT INTO xdat_r_xdat_role_type_assign_xdat_user"
            " (xdat_user_xdat_user_id, xdat_role_type_role_name)"
            f" SELECT xdat_user_id, 'DataManager' FROM xdat_user WHERE login = '{login}'",
        )

    def add_kc_user(self, user: str, group: str, last_name: bool) -> str:
        realm = "/admin/realms/scout"
        answer = self.kc.post(
            f"{realm}/groups", json={"name": group[1:]}, headers=self.kc_headers
        )
        assert answer.status_code == 201, answer.status_code
        group_id = answer.headers["location"].rsplit("/", 1)[1]
        self.created.append(("groups", group_id))
        profile = {"firstName": "Pat", "email": f"{user}@example.org"}
        if last_name:
            profile["lastName"] = "Doe"
        answer = self.kc.post(
            f"{realm}/users",
            json={"username": user, "enabled": True, **profile},
            headers=self.kc_headers,
        )
        assert answer.status_code == 201, answer.status_code
        user_id = answer.headers["location"].rsplit("/", 1)[1]
        self.created.append(("users", user_id))
        answer = self.kc.put(
            f"{realm}/users/{user_id}/groups/{group_id}", headers=self.kc_headers
        )
        assert answer.status_code == 204, answer.status_code
        return group_id

    def cleanup(self) -> None:
        """Disable the run's XNAT accounts first (XNAT cannot delete an
        account), then delete its project and its Keycloak users and groups.
        Each call runs whatever the others did; the teardown then fails naming
        what was left."""
        calls = [
            (self.xnat, "PUT", f"/xapi/users/{login}/enabled/false", self.xnat_headers)
            for login in self.logins
        ]
        calls += [
            (
                self.xnat,
                "DELETE",
                f"/data/projects/{project}?removeFiles=true",
                self.xnat_headers,
            )
            for project in self.projects
        ]
        calls += [
            (self.kc, "DELETE", f"/admin/realms/scout/{kind}/{item}", self.kc_headers)
            for kind, item in self.created
        ]
        left = []
        for client, method, path, headers in calls:
            try:
                status = client.request(method, path, headers=headers).status_code
            except Exception as exc:
                status = type(exc).__name__
            if not isinstance(status, int) or not 200 <= status < 300:
                left.append(f"{method} {path}: {status}")
        if left:
            pytest.fail("cleanup left: " + "; ".join(left))


def run(command: list[str]) -> str:
    """stdout of `command`; a failure names the exit status and the start of
    stderr, never stdout, which can carry rows."""
    try:
        return subprocess.run(
            command, check=True, capture_output=True, timeout=TIMEOUT
        ).stdout.decode()
    except subprocess.CalledProcessError as exc:
        stderr = exc.stderr[:300].decode(errors="replace")
        pytest.fail(f"{command[0]} exit {exc.returncode}: {stderr}")


def names(suffix: str) -> dict[str, str]:
    return {
        "login": f"t-sync-{suffix}",
        "login2": f"t-sync-{suffix}-2",
        "login3": f"t-sync-{suffix}-3",
        "user": f"t-sync-kc-{suffix}",
        "user2": f"t-sync-kc-{suffix}-2",
        "missing": f"t-sync-none-{suffix}",
        "project": f"tsync{suffix}",
        "group": f"/t-sync-{suffix}",
    }


@pytest.fixture(params=["fake", "real"] if REAL else ["fake"])
def target(request):
    made = FakeTarget() if request.param == "fake" else RealTarget()
    yield made
    made.cleanup()


def send(target, method: str, path: str, json_body=None) -> httpx.Response:
    response = target.xnat.request(
        method, path, json=json_body, headers=target.xnat_headers
    )
    if method == "POST" and response.status_code == 201:
        target.logins.append(json_body["username"])
    return response


def setup_accounts(target, setup: str, n: dict[str, str]) -> None:
    linked = [("{login}", "{user}")]
    if setup == "three":
        linked += [("{login2}", "{user2}"), ("{login3}", "{user}-3")]
    if setup != "none":
        for login, user in linked:
            body = fill(create(login, user), n)
            assert send(target, "POST", "/xapi/users", body).status_code == 201
    clear = {
        "disabled": [("{login}", "enabled")],
        "unverified": [("{login}", "verified")],
        "three": [("{login2}", "enabled"), ("{login3}", "verified")],
    }
    for login, name in clear.get(setup, []):
        path = fill(f"/xapi/users/{login}/{name}/false", n)
        assert send(target, "PUT", path).status_code == 200
    if setup == "no-auth-row":
        target.remove_auth_rows(n["login"])
    if setup == "old-role":
        target.add_old_role(n["login"])
    if setup == "null-enabled":
        target.clear_enabled(n["login"])
    if setup == "project":
        path = fill("/data/projects/{project}", n)
        assert send(target, "PUT", path).status_code in (200, 201)
        target.projects.append(n["project"])


def rows_of(body: object, login: str) -> list[dict]:
    return [r for r in body if r.get("username") == login]


def check(ok: bool, status: int, field: str, value: object) -> None:
    """Fails naming the status and the compared field only: an answer body can
    carry names and emails, and pytest would print it."""
    if not ok:
        pytest.fail(f"status {status}: {field} = {value!r}")


def check_account_body(target, rule: str, response: httpx.Response, n) -> None:
    status = response.status_code
    if rule in ("any", "caller-profile") and status != 200:
        return
    if rule == "empty":
        empty = not response.content.strip()
        check(empty, status, "empty body", empty)
        return
    body = response.json() if rule != "any" else None
    if rule == "json-empty-list":
        check(body == [], status, "empty list", body == [])
    elif rule == "keycloak-link-only":
        links = [
            (
                r.get("xdatUsername"),
                r.get("authMethod"),
                r.get("authMethodId"),
                r.get("authUser"),
            )
            for r in body
        ]
        expected = [(n["login"], "openid", "keycloak", n["user"])]
        check(links == expected, status, "auth rows", links)
    elif rule == "account-flags":
        found = (body["username"], body["enabled"], body["verified"])
        check(found == (n["login"], True, True), status, "flags", found)
        kind = type(body["lastModified"]).__name__
        check(kind == "int", status, "lastModified type", kind)
    elif rule == "profiles-three":
        expected = {
            n["login"]: (True, True, "int"),
            n["login2"]: (False, True, "int"),
            n["login3"]: (True, False, "int"),
        }
        found = {
            r["username"]: (
                r["enabled"],
                r["verified"],
                type(r["lastModified"]).__name__,
            )
            for r in body
            if r.get("username") in expected
        }
        check(found == expected, status, "flags", found)
    elif rule == "profiles-login-disabled":
        found = [(r["enabled"], r["verified"]) for r in rows_of(body, n["login"])]
        check(found == [(False, True)], status, "flags", found)
    elif rule == "profiles-omit-login":
        listed = bool(rows_of(body, n["login"]))
        check(not listed, status, "login listed", listed)
    elif rule == "near-now":
        offset = body["lastModified"] - target.now_ms()
        check(abs(offset) <= NEAR_NOW_MS, status, "lastModified - now (ms)", offset)
    elif rule == "caller-profile":
        login = body["username"]
        check(login == target.admin, status, "username", login)


def last_modified(response: httpx.Response, login: str) -> int:
    body = response.json()
    row = body if isinstance(body, dict) else rows_of(body, login)[0]
    return row["lastModified"]


@pytest.mark.parametrize(
    "case", XNAT_SEQUENCE_CASES, ids=[c.name for c in XNAT_SEQUENCE_CASES]
)
def test_xnat_account_contract(target, case: SequenceCase):
    if case.real_only and not target.real:
        pytest.skip("real XNAT only")
    n = target.names()
    setup_accounts(target, case.setup, n)
    kept = None
    for step in case.steps:
        target.wait()
        response = send(target, step.method, fill(step.path, n), fill(step.json, n))
        statuses = step.status if isinstance(step.status, tuple) else (step.status,)
        status = response.status_code
        check(status in statuses, status, f"{step.method} {step.path}", statuses)
        check_account_body(target, step.body, response, n)
        if step.capture:
            value = last_modified(response, n["login"])
            if step.capture == "same":
                check(value == kept, status, "lastModified (kept, now)", (kept, value))
            elif step.capture == "later":
                check(value > kept, status, "lastModified (kept, now)", (kept, value))
            kept = value


@pytest.mark.parametrize(
    ("case_id", "setup", "request_kind", "real_only"),
    KC_ACCOUNT_CASES,
    ids=[c[0] for c in KC_ACCOUNT_CASES],
)
def test_keycloak_account_contract(target, case_id, setup, request_kind, real_only):
    if real_only and not target.real:
        pytest.skip("real Keycloak only")
    n = target.names()
    group_id = target.add_kc_user(
        n["user"], n["group"], last_name=setup != "no-last-name"
    )
    realm = "/admin/realms/scout"
    search = {"username": n["user"], "exact": "true", "briefRepresentation": "true"}

    def get(path: str, params: dict) -> tuple[int, list[dict]]:
        answer = target.kc.get(
            f"{realm}{path}", params=params, headers=target.kc_headers
        )
        status = answer.status_code
        check(status == 200, status, f"GET {path}", status)
        return status, [r for r in answer.json() if r.get("username") == n["user"]]

    if request_kind == "rename":
        _, rows = get("/users", search)
        user_id = rows[0]["id"]
        answer = target.kc.put(
            f"{realm}/users/{user_id}",
            json={"username": f"{n['user']}-renamed"},
            headers=target.kc_headers,
        )
        check(answer.status_code == 400, answer.status_code, "rename", "refused")
        status, rows = get("/users", search)
        kept = [r["id"] for r in rows] == [user_id]
        check(kept, status, "id kept", kept)
        return
    if request_kind == "members":
        status, rows = get(
            f"/groups/{group_id}/members", {"briefRepresentation": "true"}
        )
    else:
        status, rows = get("/users", search)
    check(len(rows) == 1, status, "rows", len(rows))
    row = rows[0]
    kind = type(row["createdTimestamp"]).__name__
    check(kind == "int", status, "createdTimestamp type", kind)
    present = tuple(bool(row.get(k)) for k in ("firstName", "lastName", "email"))
    if setup == "names":
        check(all(present), status, "names and email set", present)
    else:
        shape = ("lastName" in row, present[0])
        check(shape == (False, True), status, "lastName key, firstName set", shape)
