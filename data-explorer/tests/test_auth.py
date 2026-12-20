"""Sign-in and the session's tokens: the access-token checks, refresh and rotation, the code
flow's callback, and what each answer does to the session cookie."""

import asyncio
import base64
import hashlib
import time
from types import SimpleNamespace
from urllib.parse import parse_qs, urlsplit

import httpx
import jwt
import pytest
from cryptography.hazmat.primitives.asymmetric import rsa
from data_explorer_app.app import create_app
from data_explorer_app.auth import TokenVerifier, User
from data_explorer_app.oidc import (
    LOGIN_MAX_AGE,
    SESSION_COOKIE,
    SIGN_IN_STATUS,
    Cookies,
    OidcClient,
    SessionEnded,
    login_cookie_name,
    safe_return_path,
)
from data_explorer_app.settings import Settings
from fakexnat import mock_xnat
from fastapi import HTTPException
from fastapi.testclient import TestClient

SETTINGS = Settings(session_secret="s" * 32, client_secret="c" * 32)
ISSUER = SETTINGS.oidc_issuer
CLIENT = SETTINGS.client_id
KEY = rsa.generate_private_key(public_exponent=65537, key_size=2048)
OTHER_KEY = rsa.generate_private_key(public_exponent=65537, key_size=2048)
REFRESH = "refresh_token"
EXCHANGE = "urn:ietf:params:oauth:grant-type:token-exchange"
CODE = "authorization_code"


class Keys:
    """The realm's published keys, as PyJWKClient gives them."""

    def __init__(self, down=False):
        self.down = down

    def get_signing_key_from_jwt(self, token):
        if self.down:
            raise jwt.PyJWKClientConnectionError("unreachable")
        return SimpleNamespace(key=KEY.public_key())


def sign(key=KEY, **claims) -> str:
    return jwt.encode(
        {k: v for k, v in claims.items() if v is not None}, key, algorithm="RS256"
    )


def access(**changes) -> str:
    return sign(
        **{
            "iss": ISSUER,
            "exp": int(time.time()) + 300,
            "sub": "u-1",
            "azp": CLIENT,
            "typ": "Bearer",
            "preferred_username": "jsmith",
            **changes,
        }
    )


def id_token(nonce: str, /, **changes) -> str:
    return sign(
        **{
            "iss": ISSUER,
            "exp": int(time.time()) + 300,
            "sub": "u-1",
            "aud": CLIENT,
            "azp": CLIENT,
            "typ": "ID",
            "nonce": nonce,
            "preferred_username": "jsmith",
            "name": "Jane Smith",
            **changes,
        }
    )


def refused(status=400, error="invalid_grant") -> httpx.Response:
    return httpx.Response(status, json={"error": error})


class Keycloak:
    """The realm's token endpoint: an answer per grant, and every form it was sent."""

    def __init__(self, **answers):
        self.answers = answers
        self.forms: list[dict] = []
        self.sent: dict = {}

    async def __call__(self, request: httpx.Request) -> httpx.Response:
        form = {k: v[0] for k, v in parse_qs(request.content.decode()).items()}
        self.forms.append(form)
        await asyncio.sleep(0.01)
        answer = self.answers[form["grant_type"]]
        answer = answer(form) if callable(answer) else answer
        return (
            answer
            if isinstance(answer, httpx.Response)
            else httpx.Response(200, json=answer)
        )

    @property
    def transport(self) -> httpx.MockTransport:
        return httpx.MockTransport(self)


def oidc_for(keycloak: Keycloak, settings=SETTINGS) -> OidcClient:
    return OidcClient(settings, Keys(), keycloak.transport)


def raises(status: int, call) -> None:
    with pytest.raises(HTTPException) as exc:
        call()
    assert exc.value.status_code == status


# The access token's checks.


def verifier(keys=None) -> TokenVerifier:
    found = TokenVerifier(SETTINGS)
    found.jwks = keys or Keys()
    return found


def test_an_access_token_for_this_client_names_its_user():
    token = access()
    assert verifier().verify(token) == User("jsmith", token)


