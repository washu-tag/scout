"""The XNAT client against the fake: session, classification, parsing, pacing."""

import json

import httpx2 as httpx
import pytest

from conftest import OWN, XNAT_PASSWORD
from scout_xnat_role_reconciler.errors import (
    AccessRefused,
    BadResponse,
    RequestFailed,
    SigninFailed,
    SigninRejected,
    Unavailable,
)
from scout_xnat_role_reconciler.xnat import Xnat, session_id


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
