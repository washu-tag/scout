"""The Keycloak client against the fake: token, paging, lookups, classification."""

import httpx2 as httpx
import pytest

from scout_xnat_role_reconciler.errors import BadResponse, RequestFailed, Unavailable
from scout_xnat_role_reconciler.account_rules import profile_digest
from scout_xnat_role_reconciler.keycloak import Keycloak
from scout_xnat_role_reconciler.model import SCOUT_ADMIN, SCOUT_USER, KcMember, LiveUser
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


def _users_answer(world, rows):
    route = world.kc._route
    world.kc._route = lambda path, query: (
        httpx.Response(200, json=rows)
        if path.endswith("/users")
        else route(path, query)
    )


@pytest.mark.parametrize(
    "rows",
    [
        ["ann"],
        [{"id": "x", "username": "ann"}],
        [{"id": "x", "username": "ann", "enabled": "true"}],
    ],
    ids=["row-not-object", "enabled-missing", "enabled-not-boolean"],
)
@pytest.mark.parametrize("lookup", ["user", "user_enabled"])
def test_unreadable_user_row_is_not_a_missing_user(world, client, rows, lookup):
    _users_answer(world, rows)
    with pytest.raises(BadResponse):
        getattr(client, lookup)("ann")


@pytest.mark.parametrize(
    "row",
    [{"id": "1", "username": "ann"}, {"id": "1", "username": "ann", "enabled": 1}],
    ids=["enabled-missing", "enabled-not-boolean"],
)
def test_member_without_a_readable_enabled_flag(world, client, row):
    world.kc._route = lambda path, query: httpx.Response(200, json=[row])
    with pytest.raises(BadResponse):
        client.members(gid(world))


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
    """The fake routes on the raw path, so an unquoted `/` is another path."""
    world.kc.users["ann"].id = "a/b"
    assert client.user("ann").paths == {SCOUT_USER, SCOUT_ADMIN}


def test_group_ids_are_quoted(world, client):
    gid_ = world.kc.groups.pop(SCOUT_ADMIN)
    world.kc.groups[SCOUT_ADMIN] = "g/" + gid_
    assert client.members("g/" + gid_) == {"ann": True}


def test_user_search_is_exact_past_one_page(world, client):
    """Without exact=true Keycloak matches substrings, one page of 100."""
    for i in range(100):
        world.kc.add_user(f"aann{i:03}")
    assert client.user_enabled("ann") is True
    assert client.user("ann") is not None


def test_request_timeout(world, client):
    client.members(gid(world))
    assert set(world.kc.read_timeouts.values()) == {world.tuning.keycloak_timeout}


def test_no_profile_data_in_errors(world, client):
    world.kc.faults.add("GET", "/members", 500)
    with pytest.raises(RequestFailed) as exc:
        client.members(gid(world))
    assert "example.org" not in str(exc.value)


FULL_ROW = {
    "id": "1",
    "username": "ann",
    "enabled": True,
    "createdTimestamp": 5,
    "firstName": "Ann",
    "lastName": "Lee",
    "email": "a@x.org",
}
ANN_DIGEST = profile_digest("Ann", "Lee", "a@x.org")[1]


@pytest.mark.parametrize(
    ("row", "expected"),
    [
        pytest.param(FULL_ROW, KcMember(True, 5, True, ANN_DIGEST), id="full-row"),
        pytest.param(
            {**FULL_ROW, "enabled": False},
            KcMember(False, 5, True, ANN_DIGEST),
            id="disabled",
        ),
        *(
            pytest.param(
                {**FULL_ROW, "createdTimestamp": value},
                KcMember(True, None, True, ANN_DIGEST),
                id=f"created-{name}",
            )
            for name, value in (("missing", None), ("bool", True), ("text", "5"))
        ),
        pytest.param(
            {k: v for k, v in FULL_ROW.items() if k != "lastName"},
            KcMember(True, 5, False, ""),
            id="last-name-missing",
        ),
        pytest.param(
            {**FULL_ROW, "email": ["a@x.org"]},
            KcMember(True, 5, False, ""),
            id="email-not-text",
        ),
        pytest.param({**FULL_ROW, "username": ""}, BadResponse, id="username-empty"),
        pytest.param({**FULL_ROW, "enabled": "true"}, BadResponse, id="enabled-text"),
    ],
)
def test_member_rows_parse(world, client, row, expected):
    world.kc._route = lambda path, query: httpx.Response(200, json=[row])
    if expected is BadResponse:
        with pytest.raises(BadResponse):
            client.member_rows(gid(world))
    else:
        assert client.member_rows(gid(world)) == {"ann": expected}