@pytest.mark.parametrize(
    "realm_access, roles",
    [
        ({"roles": ["legacy-xnat", 7]}, {"legacy-xnat"}),
        ({"roles": "legacy-xnat"}, set()),
        ("legacy-xnat", set()),
        (None, set()),
    ],
)
def test_an_access_token_names_the_realm_roles_its_scopes_brought(realm_access, roles):
    assert verifier().verify(access(realm_access=realm_access)).roles == roles


def test_sign_in_asks_for_the_legacy_xnat_scope():
    _, client = app_with(sign_in_keycloak())
    scopes = query_of(client.get("/auth/login")).get("scope", "").split()
    assert {"openid", "legacy-xnat"} <= set(scopes)


@pytest.mark.parametrize(
    "app_roles, xnat_roles, shown",
    [(["legacy-xnat"], [], True), ([], ["legacy-xnat"], False)],
)
def test_xnat_s_own_pages_follow_the_role_in_the_apps_own_token(
    app_roles, xnat_roles, shown
):
    keycloak = Keycloak(
        **{
            REFRESH: {
                "access_token": access(realm_access={"roles": app_roles}),
                "expires_in": 300,
            },
            EXCHANGE: {
                "access_token": access(aud="xnat", realm_access={"roles": xnat_roles}),
                "expires_in": 300,
            },
        }
    )
    assert signed_in_with(keycloak).get("/api/me").json()["legacyXnat"] is shown


@pytest.mark.parametrize(
    "changes",
    [
        {"azp": "another-client"},
        {"typ": "ID"},
        {"iss": "https://keycloak.example.org/realms/other"},
        {"exp": int(time.time()) - 120},
        {"preferred_username": ""},
        {"preferred_username": None},
        {"azp": None},
        {"typ": None},
        {"sub": None},
    ],
    ids=lambda c: ",".join(f"{k}={v}" for k, v in c.items()),
)
def test_an_access_token_of_another_kind_or_client_signs_the_user_out(changes):
    raises(SIGN_IN_STATUS, lambda: verifier().verify(access(**changes)))


def test_an_access_token_signed_by_another_key_signs_the_user_out():
    claims = jwt.decode(access(), options={"verify_signature": False})
    raises(SIGN_IN_STATUS, lambda: verifier().verify(sign(OTHER_KEY, **claims)))


def test_unreachable_signing_keys_are_an_outage_not_a_sign_out():
    raises(503, lambda: verifier(Keys(down=True)).verify(access()))


# Refresh, rotation and the per-session lock.


def test_a_refresh_rotates_the_token_and_the_old_one_keeps_working():
    renewed = {"access_token": "a1", "refresh_token": "rt2", "expires_in": 300}
    keycloak = Keycloak(**{REFRESH: renewed})
    oidc = oidc_for(keycloak)

    async def scenario():
        return [await oidc.access_token(rt) for rt in ("rt1", "rt1", "rt2")]

    assert asyncio.run(scenario()) == [("a1", "rt2"), ("a1", None), ("a1", None)]
    assert keycloak.forms == [{"grant_type": REFRESH, "refresh_token": "rt1"}]


def test_a_refresh_that_returns_the_same_token_renews_nothing():
    same = {"access_token": "a1", "refresh_token": "rt1", "expires_in": 300}
    assert asyncio.run(oidc_for(Keycloak(**{REFRESH: same})).access_token("rt1")) == (
        "a1",
        None,
    )


def test_an_access_token_about_to_expire_is_refreshed_again():
    keycloak = Keycloak(**{REFRESH: {"access_token": "a1", "expires_in": 10}})
    oidc = oidc_for(keycloak)

    async def scenario():
        await oidc.access_token("rt1")
        await oidc.access_token("rt1")

    asyncio.run(scenario())
    assert len(keycloak.forms) == 2


