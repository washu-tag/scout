from dataclasses import dataclass, field
from typing import Annotated

import jwt
from fastapi import Depends, HTTPException, Request, Response
from jwt import PyJWKClient
from starlette.concurrency import run_in_threadpool

from .oidc import (
    CLOCK_LEEWAY,
    SESSION_COOKIE,
    SIGN_IN_AGAIN,
    SIGN_IN_STATUS,
    UNAVAILABLE,
    SessionEnded,
)
from .settings import Settings

XNAT_SCOPE = "xnat-audience"
XNAT_REFUSED = "Sign-in refused access to XNAT."
# Holders see links to XNAT's own pages.
LEGACY_XNAT_ROLE = "legacy-xnat"


@dataclass(frozen=True)
class User:
    username: str
    # For XNAT (audience xnat), exchanged from the app's own access token.
    token: str = field(repr=False)
    # Realm roles in the app's own access token, which the client scopes it signs in with bring.
    roles: frozenset[str] = frozenset()


class TokenVerifier:
    def __init__(self, settings: Settings):
        self.settings = settings
        # Cache public keys only. Never cache tokens or verified identities.
        self.jwks = PyJWKClient(settings.jwks_url, timeout=settings.timeout_seconds)

    def verify(self, token: str) -> User:
        try:
            key = self.jwks.get_signing_key_from_jwt(token)
            claims = jwt.decode(
                token,
                key.key,
                algorithms=["RS256"],
                issuer=self.settings.oidc_issuer,
                leeway=CLOCK_LEEWAY,
                options={
                    "verify_aud": False,  # Not addressed to this client; bind it via azp.
                    "require": [
                        "iss",
                        "exp",
                        "sub",
                        "azp",
                        "typ",
                        "preferred_username",
                    ],
                },
            )
        except jwt.PyJWKClientConnectionError:
            raise HTTPException(503, UNAVAILABLE) from None
        except jwt.PyJWTError:
            raise HTTPException(SIGN_IN_STATUS, SIGN_IN_AGAIN) from None
        username = claims["preferred_username"]
        if (
            claims["azp"] != self.settings.client_id
            # An ID token for this client has the same azp; only access tokens are accepted.
            or claims["typ"] != "Bearer"
            or not isinstance(username, str)
            or not username
        ):
            raise HTTPException(SIGN_IN_STATUS, SIGN_IN_AGAIN)
        return User(username=username, token=token, roles=_realm_roles(claims))


def _realm_roles(claims: dict) -> frozenset[str]:
    realm = claims.get("realm_access")
    roles = realm.get("roles") if isinstance(realm, dict) else None
    if not isinstance(roles, list):
        return frozenset()
    return frozenset(r for r in roles if isinstance(r, str))


def session_cookie(response: Response, settings: Settings, value: str | None) -> None:
    """Sets the session cookie, or expires it when ``value`` is None."""
    secure = settings.cookies_secure
    if value is None:
        response.delete_cookie(
            SESSION_COOKIE, path="/", secure=secure, httponly=True, samesite="lax"
        )
        return
    response.set_cookie(
        SESSION_COOKIE,
        value,
        max_age=settings.session_max_age,
        path="/",
        secure=secure,
        httponly=True,
        samesite="lax",
    )


# Set by oauth2-proxy's forwardAuth on every request through the ingress, replacing any sent.
SCOUT_USER_HEADER = "x-auth-request-preferred-username"


def _expired(settings: Settings) -> HTTPException:
    """The sign-in-again answer, which also clears the stale session cookie."""
    cleared = Response()
    session_cookie(cleared, settings, None)
    return HTTPException(
        SIGN_IN_STATUS,
        SIGN_IN_AGAIN,
        headers={"set-cookie": cleared.headers["set-cookie"]},
    )


def read_session(request: Request) -> dict | None:
    """The request's session, from its encrypted session cookie, unless missing or expired."""
    state = request.app.state
    return state.cookies.open(
        request.cookies.get(SESSION_COOKIE), state.settings.session_max_age
    )


async def get_user(request: Request) -> User:
    """The signed-in user, with a current access token minted from the session's refresh token.
    Only the encrypted session cookie identifies a user; headers never do, though the session
    ends when oauth2-proxy says Scout has signed in someone else. A renewed refresh token is
    left on the request for the app to seal into the cookie on whatever answer goes back.
    """
    state = request.app.state
    session = read_session(request)
    refresh_token = session.get("rt") if session else None
    if not isinstance(refresh_token, str) or not refresh_token:
        raise HTTPException(SIGN_IN_STATUS, SIGN_IN_AGAIN)
    try:
        access_token, renewed = await state.oidc.access_token(refresh_token)
    except SessionEnded:
        raise _expired(state.settings) from None
    if renewed:
        request.state.renewed = state.cookies.seal({**session, "rt": renewed})
    # Verification can fetch keys over the network; keep that off the event loop.
    user = await run_in_threadpool(state.verifier.verify, access_token)
    scout_user = request.headers.get(SCOUT_USER_HEADER)
    if scout_user and scout_user != user.username:
        raise _expired(state.settings)
    xnat_token = await state.oidc.exchange_for(access_token, XNAT_SCOPE, XNAT_REFUSED)
    return User(username=user.username, token=xnat_token, roles=user.roles)


CurrentUser = Annotated[User, Depends(get_user)]
