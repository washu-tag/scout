"""The XNAT client against the fake: session, classification, parsing, pacing."""

import json

import httpx2 as httpx
import pytest

from conftest import OWN, XNAT_PASSWORD, expect_requests
from scout_xnat_role_reconciler.errors import (
    AccessRefused,
    BadResponse,
    ReconcilerError,
    RequestFailed,
    SigninFailed,
    SigninRejected,
    Unavailable,
)
from scout_xnat_role_reconciler.model import AccountFlags, AuthRows
from scout_xnat_role_reconciler.xnat import Xnat, create_body, session_id


@pytest.fixture
def client(world):
    world.xnat.add("u1", "Administrator", user="ann")
    return world.xnat_client()


def test_signs_in_once_and_sends_the_session_in_a_cookie_header(world, client):
    client.account_roles("u1")
    client.account_roles("u1")
    assert world.xnat.reads("buildInfo") == 1
    assert len(world.xnat.sessions) == 1


def test_secure_cookie_over_http_is_still_sent(world, client):
    """XNAT marks JSESSIONID Secure behind https; the header carries it anyway."""
    assert client.holders("Administrator") == {"admin", OWN, "u1"}


def test_expired_session_signs_in_again_once(world, client):
    """XNAT answers 401 with a new JSESSIONID, never a redirect."""
    client.account_roles("u1")
    world.xnat.expire_sessions()
    assert client.account_roles("u1") == {"Administrator"}
    assert world.xnat.reads("buildInfo") == 2


def test_signin_carries_no_cookie_that_xnat_set_earlier(world, client, monkeypatch):
    """XNAT sets a JSESSIONID without `Secure` on a 401; a Basic request that
    carried it would not be sure to open a new session."""
    signin, cookies = world.xnat._signin, []

    def spy(request):
        cookies.append(request.headers.get("cookie"))
        return signin(request)

    monkeypatch.setattr(world.xnat, "_signin", spy)
    client.account_roles("u1")
    world.xnat.expire_sessions()
    client.account_roles("u1")
    assert cookies == [None, None]


def test_session_lost_twice_is_a_rejected_signin(world, client):
    world.xnat.faults.add("GET", "/roles$", 401, times=2)
    with pytest.raises(SigninRejected):
        client.account_roles("u1")


@pytest.mark.parametrize("status", [401, 403])
def test_signin_refused(world, client, status):
    world.xnat.faults.add("GET", "buildInfo", status)
    with pytest.raises(SigninRejected) as exc:
        client.account_roles("u1")
    assert exc.value.status == status


def test_403_on_a_list_read_with_a_valid_session_is_access_refused(world, client):
    client.account_roles("u1")
    world.xnat.faults.add("GET", "/xapi/users$", 403)
    with pytest.raises(AccessRefused) as exc:
        client.logins()
    assert (exc.value.call, exc.value.status) == ("logins", 403)
    assert world.xnat.reads("buildInfo") == 1


@pytest.mark.parametrize(
    "method, call",
    [
        ("GET", lambda c: c.account_roles("u1")),
        ("GET", lambda c: c.auth_links("u1")),
        ("PUT", lambda c: c.grant("u1", "Administrator")),
        ("DELETE", lambda c: c.remove("u1", "Administrator")),
    ],
    ids=["account_roles", "auth_links", "grant", "remove"],
)
def test_403_on_one_account_fails_only_that_request(world, client, method, call):
    client.account_roles("u1")
    world.xnat.faults.add(method, "/u1", 403)
    with pytest.raises(RequestFailed) as exc:
        call(client)
    assert exc.value.status == 403
    assert not isinstance(exc.value, AccessRefused)


def test_wrong_password_is_rejected(world, client):
    world.xnat.password = "other"
    with pytest.raises(SigninRejected):
        client.logins()


def test_signin_without_session_id_fails(world, client, monkeypatch):
    world.xnat.faults.add("GET", "buildInfo", 200)
    with pytest.raises(SigninFailed):
        client.logins()


@pytest.mark.parametrize("status", [500, 404, 302])
def test_signin_answered_with_an_error_fails(world, client, status):
    """Even when the answer sets a session cookie."""
    world.xnat._signin = lambda request: httpx.Response(
        status, headers={"set-cookie": "JSESSIONID=abc; Path=/"}
    )
    with pytest.raises(SigninFailed) as exc:
        client.logins()
    assert exc.value.status == status