def test_a_pages_parallel_calls_share_one_refresh():
    keycloak = Keycloak(**{REFRESH: {"access_token": "a1", "expires_in": 300}})
    oidc = oidc_for(keycloak)

    async def scenario():
        return await asyncio.gather(*(oidc.access_token("rt1") for _ in range(5)))

    assert {token for token, _ in asyncio.run(scenario())} == {"a1"}
    assert len(keycloak.forms) == 1
    assert oidc._refreshing == {}


def test_an_ended_grant_ends_the_session():
    with pytest.raises(SessionEnded):
        asyncio.run(oidc_for(Keycloak(**{REFRESH: refused()})).access_token("rt1"))


@pytest.mark.parametrize(
    "answer",
    [
        refused(400, "invalid_client"),
        refused(401, "unauthorized_client"),
        refused(500, "unknown_error"),
        httpx.Response(200, text="<html>proxy</html>"),
        httpx.Response(200, json={"expires_in": 300}),
    ],
    ids=["invalid_client", "unauthorized", "server_error", "not_json", "no_token"],
)
def test_keycloak_refusing_the_app_is_a_502_never_a_sign_out(answer):
    oidc = oidc_for(Keycloak(**{REFRESH: answer}))
    raises(502, lambda: asyncio.run(oidc.access_token("rt1")))


def test_keycloak_out_of_reach_is_an_outage():
    def down(request):
        raise httpx.ConnectError("refused")

    oidc = OidcClient(SETTINGS, Keys(), httpx.MockTransport(down))
    raises(503, lambda: asyncio.run(oidc.access_token("rt1")))


def test_without_a_client_secret_no_token_is_asked_for():
    keycloak = Keycloak()
    oidc = oidc_for(keycloak, Settings())
    raises(503, lambda: asyncio.run(oidc.access_token("rt1")))
    assert keycloak.forms == []


def test_an_exchange_is_kept_per_scope_and_an_ended_grant_signs_out():
    def exchange(form):
        if form["subject_token"] == "ended":
            return refused()
        return {"access_token": f"for-{form['scope']}", "expires_in": 300}

    keycloak = Keycloak(**{EXCHANGE: exchange})
    oidc = oidc_for(keycloak)

    async def scenario():
        return [
            await oidc.exchange_for("a1", scope, "refused")
            for scope in ("xnat-audience", "other", "xnat-audience")
        ]

    assert asyncio.run(scenario()) == [
        "for-xnat-audience",
        "for-other",
        "for-xnat-audience",
    ]
    assert len(keycloak.forms) == 2
    raises(
        SIGN_IN_STATUS,
        lambda: asyncio.run(oidc.exchange_for("ended", "xnat-audience", "refused")),
    )


# The ID token.


def test_an_id_token_names_the_user_to_this_client():
    oidc = OidcClient(SETTINGS, Keys())
    assert oidc.validate_id_token(id_token("n1"), "n1")["name"] == "Jane Smith"
    assert oidc.validate_id_token(id_token("n1", azp=None), "n1")["sub"] == "u-1"


@pytest.mark.parametrize(
    "token",
    [
        id_token("another-nonce"),
        id_token("n1", aud="another-client"),
        id_token("n1", azp="another-client"),
        id_token("n1", iss="https://keycloak.example.org/realms/other"),
        id_token("n1", nonce=None),
        id_token("n1", exp=int(time.time()) - 120),
        sign(OTHER_KEY, iss=ISSUER, sub="u", aud=CLIENT, nonce="n1", exp=2**31),
    ],
    ids=["nonce", "aud", "azp", "iss", "no_nonce", "expired", "key"],
)
def test_an_id_token_for_another_sign_in_or_client_is_refused(token):
    oidc = OidcClient(SETTINGS, Keys())
    raises(SIGN_IN_STATUS, lambda: oidc.validate_id_token(token, "n1"))


def test_unreachable_keys_for_an_id_token_are_an_outage():
    oidc = OidcClient(SETTINGS, Keys(down=True))
    raises(503, lambda: oidc.validate_id_token(id_token("n1"), "n1"))


# The code flow, through the app.


