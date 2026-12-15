"""The endpoint contract asserted against the fakes.

`contract_cases.py` holds answers recorded from a real XNAT, so a passing run
means the fakes answer as XNAT and Keycloak answered.
"""

import base64

import httpx2 as httpx
import pytest

from conftest import KC_SECRET, OWN, XNAT_PASSWORD, FakeKeycloak, FakeXnat
from contract_cases import (
    KC_BRIEF_MEMBER_FIELDS,
    KC_BRIEF_USER_FIELDS,
    KC_SEARCH_CASES,
    SESSION_CASES,
    XNAT_CASES,
)
from scout_xnat_role_reconciler.model import SCOUT_ADMIN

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