@pytest.mark.parametrize(
    "content", ["", "   "], ids=["empty-password", "blank-password"]
)
def test_unusable_password_file(world, tmp_path, content):
    path = tmp_path / "pw"
    path.write_text(content)
    from scout_xnat_role_reconciler.xnat import Xnat

    client = Xnat(
        "http://xnat",
        OWN,
        path,
        world.tuning,
        world.clock,
        httpx.MockTransport(world.xnat),
    )
    with pytest.raises(SigninFailed):
        client.logins()


def test_missing_password_file(world, tmp_path):
    from scout_xnat_role_reconciler.xnat import Xnat

    client = Xnat(
        "http://xnat",
        OWN,
        tmp_path / "absent",
        world.tuning,
        world.clock,
        httpx.MockTransport(world.xnat),
    )
    with pytest.raises(SigninFailed):
        client.logins()


def test_rotated_password_is_read_at_the_next_signin(world, client, tmp_path):
    client.logins()
    world.xnat.password = "rotated"
    (world.tmp / "xnat-password").write_text("rotated")
    world.xnat.expire_sessions()
    assert OWN in client.logins()


@pytest.mark.parametrize(
    ("answer", "error"),
    [
        (httpx.ConnectError("refused"), Unavailable),
        (httpx.ReadTimeout("slow"), Unavailable),
        (502, Unavailable),
        (503, Unavailable),
        (504, Unavailable),
        (404, RequestFailed),
        (409, RequestFailed),
        (500, RequestFailed),
    ],
    ids=[
        "transport",
        "timeout",
        "502",
        "503",
        "504",
        "404",
        "409",
        "500",
    ],
)
def test_classification(world, client, answer, error):
    client.logins()
    world.xnat.faults.add("GET", "/xapi/users$", answer)
    with pytest.raises(error):
        client.logins()


def test_error_carries_no_body(world, client):
    client.logins()
    world.xnat.faults.add("GET", "/xapi/users$", 500)
    with pytest.raises(RequestFailed) as exc:
        client.logins()
    assert "secret" not in str(exc.value) and "example.org" not in str(exc.value)


def test_malformed_json_is_bad_response(world, client):
    client.logins()
    world.xnat.faults.add("GET", "/xapi/users$", 200)
    with pytest.raises(BadResponse):
        client.logins()


def test_too_deeply_nested_json_is_bad_response(world, client, monkeypatch):
    monkeypatch.setattr(
        world.xnat, "_logins", lambda: httpx.Response(200, content=b"[" * 100_000)
    )
    with pytest.raises(BadResponse):
        client.logins()


@pytest.mark.parametrize(
    "body", [{"a": 1}, ["x", 5]], ids=["not-a-list", "non-string-item"]
)
def test_list_shapes(world, client, body):
    route = world.xnat._logins
    world.xnat._logins = lambda: httpx.Response(200, json=body)
    with pytest.raises(BadResponse):
        client.logins()
    world.xnat._logins = route


def test_holders_drop_null(world, client):
    world.xnat.null_holder = True
    assert None not in client.holders("Administrator")


def test_account_roles_of_unknown_login_is_empty(client):
    assert client.account_roles("nobody") == frozenset()


def test_auth_links_keep_keycloak_rows_only(world, client):
    world.xnat.accounts["u1"].links.append(("openid", "other-idp", "zed"))
    assert client.auth_links("u1") == {"ann"}
    assert client.auth_links("nobody") == frozenset()


@pytest.mark.parametrize(
    "body",
    [
        {"x": 1},
        ["row"],
        [
            {
                "xdatUsername": "u1",
                "authMethod": "openid",
                "authMethodId": "keycloak",
                "authUser": "",
            }
        ],
        [{"authMethod": "localdb", "authUser": "u1"}],
        [{"xdatUsername": "u", "authMethod": "localdb", "authUser": "u"}],
    ],
    ids=[
        "not-a-list",
        "row-not-object",
        "empty-auth-user",
        "no-account-name",
        "another-accounts-row",
    ],
)
def test_auth_link_shapes(world, client, body):
    world.xnat._auth_details = lambda login, slash="": httpx.Response(200, json=body)
    with pytest.raises(BadResponse):
        client.auth_links("u1")


@pytest.mark.parametrize("ending", ["json", "xml"])
def test_login_ending_like_a_format_reads_its_own_links(world, client, ending):
    world.xnat.add("u1", user="ann")
    world.xnat.add(f"u1.{ending}")
    assert client.auth_links(f"u1.{ending}") == frozenset()
    assert client.auth_links("u1") == {"ann"}


