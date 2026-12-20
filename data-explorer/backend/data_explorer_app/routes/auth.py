"""Sign-in with the app's own Keycloak client, and who the signed-in user is."""

import logging
import re
import secrets

from fastapi import APIRouter, HTTPException, Request, Response
from fastapi.responses import PlainTextResponse, RedirectResponse
from starlette.concurrency import run_in_threadpool

from .. import db, xnat
from ..auth import LEGACY_XNAT_ROLE, CurrentUser, read_session, session_cookie
from ..oidc import (
    LOGIN_COOKIE,
    LOGIN_MAX_AGE,
    SIGN_IN_STATUS,
    SessionEnded,
    login_cookie_name,
    safe_return_path,
)
from .deps import Config, Directory, display_name

# What /auth/login issues as the state: secrets.token_urlsafe(32).
STATE = re.compile(r"^[A-Za-z0-9_\-]{43}$")
# Sign-ins a browser may have under way at once, one per tab or frame.
LOGIN_PENDING = 4

log = logging.getLogger(__name__)
router = APIRouter()


def _login_cookie(response: Response, settings, state: str, value: str | None) -> None:
    name = login_cookie_name(state)
    if value is None:
        response.delete_cookie(
            name, path="/auth/", secure=settings.cookies_secure, httponly=True
        )
    else:
        response.set_cookie(
            name,
            value,
            max_age=LOGIN_MAX_AGE,
            path="/auth/",
            secure=settings.cookies_secure,
            httponly=True,
            samesite="lax",
        )


@router.get("/auth/login", include_in_schema=False)
def login(request: Request, settings: Config, rd: str | None = None):
    if not settings.client_secret:
        raise HTTPException(503, "Sign-in is not configured.")
    cookies = request.app.state.cookies
    state, nonce, verifier = (secrets.token_urlsafe(32) for _ in range(3))
    response = RedirectResponse(
        request.app.state.oidc.login_url(state=state, nonce=nonce, verifier=verifier),
        302,
    )
    pending = {
        "state": state,
        "nonce": nonce,
        "verifier": verifier,
        "rd": safe_return_path(rd),
    }
    _login_cookie(response, settings, state, cookies.seal(pending))
    under_way = sorted(
        (n for n in request.cookies if n.startswith(LOGIN_COOKIE + "_")),
        key=lambda n: cookies.sealed_at(request.cookies[n]),
    )
    for name in under_way[: max(0, len(under_way) - (LOGIN_PENDING - 1))]:
        response.delete_cookie(
            name, path="/auth/", secure=settings.cookies_secure, httponly=True
        )
    return response


@router.get("/auth/callback", include_in_schema=False)
async def callback(
    request: Request,
    settings: Config,
    code: str | None = None,
    state: str | None = None,
    error: str | None = None,
):
    oidc, cookies = request.app.state.oidc, request.app.state.cookies
    state = state if state and STATE.fullmatch(state) else ""
    pending = cookies.open(
        request.cookies.get(login_cookie_name(state)) if state else None,
        LOGIN_MAX_AGE,
    )

    def failed(
        status: int = 400,
        text: str = "Sign-in could not be completed. Reload Data Explorer and try again.",
    ) -> Response:
        response = PlainTextResponse(text, status)
        if state:
            _login_cookie(response, settings, state, None)
        return response

    if (
        error
        or not pending
        or not code
        or not secrets.compare_digest(
            state.encode(), str(pending.get("state", "")).encode()
        )
    ):
        return failed()
    try:
        tokens = await oidc.exchange(code, str(pending["verifier"]))
    except SessionEnded:
        return failed()
    refresh_token, id_token = tokens.get("refresh_token"), tokens.get("id_token")
    if (
        not isinstance(refresh_token, str)
        or not refresh_token
        or not isinstance(id_token, str)
    ):
        return failed(502, "Sign-in is temporarily unavailable.")
    try:
        claims = await run_in_threadpool(
            oidc.validate_id_token, id_token, str(pending["nonce"])
        )
    except HTTPException as exc:
        if exc.status_code != SIGN_IN_STATUS:
            raise
        return failed()
    oidc.remember(refresh_token, tokens)
    response = RedirectResponse(safe_return_path(str(pending.get("rd"))), 303)
    session = {"rt": refresh_token, "name": str(claims.get("name") or "")[:200]}
    session_cookie(response, settings, cookies.seal(session))
    _login_cookie(response, settings, state, None)
    return response


@router.post("/auth/logout", include_in_schema=False)
def logout(request: Request, settings: Config) -> Response:
    """Ends this app's own login: expires the session cookie and drops the access token cached
    for the session. A browser names where a request comes from in the Sec-Fetch-Site header;
    only a page of this app's own origin may end the login. Answers 204 also when nobody is
    signed in, so the caller needs no state to call it."""
    site = request.headers.get("sec-fetch-site")
    if site is not None and site != "same-origin":
        raise HTTPException(403, "Sign-out is accepted only from this app's own pages.")
    session = read_session(request)
    refresh_token = session.get("rt") if session else None
    if isinstance(refresh_token, str) and refresh_token:
        request.app.state.oidc.forget(refresh_token)
    response = Response(status_code=204)
    session_cookie(response, settings, None)
    return response


@router.get("/api/me")
async def me(request: Request, user: CurrentUser, settings: Config, people: Directory):
    name = display_name(request, user)
    try:
        await people.seen(user.username, name)
    except db.OUTAGES:
        log.warning("Could not record %s in the people directory.", user.username)
    return {
        "username": user.username,
        "xnatLogin": xnat.login(user.username),
        "name": name,
        "xnatUrl": settings.xnat_url,
        "launchpadUrl": settings.launchpad_url,
        "showDownloads": settings.show_downloads,
        "mergeInactiveSubjects": settings.merge_inactive_subjects,
        "legacyXnat": LEGACY_XNAT_ROLE in user.roles,
    }
