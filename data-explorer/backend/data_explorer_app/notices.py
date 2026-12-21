"""Notices in the launchpad bell (ADR 0043), sent as the app's own Keycloak client. When someone
asks to join a project, its owners are told; once one of them answers, that notice is withdrawn
and the person who asked is told the answer. Someone an owner adds without asking is told too. A
notice names the project by its ID and the person by their name; the request's note stays on the
People tab, where only the project's owners see it."""

import hashlib
import logging
from typing import Protocol
from urllib.parse import quote

import httpx
from fastapi import HTTPException

from . import db, members, xnat
from .oidc import OidcClient, SessionEnded
from .settings import Settings

SCOPE = "launchpad-notifications"
CATEGORY = "access-request"
DECISION = "access-decision"
PATH = "/api/notifications"
TITLE_MAX = 120

log = logging.getLogger(__name__)


class Directory(Protocol):
    async def usernames(self, logins: set[str]) -> list[str]:
        """The Scout usernames whose XNAT logins are among `logins`."""


def _client(settings: Settings) -> httpx.AsyncClient:
    return httpx.AsyncClient(
        base_url=settings.notifications_url.rstrip("/"),
        timeout=settings.timeout_seconds,
        follow_redirects=False,
        trust_env=False,
    )


def collapse_key(project: str, username: str, kind: str = "access") -> str:
    # The launchpad takes up to 200 printable ASCII characters; a username may hold others.
    digest = hashlib.sha256(f"{project}\n{username}".encode()).hexdigest()
    return f"{kind}-{digest[:40]}"


async def _send(settings: Settings, oidc: OidcClient, method: str, **request) -> bool:
    """Sends a notice; whether the launchpad took it."""
    try:
        token = await oidc.client_token(SCOPE)
        async with _client(settings) as client:
            response = await client.request(
                method, PATH, headers={"Authorization": f"Bearer {token}"}, **request
            )
    except (HTTPException, SessionEnded, httpx.RequestError) as exc:
        log.warning("Could not send a launchpad notice: %s", type(exc).__name__)
        return False
    if response.is_error:
        log.warning(
            "The launchpad refused a notice: %s %s",
            response.status_code,
            response.text[:200],
        )
        return False
    return True


async def access_requested(
    settings: Settings,
    oidc: OidcClient,
    token: str,
    project: str,
    username: str,
    name: str,
    role: str,
    people: Directory,
) -> None:
    """Tells the project's owners, read from XNAT as the person asking, by the Scout usernames
    Data Explorer has seen sign in under their XNAT logins; an owner who never opened Data
    Explorer isn't told. XNAT lists a project's people to any signed-in user unless the site
    restricts user lists to administrators; there nobody is told, and owners find the request
    under People as before."""
    if not settings.notifications_url:
        return
    try:
        held = await members.roles(settings, token, project)
    except HTTPException as exc:
        log.warning(
            "Could not read the owners of %s to tell them of a request: %s",
            project,
            exc.status_code,
        )
        return
    owners = await _usernames(
        people, {who for who, roles in held.items() if "owner" in roles}, project
    )
    if not owners:
        return
    await _send(
        settings,
        oidc,
        "POST",
        json={
            "recipients": {"users": owners},
            "category": CATEGORY,
            "title": f"{name[:60]} asked to join {project}"[:TITLE_MAX],
            "detail": f"Asked to be a {role}. Approve or decline under People.",
            "link": f"/p/{quote(project, safe='')}/people",
            "collapseKey": collapse_key(project, username),
        },
    )


async def access_answered(
    settings: Settings,
    oidc: OidcClient,
    project: str,
    username: str,
    role: str | None,
) -> None:
    """Withdraws the notice from every owner once one of them has answered, then tells the
    person who asked: added as `role`, or declined when there is none."""
    if not settings.notifications_url:
        return
    await _send(
        settings,
        oidc,
        "DELETE",
        params={"collapseKey": collapse_key(project, username)},
    )
    await _send(settings, oidc, "POST", json=_decision(project, username, role))


async def added(
    settings: Settings,
    oidc: OidcClient,
    project: str,
    login: str,
    role: str,
    people: Directory,
) -> None:
    """Tells someone an owner added to the project, by the Scout usernames Data Explorer has
    seen sign in under their XNAT login."""
    if not settings.notifications_url:
        return
    for username in await _usernames(people, {xnat.login(login)}, project):
        await _send(settings, oidc, "POST", json=_decision(project, username, role))


async def _usernames(people: Directory, logins: set[str], project: str) -> list[str]:
    """The Scout usernames of `logins`, or none while Data Explorer's database is down."""
    try:
        return sorted(await people.usernames(logins))
    except db.OUTAGES:
        log.warning("Could not look up whom to tell about %s", project)
        return []


def _decision(project: str, username: str, role: str | None) -> dict:
    decision = {
        "recipients": {"users": [username]},
        "category": DECISION,
        "title": (
            f"You can now open {project}"
            if role
            else f"Your request to join {project} was declined"
        )[:TITLE_MAX],
        "link": f"/p/{quote(project, safe='')}",
        "collapseKey": collapse_key(project, username, "answer"),
    }
    if role:
        decision["detail"] = f"You were added as a {role}."
    return decision