def test_bad_login_answers_400(client):
    with pytest.raises(RequestFailed) as exc:
        client.auth_links("1abc")
    assert exc.value.status == 400


@pytest.mark.parametrize(
    "json_string", [False, True], ids=["raw-text-json-content-type", "json-string"]
)
def test_site_setting_formats(world, client, json_string):
    """XNAT answers a site setting as raw text under a JSON content type."""
    world.xnat.json_string_settings = json_string
    world.xnat.settings["primaryAdminUsername"] = " boss "
    assert client.site_setting("primaryAdminUsername") == "boss"


@pytest.mark.parametrize(
    "value", ["", "1bad", "a b"], ids=["empty", "invalid-login", "space"]
)
def test_site_setting_rejects_unusable_values(world, client, value):
    world.xnat.settings["receivedFileUser"] = value
    with pytest.raises(BadResponse):
        client.site_setting("receivedFileUser")


def test_site_setting_non_string_json(world, client):
    world.xnat._setting = lambda name: httpx.Response(200, json=5)
    with pytest.raises(BadResponse):
        client.site_setting("receivedFileUser")


def test_grant_and_remove_ignore_the_empty_body(world, client):
    client.grant("u1", "Custom Role")
    assert "Custom Role" in world.xnat.roles_of("u1")
    client.remove("u1", "Custom Role")
    assert "Custom Role" not in world.xnat.roles_of("u1")


def test_path_segments_are_quoted(world, client):
    client.grant("u1", "a/../b")
    assert ("PUT", "/xapi/users/u1/roles/a/../b") in world.xnat.log
    assert "a/../b" in world.xnat.roles_of("u1")


def test_grant_to_unknown_login_fails(client):
    with pytest.raises(RequestFailed) as exc:
        client.grant("nobody", "Administrator")
    assert exc.value.status == 404


def test_pacing_waits_between_requests(world, client):
    client.logins()
    client.logins()
    assert world.clock.slept and max(world.clock.slept) == pytest.approx(0.1)


def test_session_id_parsing():
    response = httpx.Response(
        200, headers=[("Set-Cookie", "other=1"), ("Set-Cookie", "JSESSIONID=; Path=/")]
    )
    assert session_id(response) is None
    assert (
        session_id(
            httpx.Response(200, headers={"Set-Cookie": "JSESSIONID=abc; Secure"})
        )
        == "abc"
    )


def test_user_agent_and_no_redirects(client):
    seen = []
    transport = client._http._transport
    handler = transport.handler

    def wrapped(request):
        seen.append(request.headers["user-agent"])
        return handler(request)

    transport.handler = wrapped
    client.logins()
    assert seen and all(
        agent.startswith("scout-xnat-role-reconciler/") for agent in seen
    )
    assert client._http.follow_redirects is False


def text_plain(body) -> httpx.Response:
    return httpx.Response(
        200, content=json.dumps(body).encode(), headers={"content-type": "text/plain"}
    )


def test_defined_roles_read_from_the_feature_groups(world, client):
    world.xnat.defined = {"Administrator", "CustomFormManager"}
    assert client.defined_roles() == {"Administrator", "CustomFormManager"}
    assert ("GET", "/data/services/features") in world.xnat.log


def test_defined_roles_ignore_groups_that_are_not_roles(world, client):
    world.xnat._features = lambda: text_plain(
        [
            {"groups": [{"isRole": "true", "id": "role:Fake"}]},
            {"groups": None},
            {"groups": [{"isRole": True, "id": "role:Administrator"}]},
        ]
    )
    assert client.defined_roles() == {"Administrator"}


@pytest.mark.parametrize(
    "body",
    [
        {"groups": []},
        ["entry"],
        [{"groups": ["g"]}],
        [{"groups": 5}],
        [{"groups": True}],
        [{"groups": {"isRole": True, "id": "role:Administrator"}}],
        [{"groups": [{"isRole": False, "id": "other"}]}],
        [{}],
        [{"groups": [{"isRole": True, "id": 5}]}],
        [{"groups": [{"isRole": True, "id": "Administrator"}]}],
    ],
    ids=[
        "not-a-list",
        "entry-not-object",
        "group-not-object",
        "groups-number",
        "groups-boolean",
        "groups-object",
        "no-role-group",
        "no-groups",
        "id-not-string",
        "id-without-prefix",
    ],
)
def test_defined_roles_shapes(world, client, body):
    world.xnat._features = lambda: text_plain(body)
    with pytest.raises(BadResponse):
        client.defined_roles()