def app_with(keycloak: Keycloak, settings=SETTINGS):
    app = create_app(settings)
    app.state.oidc.transport = keycloak.transport
    app.state.oidc.jwks = Keys()
    app.state.verifier.jwks = Keys()
    return app, TestClient(app, base_url="https://testserver", follow_redirects=False)


def sign_in_keycloak(id_claims=None, **changes) -> Keycloak:
    """Keycloak redeeming code c1 only with the verifier whose challenge the sign-in sent, for
    tokens whose ID token carries the sign-in's nonce and `id_claims`."""

    def code(form):
        digest = hashlib.sha256(form["code_verifier"].encode()).digest()
        challenge = base64.urlsafe_b64encode(digest).rstrip(b"=").decode()
        if (form["code"], challenge) != ("c1", keycloak.sent["challenge"]):
            return refused()
        assert form["redirect_uri"] == SETTINGS.redirect_uri
        tokens = {
            "access_token": access(),
            "refresh_token": "rt1",
            "expires_in": 300,
            "id_token": id_token(keycloak.sent["nonce"], **(id_claims or {})),
            **changes,
        }
        return {k: v for k, v in tokens.items() if v is not None}

    keycloak = Keycloak(**{CODE: code})
    return keycloak


def query_of(response) -> dict[str, str]:
    url = urlsplit(response.headers["location"])
    return {k: v[0] for k, v in parse_qs(url.query).items()}


def login(client: TestClient, keycloak: Keycloak, rd="/p/P1?tab=people") -> str:
    query = query_of(client.get("/auth/login", params={"rd": rd}))
    keycloak.sent.update(nonce=query["nonce"], challenge=query["code_challenge"])
    return query["state"]


def callback(client: TestClient, state: str, **params):
    return client.get("/auth/callback", params={"state": state, **params})


def set_cookie(response, name: str) -> str:
    return next(
        c for c in response.headers.get_list("set-cookie") if c.startswith(name + "=")
    )


def test_sign_in_sends_keycloak_a_pkce_challenge_and_keeps_the_return_path():
    app, client = app_with(sign_in_keycloak())
    response = client.get("/auth/login", params={"rd": "/p/P1?tab=people"})
    assert response.status_code == 302
    url, query = urlsplit(response.headers["location"]), query_of(response)
    assert f"{url.scheme}://{url.netloc}{url.path}" == (
        ISSUER + "/protocol/openid-connect/auth"
    )
    assert (query["client_id"], query["redirect_uri"]) == (
        CLIENT,
        SETTINGS.redirect_uri,
    )
    assert (query["response_type"], query["code_challenge_method"]) == ("code", "S256")
    name = login_cookie_name(query["state"])
    pending = app.state.cookies.open(response.cookies[name].strip('"'), LOGIN_MAX_AGE)
    assert (pending["state"], pending["nonce"], pending["rd"]) == (
        query["state"],
        query["nonce"],
        "/p/P1?tab=people",
    )
    assert pending["verifier"] != query["code_challenge"]
    cookie = set_cookie(response, name)
    assert "Path=/auth/" in cookie and "HttpOnly" in cookie and "Secure" in cookie


def test_sign_in_returns_only_to_a_path_on_this_site():
    app, client = app_with(sign_in_keycloak())
    response = client.get("/auth/login", params={"rd": "//evil.example/x"})
    name = login_cookie_name(query_of(response)["state"])
    pending = app.state.cookies.open(response.cookies[name].strip('"'), LOGIN_MAX_AGE)
    assert pending["rd"] == "/"


def test_without_a_client_secret_sign_in_says_it_is_not_configured():
    _, client = app_with(sign_in_keycloak(), Settings(session_secret="s" * 32))
    assert client.get("/auth/login").status_code == 503


