"""The Keycloak client against the fake: token, paging, lookups, classification."""

import httpx2 as httpx
import pytest

from scout_xnat_role_reconciler.errors import BadResponse, RequestFailed, Unavailable
from scout_xnat_role_reconciler.keycloak import Keycloak
from scout_xnat_role_reconciler.model import SCOUT_ADMIN, SCOUT_USER, LiveUser
from scout_xnat_role_reconciler.tuning import Tuning


@pytest.fixture
def client(world):
    world.kc.add_user("ann", SCOUT_USER, SCOUT_ADMIN)
    return world.kc_client()


def gid(world, path=SCOUT_ADMIN):
    return world.kc.groups[path]


def test_token_is_cached_until_the_refresh_fraction(world, client):
    client.members(gid(world))
    client.members(gid(world))
    assert world.kc.calls("/token") == 1
    world.clock.advance(300 * 0.8 + 1)
    client.members(gid(world))
    assert world.kc.calls("/token") == 2


@pytest.mark.parametrize(
    "expires_in", [None, "soon"], ids=["missing-expires_in", "non-numeric-expires_in"]
)
def test_default_token_lifetime(world, client, expires_in):
    world.kc.expires_in = expires_in
    client.members(gid(world))
    world.clock.advance(60 * 0.8 + 1)
    client.members(gid(world))
    assert world.kc.calls("/token") == 2


def test_stale_token_gets_one_fresh_token(world, client):
    client.members(gid(world))
    world.kc.tokens.clear()
    assert client.members(gid(world)) == {"ann": True}
    assert world.kc.calls("/token") == 2


@pytest.mark.parametrize("status", [401, 403], ids=["401", "403"])
def test_refused_twice_is_an_outage(world, client, status):
    world.kc.faults.add("GET", "/members", status, times=2)
    with pytest.raises(Unavailable) as exc:
        client.members(gid(world))
    assert exc.value.status == status


@pytest.mark.parametrize("status", [401, 400], ids=["rotated-secret", "client-gone"])
def test_refused_token_is_an_outage(world, client, status):
    world.kc.faults.add("POST", "/token", status)
    with pytest.raises(Unavailable):
        client.members(gid(world))


@pytest.mark.parametrize("content", [None, ""], ids=["missing-secret", "empty-secret"])
def test_unusable_secret(world, tmp_path, content):
    path = tmp_path / "s"
    if content is not None:
        path.write_text(content)
    client = Keycloak(
        "http://kc",
        "scout",
        "svc",
        path,
        world.tuning,
        world.clock,
        httpx.MockTransport(world.kc),
    )
    with pytest.raises(Unavailable):
        client.top_level_groups()


@pytest.mark.parametrize(
    "body", [[], {"access_token": ""}], ids=["not-an-object", "empty-token"]
)
def test_bad_token_body(world, client, body):
    world.kc._token = lambda request: httpx.Response(200, json=body)
    with pytest.raises(BadResponse):
        client.top_level_groups()


@pytest.mark.parametrize(
    ("answer", "error"),
    [
        (httpx.ConnectError("down"), Unavailable),
        (503, Unavailable),
        (404, RequestFailed),
        (500, RequestFailed),
    ],
    ids=["transport", "503", "404", "500"],
)
def test_classification(world, client, answer, error):
    world.kc.faults.add("GET", "/members", answer)
    with pytest.raises(error):
        client.members(gid(world))


def test_top_level_groups(world, client):
    assert client.top_level_groups() == {
        SCOUT_USER: gid(world, SCOUT_USER),
        SCOUT_ADMIN: gid(world),
    }


@pytest.mark.parametrize(
    "count", [499, 500, 1201], ids=["short-page", "exact-page", "three-pages"]
)
def test_member_paging(world, client, count):
    for i in range(count - 1):
        world.kc.add_user(f"user{i:05}", SCOUT_ADMIN)
    assert len(client.members(gid(world))) == count
    assert world.kc.calls("/members") == count // 500 + 1


def test_repeated_page_is_bad_response(world, client):
    world.kc.add_user("bob", SCOUT_ADMIN)
    tuning = Tuning(member_page_size=1)
    client = world.kc_client()
    client._tuning = tuning
    route = world.kc._route
    world.kc._route = lambda path, query: route(path, {**query, "first": "0"})
    with pytest.raises(BadResponse):
        client.members(gid(world))


def test_page_cap_is_bad_response(world, client):
    world.kc.add_user("bob", SCOUT_ADMIN)
    client._tuning = Tuning(member_page_size=1, max_pages=1)
    with pytest.raises(BadResponse):
        client.members(gid(world))


@pytest.mark.parametrize(
    "body",
    [{"x": 1}, ["row"], [{"id": "1", "username": ""}]],
    ids=["not-a-list", "row-not-object", "missing-username"],
)
def test_member_shapes(world, client, body):
    world.kc._route = lambda path, query: httpx.Response(200, json=body)
    with pytest.raises(BadResponse):
        client.members(gid(world))


def test_members_report_enabled_and_drop_profile_fields(world, client):
    world.kc.add_user("dis", SCOUT_ADMIN, enabled=False)
    assert client.members(gid(world)) == {"ann": True, "dis": False}


def test_user_lookup(world, client):
    assert client.user("ann") == LiveUser(True, frozenset({SCOUT_USER, SCOUT_ADMIN}))
    assert client.user("nobody") is None


def test_user_enabled_reads_no_groups(world, client):
    world.kc.add_user("dis", enabled=False)
    before = world.kc.calls("/groups")
    assert client.user_enabled("ann") is True
    assert client.user_enabled("dis") is False
    assert client.user_enabled("nobody") is None
    assert world.kc.calls("/groups") == before


def test_user_enabled_shape(world, client):
    world.kc._route = lambda path, query: httpx.Response(200, json={"x": 1})
    with pytest.raises(BadResponse):
        client.user_enabled("ann")


def test_user_lookup_compares_exactly(world, client):
    route = world.kc._route
    world.kc._route = lambda path, query: (
        httpx.Response(200, json=[{"id": "x", "username": "ANN"}])
        if path.endswith("/users")
        else route(path, query)
    )
    assert client.user("ann") is None


def test_user_lookup_shape(world, client):
    world.kc._route = lambda path, query: httpx.Response(200, json={"x": 1})
    with pytest.raises(BadResponse):
        client.user("ann")


def test_user_ids_are_quoted(world, client):
    world.kc.users["ann"].id = "a/b"
    route = world.kc._route

    def spy(path, query):
        if "groups" in path and "/users/" in path:
            assert path.endswith("/users/a/b/groups")
            return httpx.Response(200, json=[{"id": "g", "path": SCOUT_ADMIN}])
        return route(path, query)

    world.kc._route = spy
    assert client.user("ann").paths == {SCOUT_ADMIN}


def test_no_profile_data_in_errors(world, client):
    world.kc.faults.add("GET", "/members", 500)
    with pytest.raises(RequestFailed) as exc:
        client.members(gid(world))
    assert "example.org" not in str(exc.value)