def test_request_timeouts(world, client):
    world.xnat.defined = {"Administrator"}
    client.holders("Administrator")
    client.account_roles("u1")
    client.defined_roles()
    timeouts = world.xnat.read_timeouts
    assert timeouts["/xapi/users/roles/Administrator"] == world.tuning.xnat_list_timeout
    assert timeouts["/data/services/features"] == world.tuning.xnat_list_timeout
    assert timeouts["/xapi/users/u1/roles"] == world.tuning.xnat_account_timeout
    assert timeouts["/xapi/siteConfig/buildInfo"] == world.tuning.xnat_account_timeout


def test_each_request_is_observed(world):
    seen = []
    path = world.tmp / "xnat-password"
    path.write_text(XNAT_PASSWORD)
    client = Xnat(
        "http://xnat:8080",
        OWN,
        path,
        world.tuning,
        world.clock,
        httpx.MockTransport(world.xnat),
        observe=lambda service, call, seconds: seen.append((service, call)),
    )
    client.holders("Administrator")
    assert ("xnat", "holders") in seen


def test_password_fingerprint_follows_the_file(world, tmp_path):
    path = tmp_path / "pw"
    client = Xnat("http://xnat", OWN, path, world.tuning, world.clock)
    assert client.password_fingerprint() is None
    path.write_text("one")
    first = client.password_fingerprint()
    path.write_text("two")
    assert first and client.password_fingerprint() not in (None, first)


def authed(world, client):
    """A signed-in client and an empty request list."""
    client.logins()
    world.xnat.requests.clear()
    return client


@pytest.mark.parametrize(
    ("setup", "login", "expected"),
    [
        pytest.param(
            lambda x: None,
            "u1",
            AuthRows(frozenset({"ann"}), True),
            id="link-and-local-row",
        ),
        pytest.param(
            lambda x: x.add("loc"),
            "loc",
            AuthRows(frozenset(), True),
            id="local-row-only",
        ),
        pytest.param(
            lambda x: x.accounts["u1"].links.append(("openid", "other-idp", "zed")),
            "u1",
            AuthRows(frozenset({"ann"}), True),
            id="other-provider-row",
        ),
        pytest.param(
            lambda x: setattr(x.accounts["u1"], "local_row", False),
            "u1",
            AuthRows(frozenset({"ann"}), True),
            id="link-only",
        ),
        pytest.param(
            lambda x: None, "nobody", AuthRows(frozenset(), False), id="no-row"
        ),
    ],
)
def test_auth_rows(world, client, setup, login, expected):
    setup(world.xnat)
    authed(world, client)
    assert client.auth_rows(login) == expected
    expect_requests(world, f"XNAT GET /xapi/users/authDetails/{login}/")


def test_auth_rows_shape(world, client):
    world.xnat._auth_details = lambda login, slash="": httpx.Response(200, json=["row"])
    with pytest.raises(BadResponse) as exc:
        client.auth_rows("u1")
    assert exc.value.call == "auth_links"


ACCOUNT_BODY = {"username": "u1", "enabled": True, "verified": True, "lastModified": 7}


@pytest.mark.parametrize(
    ("body", "expected"),
    [
        pytest.param(ACCOUNT_BODY, AccountFlags(True, True, 7), id="flags"),
        pytest.param(
            {**ACCOUNT_BODY, "enabled": False, "verified": False},
            AccountFlags(False, False, 7),
            id="disabled-unverified",
        ),
        *(
            pytest.param(
                {**ACCOUNT_BODY, "lastModified": value},
                AccountFlags(True, True, None),
                id=f"last-modified-{name}",
            )
            for name, value in (
                ("missing", None),
                ("text", "2026-01-01"),
                ("bool", True),
                ("float", 7.5),
            )
        ),
        pytest.param(
            {**ACCOUNT_BODY, "enabled": "true"}, BadResponse, id="enabled-text"
        ),
        pytest.param(
            {k: v for k, v in ACCOUNT_BODY.items() if k != "verified"},
            BadResponse,
            id="verified-missing",
        ),
        pytest.param(
            {**ACCOUNT_BODY, "username": "u2"}, BadResponse, id="another-account"
        ),
        pytest.param([ACCOUNT_BODY], BadResponse, id="not-an-object"),
    ],
)
def test_account(world, client, body, expected):
    world.xnat._account = lambda login, slash="": httpx.Response(
        200,
        json=(
            {k: v for k, v in body.items() if v is not None}
            if isinstance(body, dict)
            else body
        ),
    )
    if expected is BadResponse:
        with pytest.raises(BadResponse) as exc:
            client.account("u1")
        assert exc.value.call == "account"
    else:
        assert client.account("u1") == expected


