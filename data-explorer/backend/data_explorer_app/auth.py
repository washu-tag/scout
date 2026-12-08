from dataclasses import dataclass, field
from typing import Annotated

import jwt
from fastapi import Depends, HTTPException, Request, Response
from jwt import PyJWKClient
from starlette.concurrency import run_in_threadpool

from .oidc import CLOCK_LEEWAY, SESSION_COOKIE, SIGN_IN_AGAIN, UNAVAILABLE, SessionEnded
from .settings import Settings


@dataclass(frozen=True)
class User:
    username: str
    token: str = field(repr=False)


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
                    "verify_aud": False,  # XNAT's audience is xnat; bind our client via azp.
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
            raise HTTPException(401, SIGN_IN_AGAIN) from None
        username = claims["preferred_username"]
        if (
            claims["azp"] != self.settings.client_id
            # An ID token for this client has the same azp; only access tokens may call XNAT.
            or claims["typ"] != "Bearer"
            or not isinstance(username, str)
            or not username
        ):
            raise HTTPException(401, SIGN_IN_AGAIN)
        return User(username=username, token=token)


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


def _expired(settings: Settings) -> HTTPException:
    """401 that also clears the stale session cookie."""
    cleared = Response()
    session_cookie(cleared, settings, None)
    return HTTPException(
        401, SIGN_IN_AGAIN, headers={"set-cookie": cleared.headers["set-cookie"]}
    )


async def get_user(request: Request, response: Response) -> User:
    """The signed-in user, with a current access token minted from the session's refresh token.
    Only the encrypted session cookie identifies a user; headers never do."""
    state = request.app.state
    session = state.cookies.open(
        request.cookies.get(SESSION_COOKIE), state.settings.session_max_age
    )
    refresh_token = session.get("rt") if session else None
    if not isinstance(refresh_token, str) or not refresh_token:
        raise HTTPException(401, SIGN_IN_AGAIN)
    try:
        access_token, renewed = await state.oidc.access_token(refresh_token)
    except SessionEnded:
        raise _expired(state.settings) from None
    if renewed:
        session_cookie(
            response, state.settings, state.cookies.seal({**session, "rt": renewed})
        )
    # Verification can fetch keys over the network; keep that off the event loop.
    return await run_in_threadpool(state.verifier.verify, access_token)


CurrentUser = Annotated[User, Depends(get_user)]