def test_a_completed_sign_in_seals_the_session_and_returns_where_it_began():
    keycloak = sign_in_keycloak()
    app, client = app_with(keycloak)
    state = login(client, keycloak)
    response = callback(client, state, code="c1")
    assert response.status_code == 303
    assert response.headers["location"] == "/p/P1?tab=people"
    sealed = response.cookies[SESSION_COOKIE].strip('"')
    assert app.state.cookies.open(sealed, 60) == {"rt": "rt1", "name": "Jane Smith"}
    session = set_cookie(response, SESSION_COOKIE)
    assert "HttpOnly" in session and "Secure" in session and "SameSite=lax" in session
    assert "Max-Age=0" in set_cookie(response, login_cookie_name(state))
    assert [f["grant_type"] for f in keycloak.forms] == [CODE]


def test_a_tab_in_the_return_path_cant_send_the_browser_to_another_site():
    keycloak = sign_in_keycloak()
    _, client = app_with(keycloak)
    state = login(client, keycloak, rd="/\t/evil.example/x")
    location = callback(client, state, code="c1").headers["location"]
    followed = "".join(ch for ch in location if ch not in "\t\r\n")
    assert followed.startswith("/") and not followed.startswith("//")


def test_a_callback_for_another_sign_in_is_refused():
    keycloak = sign_in_keycloak()
    _, client = app_with(keycloak)
    state = login(client, keycloak)
    other = state[:16] + ("A" if state[16] != "A" else "B") + state[17:]
    response = callback(client, other, code="c1")
    assert response.status_code == 400
    assert SESSION_COOKIE not in response.cookies
    assert keycloak.forms == []


@pytest.mark.parametrize(
    "params, forget",
    [({"code": "c1"}, True), ({"error": "access_denied"}, False), ({}, False)],
    ids=["no_sign_in_under_way", "error", "no_code"],
)
def test_a_callback_without_a_code_and_its_own_sign_in_is_refused(params, forget):
    keycloak = sign_in_keycloak()
    _, client = app_with(keycloak)
    state = login(client, keycloak)
    if forget:
        client.cookies.clear()
    response = callback(client, state, **params)
    assert response.status_code == 400
    assert SESSION_COOKIE not in response.cookies
    assert keycloak.forms == []
    assert "Max-Age=0" in set_cookie(response, login_cookie_name(state))


@pytest.mark.parametrize(
    "claims",
    [{"nonce": "not-this-sign-ins-nonce"}, {"aud": "another-client"}, {"azp": "other"}],
    ids=["nonce", "aud", "azp"],
)
def test_a_callback_whose_id_token_fails_its_checks_is_refused_and_forgotten(claims):
    keycloak = sign_in_keycloak(claims)
    _, client = app_with(keycloak)
    state = login(client, keycloak)
    response = callback(client, state, code="c1")
    assert response.status_code == 400
    assert response.headers["content-type"].startswith("text/plain")
    assert SESSION_COOKIE not in response.cookies
    assert "Max-Age=0" in set_cookie(response, login_cookie_name(state))


def test_a_code_keycloak_wont_redeem_is_refused():
    keycloak = sign_in_keycloak()
    _, client = app_with(keycloak)
    response = callback(client, login(client, keycloak), code="c2")
    assert response.status_code == 400
    assert SESSION_COOKIE not in response.cookies


def test_tokens_without_a_refresh_token_set_no_session_and_forget_the_sign_in():
    keycloak = sign_in_keycloak(refresh_token=None)
    _, client = app_with(keycloak)
    state = login(client, keycloak)
    response = callback(client, state, code="c1")
    assert response.status_code == 502
    assert SESSION_COOKIE not in response.cookies
    assert "Max-Age=0" in set_cookie(response, login_cookie_name(state))


@pytest.mark.parametrize(
    "value, safe",
    [
        ("/p/P1?tab=people#x", "/p/P1?tab=people#x"),
        ("//evil.example", "/"),
        ("/\\evil.example", "/"),
        ("https://evil.example/", "/"),
        ("p/P1", "/"),
        ("", "/"),
        (None, "/"),
        ("/p\r\nSet-Cookie: x=1", "/"),
        ("/p\x00", "/"),
        ("/" + "a" * 2048, "/"),
        ("/" + "a" * 2047, "/" + "a" * 2047),
    ],
)
def test_a_return_path_is_a_path_on_this_site(value, safe):
    assert safe_return_path(value) == safe