def test_account_against_the_fake(world, client):
    world.later()
    world.xnat.accounts["u1"].enabled = False
    world.xnat.add("u1.json")
    authed(world, client)
    assert (client.account("u1"), client.account("u1.json")) == (
        AccountFlags(False, True, world.xnat.accounts["u1"].last_modified),
        AccountFlags(True, True, world.xnat.accounts["u1.json"].last_modified),
    )
    expect_requests(world, "XNAT GET /xapi/users/u1/", "XNAT GET /xapi/users/u1.json/")
    assert (
        world.xnat.read_timeouts["/xapi/users/u1/"] == world.tuning.xnat_account_timeout
    )


def test_account_of_an_unknown_login(client):
    with pytest.raises(RequestFailed) as exc:
        client.account("nobody")
    assert (exc.value.call, exc.value.status) == ("account", 500)


def test_profiles_against_the_fake(world, client):
    world.xnat.add("norow").local_row = False
    world.xnat.accounts["u1"].verified = False
    authed(world, client)
    assert client.profiles() == {
        login: AccountFlags(a.enabled, a.verified, a.last_modified)
        for login, a in world.xnat.accounts.items()
        if login != "norow"
    }
    expect_requests(world, "XNAT GET /xapi/users/profiles")
    assert (
        world.xnat.read_timeouts["/xapi/users/profiles"]
        == world.tuning.xnat_list_timeout
    )


@pytest.mark.parametrize(
    ("row", "expected"),
    [
        pytest.param(ACCOUNT_BODY, {"u1": AccountFlags(True, True, 7)}, id="row"),
        pytest.param(
            {k: v for k, v in ACCOUNT_BODY.items() if k != "lastModified"},
            {"u1": AccountFlags(True, True, None)},
            id="last-modified-missing",
        ),
        pytest.param(
            {**ACCOUNT_BODY, "username": "1u"}, {}, id="invalid-login-skipped"
        ),
        pytest.param({**ACCOUNT_BODY, "username": 5}, {}, id="login-not-text-skipped"),
        pytest.param(
            {k: v for k, v in ACCOUNT_BODY.items() if k != "enabled"},
            {},
            id="enabled-missing-skipped",
        ),
        pytest.param(
            {**ACCOUNT_BODY, "verified": 1}, {}, id="verified-not-bool-skipped"
        ),
        pytest.param("u1", BadResponse, id="row-not-an-object"),
    ],
)
def test_profiles(world, client, row, expected):
    world.xnat._profiles = lambda: httpx.Response(200, json=[row])
    if expected is BadResponse:
        with pytest.raises(BadResponse) as exc:
            client.profiles()
        assert exc.value.call == "profiles"
    else:
        assert client.profiles() == expected


def test_profiles_not_a_list(world, client):
    world.xnat._profiles = lambda: httpx.Response(200, json={"u1": ACCOUNT_BODY})
    with pytest.raises(BadResponse):
        client.profiles()


CREATE_ARGS = ("nu", "nu@site.org", "Ann", "Lee", "a@x.org")


def account_state(fake, login):
    a = fake.accounts[login]
    return (a.links, a.enabled, a.verified, a.local_row, a.names)


LINK = [("openid", "keycloak", "ann")]
NAMES = ("Pat", "Doe", "pat@example.org")