@pytest.mark.parametrize(
    "count", [499, 500, 1201], ids=["short-page", "exact-page", "three-pages"]
)
def test_member_rows_requests(world, count):
    """The requests and call names of `members`."""
    for i in range(count - 1):
        world.kc.add_user(f"user{i:05}", SCOUT_ADMIN)
    world.kc.add_user("ann", SCOUT_ADMIN)
    calls = []
    client = world.kc_client()
    client._observe = lambda service, call, seconds: calls.append((service, call))
    client.top_level_groups()
    sent = []
    for read in (client.members, client.member_rows):
        world.requests.clear()
        calls.clear()
        names = set(read(gid(world)))
        sent.append((list(world.requests), list(calls), names))
    assert sent[1] == sent[0]


ANN_CREATED = 1_700_001_000_000


@pytest.mark.parametrize(
    ("details", "names", "expected"),
    [
        pytest.param(
            False,
            False,
            LiveUser(
                True, frozenset({SCOUT_USER, SCOUT_ADMIN}), None, None, None, None
            ),
            id="neither",
        ),
        pytest.param(
            True,
            False,
            LiveUser(
                True,
                frozenset({SCOUT_USER, SCOUT_ADMIN}),
                ANN_CREATED,
                None,
                None,
                None,
            ),
            id="details",
        ),
        pytest.param(
            False,
            True,
            LiveUser(
                True,
                frozenset({SCOUT_USER, SCOUT_ADMIN}),
                None,
                "Pat",
                "Doe",
                "ann@example.org",
            ),
            id="names",
        ),
        pytest.param(
            True,
            True,
            LiveUser(
                True,
                frozenset({SCOUT_USER, SCOUT_ADMIN}),
                ANN_CREATED,
                "Pat",
                "Doe",
                "ann@example.org",
            ),
            id="details-and-names",
        ),
    ],
)
def test_user_reads(world, client, details, names, expected):
    """The keywords add values, never a request."""
    client.user("ann")
    world.requests.clear()
    client.user("ann")
    plain = list(world.requests)
    world.requests.clear()
    assert client.user("ann", details=details, names=names) == expected
    assert world.requests == plain


def test_user_values_that_are_not_text_or_numbers(world, client):
    _users_answer(
        world,
        [
            {
                "id": world.kc.users["ann"].id,
                "username": "ann",
                "enabled": True,
                "createdTimestamp": False,
                "firstName": 5,
                "email": None,
            }
        ],
    )
    assert client.user("ann", details=True, names=True) == LiveUser(
        True, frozenset({SCOUT_USER, SCOUT_ADMIN}), None, "", "", ""
    )


def test_live_user_repr_hides_names():
    text = repr(LiveUser(True, frozenset(), 1, "Ann", "Lee", "a@x.org"))
    assert ("Ann" in text, "Lee" in text, "a@x.org" in text) == (False, False, False)


def test_member_removed_between_pages_shifts_the_next_page(world, client):
    """Keycloak pages by offset: a member removed from page 1 before page 2 is
    read moves the first member of page 2 onto page 1 (ADR 0049 row S16)."""
    for i in range(500):
        world.kc.add_user(f"user{i:05}", SCOUT_ADMIN)
    world.kc.before(
        "GET", r"/members\?.*first=500", lambda: world.kc.leave("ann", SCOUT_ADMIN)
    )
    assert set(client.members(gid(world))) == {f"user{i:05}" for i in range(499)} | {
        "ann"
    }
