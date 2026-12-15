"""Notices in the launchpad bell (ADR 0043), sent as the app's own Keycloak client. When someone
asks to join a project, its owners are told; once one of them answers, that notice is withdrawn
and the person who asked is told the answer. A notice names the project by its ID and the person
by their name; the request's note stays on the People tab, where only the project's owners see
it. Someone whose processing launch has ended is told how its runs went."""

import hashlib
import logging
from typing import Literal, Protocol
from urllib.parse import quote

import httpx
from fastapi import HTTPException

from . import members
from .oidc import OidcClient, SessionEnded
from .settings import Settings

SCOPE = "launchpad-notifications"
# A launch's notice the launchpad refuses this many times is given up.
REFUSALS = 3
CATEGORY = "access-request"
DECISION = "access-decision"
RUNS = "processing-finished"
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
    return await _deliver(settings, oidc, method, **request) == "sent"


async def _deliver(
    settings: Settings, oidc: OidcClient, method: str, **request
) -> Literal["sent", "refused", "failed"]:
    """Sends a notice: sent, refused by the launchpad (4xx), or failed otherwise."""
    try:
        token = await oidc.client_token(SCOPE)
        async with _client(settings) as client:
            response = await client.request(
                method, PATH, headers={"Authorization": f"Bearer {token}"}, **request
            )
    except (HTTPException, SessionEnded, httpx.RequestError) as exc:
        log.warning("Could not send a launchpad notice: %s", type(exc).__name__)
        return "failed"
    if response.is_error:
        log.warning(
            "The launchpad refused a notice: %s %s",
            response.status_code,
            response.text[:200],
        )
        return "refused" if response.is_client_error else "failed"
    return "sent"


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
    owners = sorted(
        await people.usernames({who for who, roles in held.items() if "owner" in roles})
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
    answer = {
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
        answer["detail"] = f"You were added as a {role}."
    await _send(settings, oidc, "POST", json=answer)


def _counted(outcomes: dict[str, int]) -> str:
    return ", ".join(
        f"{outcomes[k]} {k}"
        for k in ("complete", "failed", "cancelled")
        if outcomes.get(k)
    )


async def runs_finished(
    settings: Settings, oidc: OidcClient, username: str, launch: dict
) -> Literal["sent", "refused", "failed"]:
    """Tells the user that every run of one of their launches has ended: sent, refused by the
    launchpad (4xx), or failed otherwise."""
    sessions, projects = launch["sessions"], launch["projects"]
    title = (
        f"{launch['command'] or 'Processing'} finished on {sessions} "
        f"session{'' if sessions == 1 else 's'}"
        f"{f' in {len(projects)} projects' if len(projects) > 1 else ''}: "
        f"{_counted(launch['outcomes'])}"
    )
    key = launch["launch"]
    notice = {
        "recipients": {"users": [username]},
        "category": RUNS,
        "title": title[:TITLE_MAX],
        "link": "/runs"
        + (
            "?" + "&".join(f"launch={quote(x, safe='')}" for x in launch["launches"])
            if launch["launches"]
            else ""
        ),
        "collapseKey": collapse_key(key, username, "runs"),
    }
    if len(projects) == 1 and projects[0]:
        notice["detail"] = f"In {projects[0]}."
    return await _deliver(settings, oidc, "POST", json=notice)