@pytest.mark.parametrize(
    ("write", "line", "login", "expected"),
    [
        pytest.param(
            lambda c: c.create(*CREATE_ARGS),
            "XNAT POST /xapi/users",
            "nu",
            (
                [("openid", "keycloak", "nu@site.org")],
                True,
                True,
                False,
                ("Ann", "Lee", "a@x.org"),
            ),
            id="create",
        ),
        pytest.param(
            lambda c: c.set_enabled("u1", False),
            "XNAT PUT /xapi/users/u1/enabled/false",
            "u1",
            (LINK, False, True, True, NAMES),
            id="set-enabled-false",
        ),
        pytest.param(
            lambda c: c.set_enabled("u1", True),
            "XNAT PUT /xapi/users/u1/enabled/true",
            "u1",
            (LINK, True, True, True, NAMES),
            id="set-enabled-true",
        ),
        pytest.param(
            lambda c: c.set_verified("u1", False),
            "XNAT PUT /xapi/users/u1/verified/false",
            "u1",
            (LINK, True, False, True, NAMES),
            id="set-verified-false",
        ),
        pytest.param(
            lambda c: c.set_verified("a/b", True),
            "XNAT PUT /xapi/users/a%2Fb/verified/true",
            "a/b",
            ([], True, True, True, NAMES),
            id="login-quoted",
        ),
    ],
)
def test_writes(world, client, write, line, login, expected):
    world.xnat.add("a/b").verified = False
    authed(world, client)
    assert write(client) is None
    expect_requests(world, line)
    assert account_state(world.xnat, login) == expected


def test_create_request(world, client):
    sent = capture(client)
    client.create(*CREATE_ARGS)
    request = sent[-1]
    assert (
        request.headers["content-type"],
        json.loads(request.content),
        request.extensions["timeout"]["read"],
    ) == (
        "application/json",
        create_body(*CREATE_ARGS),
        world.tuning.xnat_account_timeout,
    )
    assert create_body(*CREATE_ARGS) == {
        "username": "nu",
        "firstName": "Ann",
        "lastName": "Lee",
        "email": "a@x.org",
        "enabled": True,
        "verified": True,
        "authorization": {
            "type": "default",
            "authUser": "nu@site.org",
            "authMethod": "openid",
            "authMethodId": "keycloak",
            "failedLoginAttempts": 0,
        },
    }


def capture(client) -> list[httpx.Request]:
    sent: list[httpx.Request] = []
    transport = client._http._transport
    handler = transport.handler

    def wrapped(request):
        sent.append(request)
        return handler(request)

    transport.handler = wrapped
    return sent


def test_json_body_resent_after_lost_session(world, client):
    authed(world, client)
    sent = capture(client)
    world.xnat.expire_sessions()
    client.create(*CREATE_ARGS)
    expect_requests(
        world,
        "XNAT POST /xapi/users",
        "XNAT GET /xapi/siteConfig/buildInfo",
        "XNAT POST /xapi/users",
    )
    assert sent[0].content == sent[2].content
    assert json.loads(sent[2].content) == create_body(*CREATE_ARGS)


@pytest.mark.parametrize(
    ("status", "error"),
    [
        pytest.param(400, RequestFailed, id="400"),
        pytest.param(409, RequestFailed, id="409"),
        pytest.param(500, RequestFailed, id="500"),
        pytest.param(302, RequestFailed, id="302"),
        pytest.param(503, Unavailable, id="503"),
    ],
)
def test_create_answer(world, client, status, error):
    world.xnat.faults.add("POST", "/xapi/users$", status)
    with pytest.raises(error) as exc:
        client.create(*CREATE_ARGS)
    assert (exc.value.call, exc.value.status) == ("create", status)


@pytest.mark.parametrize(
    ("method", "call", "error"),
    [
        pytest.param("GET", lambda c: c.account("u1"), RequestFailed, id="account"),
        pytest.param("GET", lambda c: c.profiles(), AccessRefused, id="profiles"),
        pytest.param(
            "POST", lambda c: c.create(*CREATE_ARGS), AccessRefused, id="create"
        ),
        pytest.param(
            "PUT", lambda c: c.set_enabled("u1", False), AccessRefused, id="set_enabled"
        ),
        pytest.param(
            "PUT",
            lambda c: c.set_verified("u1", True),
            AccessRefused,
            id="set_verified",
        ),
    ],
)
def test_403(world, client, method, call, error):
    """A 403 to a write or the profile list means the reconciler lost
    Administrator; to one account's read, only that account is refused."""
    authed(world, client)
    world.xnat.faults.add(method, "/xapi/users", 403)
    with pytest.raises(ReconcilerError) as exc:
        call(client)
    assert (type(exc.value), exc.value.status) == (error, 403)


def test_another_writer_acts_before_the_request(world, client):
    """An XNAT site administrator disables the account just before the read;
    the action runs once."""

    def disable():
        world.xnat.accounts["u1"].enabled = False

    world.xnat.before("GET", r"/xapi/users/u1/$", disable)
    world.xnat.accounts["u1"].enabled = True
    first = client.account("u1")
    world.xnat.accounts["u1"].enabled = True
    assert (first.enabled, client.account("u1").enabled) == (False, True)