# The session, through the app.


def signed_in_with(keycloak: Keycloak):
    app, client = app_with(keycloak)
    client.cookies.set(
        SESSION_COOKIE, app.state.cookies.seal({"rt": "rt1", "name": "J"})
    )
    return client


def test_a_session_reaches_xnat_with_a_token_exchanged_for_it(monkeypatch):
    keycloak = Keycloak(
        **{
            REFRESH: {"access_token": access(), "expires_in": 300},
            EXCHANGE: {"access_token": "for-xnat", "expires_in": 300},
        }
    )
    tokens = []

    def xnat_answers(request):
        tokens.append(request.headers["authorization"].removeprefix("Bearer "))
        return httpx.Response(200, content=b"{}", headers={"content-type": "image/png"})

    mock_xnat(monkeypatch, xnat_answers)
    client = signed_in_with(keycloak)
    for _ in range(2):
        assert client.get("/api/sessions/E1/scans/2/thumbnail").status_code == 200
    assert tokens == ["for-xnat", "for-xnat"]
    assert [f["grant_type"] for f in keycloak.forms] == [REFRESH, EXCHANGE]
    assert keycloak.forms[1]["scope"] == "xnat-audience"


def test_a_session_whose_access_token_fails_its_checks_signs_in_again(monkeypatch):
    keycloak = Keycloak(
        **{REFRESH: {"access_token": access(azp="x"), "expires_in": 300}}
    )
    response = signed_in_with(keycloak).get("/api/sessions/E1/scans/2/thumbnail")
    assert response.status_code == SIGN_IN_STATUS
    assert [f["grant_type"] for f in keycloak.forms] == [REFRESH]


def test_an_ended_session_answers_440_and_clears_its_cookie():
    response = signed_in_with(Keycloak(**{REFRESH: refused()})).get(
        "/api/sessions/E1/scans/2/thumbnail"
    )
    assert response.status_code == SIGN_IN_STATUS
    assert "Max-Age=0" in set_cookie(response, SESSION_COOKIE)


@pytest.mark.parametrize(
    "signed_in, status", [("jsmith", 200), (None, 200), ("adoe", SIGN_IN_STATUS)]
)
def test_a_session_ends_when_scout_has_signed_in_someone_else(
    monkeypatch, signed_in, status
):
    keycloak = Keycloak(
        **{
            REFRESH: {"access_token": access(), "expires_in": 300},
            EXCHANGE: {"access_token": "for-xnat", "expires_in": 300},
        }
    )
    mock_xnat(
        monkeypatch,
        lambda request: httpx.Response(
            200, content=b"{}", headers={"content-type": "image/png"}
        ),
    )
    headers = {"x-auth-request-preferred-username": signed_in} if signed_in else {}
    response = signed_in_with(keycloak).get(
        "/api/sessions/E1/scans/2/thumbnail", headers=headers
    )
    assert response.status_code == status
    if status == SIGN_IN_STATUS:
        assert "Max-Age=0" in set_cookie(response, SESSION_COOKIE)
        assert [f["grant_type"] for f in keycloak.forms] == [REFRESH]


def test_keycloak_refusing_the_app_keeps_the_session():
    keycloak = Keycloak(**{REFRESH: refused(400, "invalid_client")})
    response = signed_in_with(keycloak).get("/api/sessions/E1/scans/2/thumbnail")
    assert response.status_code == 502
    assert "set-cookie" not in response.headers


@pytest.mark.parametrize(
    "session", [None, {"name": "J"}, {"rt": ""}], ids=["none", "no_token", "empty"]
)
def test_a_request_without_a_sessions_refresh_token_signs_in_again(session):
    keycloak = Keycloak()
    app, client = app_with(keycloak)
    if session is not None:
        client.cookies.set(SESSION_COOKIE, app.state.cookies.seal(session))
    assert (
        client.get("/api/sessions/E1/scans/2/thumbnail").status_code == SIGN_IN_STATUS
    )
    assert keycloak.forms == []


def test_a_session_cookie_sealed_elsewhere_or_too_old_is_no_session():
    cookies = Cookies(b"s" * 32)
    sealed = cookies.seal({"rt": "rt1"})
    assert cookies.open(sealed, 60) == {"rt": "rt1"}
    assert Cookies(b"t" * 32).open(sealed, 60) is None
    old = cookies.fernet.encrypt_at_time(b'{"rt": "rt1"}', int(time.time()) - 120)
    assert cookies.open(old.decode(), 60) is None
    assert cookies.open("not a cookie", 60) is None


def test_a_renewed_refresh_token_is_kept_on_a_route_that_answers_itself(monkeypatch):
    app = create_app(Settings(session_secret="s" * 32, client_secret="c" * 32))

    async def access_token(refresh_token):
        assert refresh_token == "old"
        return "access", "renewed"

    async def exchange_for(access_token, scope, refused):
        return "for-xnat"

    def xnat_answers(request):
        assert request.headers["authorization"] == "Bearer for-xnat"
        return httpx.Response(200, content=b"{}", headers={"content-type": "image/png"})

    monkeypatch.setattr(app.state.oidc, "access_token", access_token)
    monkeypatch.setattr(app.state.oidc, "exchange_for", exchange_for)
    monkeypatch.setattr(app.state.verifier, "verify", lambda t: User("jsmith", t))
    mock_xnat(monkeypatch, xnat_answers)
    client = TestClient(app)
    client.cookies.set(
        SESSION_COOKIE, app.state.cookies.seal({"rt": "old", "name": "J"})
    )
    response = client.get("/api/sessions/E1/scans/2/thumbnail")
    assert response.status_code == 200
    sealed = response.cookies.get(SESSION_COOKIE).strip('"')
    assert app.state.cookies.open(sealed, 60) == {"rt": "renewed", "name": "J"}


# Signing out of the app.


@pytest.mark.parametrize(
    "refresh_token, site, status",
    [
        ("rt3", "same-origin", 204),
        (None, "same-origin", 204),
        ("rt1", "same-origin", 204),
        ("rt1", None, 204),
        ("rt1", "same-site", 403),
        ("rt1", "cross-site", 403),
        ("rt1", "none", 403),
    ],
    ids=[
        "signed_in",
        "signed_out",
        "cache_forgotten",
        "sec_fetch_site_absent",
        "sec_fetch_site_same_site",
        "sec_fetch_site_cross_site",
        "sec_fetch_site_none",
    ],
)
def test_logout_ends_the_app_login(refresh_token, site, status):
    keycloak = Keycloak(**{REFRESH: {"access_token": "minted", "expires_in": 300}})
    app, client = app_with(keycloak)
    oidc = app.state.oidc
    oidc.remember("rt1", {"access_token": "cached", "expires_in": 300})
    oidc.remember("rt2", {"access_token": "other", "expires_in": 300})
    if refresh_token:
        client.cookies.set(
            SESSION_COOKIE, app.state.cookies.seal({"rt": refresh_token, "name": "J"})
        )
    headers = {"sec-fetch-site": site} if site else {}
    response = client.post("/auth/logout", headers=headers)
    assert response.status_code == status
    if status == 204:
        cookie = set_cookie(response, SESSION_COOKIE)
        assert "Max-Age=0" in cookie and "Path=/" in cookie and "Secure" in cookie
        assert response.content == b""
    else:
        assert "set-cookie" not in response.headers
    forgotten = status == 204 and refresh_token == "rt1"
    # A forgotten token makes the next use of rt1 ask Keycloak again.
    expected = ("minted", None) if forgotten else ("cached", None)
    assert asyncio.run(oidc.access_token("rt1")) == expected
    assert asyncio.run(oidc.access_token("rt2")) == ("other", None)
    assert [f["grant_type"] for f in keycloak.forms] == ([REFRESH] if forgotten else [])
