"""Notices in the launchpad bell (ADR 0043), sent as the app's own Keycloak client. When someone
asks to join a project, its owners are told; once one of them answers, that notice is withdrawn
and the person who asked is told the answer. Someone an owner adds without asking is told too. A
notice names the project by its ID and the person by their name; the request's note stays on the
People tab, where only the project's owners see it.

A worklist's people are told when it is shared with them and when sessions in it are assigned to
them, and its owners when every session is done; each notice is withdrawn once it no longer holds.
These name the worklist and count its sessions, never a session itself."""

import hashlib
import logging
from typing import Protocol
from urllib.parse import quote
from uuid import UUID

import httpx
from fastapi import HTTPException

from . import db, members, xnat
from .oidc import OidcClient, SessionEnded
from .settings import Settings

SCOPE = "launchpad-notifications"
CATEGORY = "access-request"
DECISION = "access-decision"
SHARED = "worklist-shared"
ASSIGNED = "worklist-assigned"
COMPLETE = "worklist-complete"
PATH = "/api/notifications"
TITLE_MAX = 120
NAME_MAX = 80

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


def collapse_key(scope: str, username: str, kind: str = "access") -> str:
    """One notice per project or worklist, person and kind. The launchpad takes up to 200
    printable ASCII characters; a username may hold others."""
    digest = hashlib.sha256(f"{scope}\n{username}".encode()).hexdigest()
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


def _worklist(wid: str) -> str:
    return f"/w/{UUID(wid)}"


def _key(wid: str, who: str, kind: str) -> str:
    return collapse_key(str(UUID(wid)), who, kind)


def _withdraw(settings: Settings, oidc: OidcClient, key: str):
    return _send(settings, oidc, "DELETE", params={"collapseKey": key})


async def worklist_shared(
    settings: Settings,
    oidc: OidcClient,
    wid: str,
    name: str,
    who: str,
    role: str,
    by: str,
) -> None:
    if not settings.notifications_url:
        return
    await _send(
        settings,
        oidc,
        "POST",
        json={
            "recipients": {"users": [who]},
            "category": SHARED,
            "title": f"Worklist shared with you: {name[:NAME_MAX]}"[:TITLE_MAX],
            "detail": f"Role: {role}. Shared by {by[:60]}.",
            "link": _worklist(wid),
            "collapseKey": _key(wid, who, "shared"),
        },
    )


async def worklist_left(
    settings: Settings, oidc: OidcClient, wid: str, who: str
) -> None:
    """Withdraws what someone who is no longer on the worklist was told about it."""
    if not settings.notifications_url:
        return
    for kind in ("shared", "assigned", "complete"):
        await _withdraw(settings, oidc, _key(wid, who, kind))


async def worklist_assigned(
    settings: Settings,
    oidc: OidcClient,
    wid: str,
    name: str,
    todo: dict[str, int],
    by: str,
) -> None:
    """Tells each person in `todo` how many of the worklist's sessions they now have to do, or
    withdraws what they were told once that is none."""
    if not settings.notifications_url:
        return
    for who, n in sorted(todo.items()):
        key = _key(wid, who, "assigned")
        if not n:
            await _withdraw(settings, oidc, key)
            continue
        await _send(
            settings,
            oidc,
            "POST",
            json={
                "recipients": {"users": [who]},
                "category": ASSIGNED,
                "title": f"Sessions assigned to you: {name[:NAME_MAX]}"[:TITLE_MAX],
                "detail": f"{n} to do. Assigned by {by[:60]}.",
                "link": _worklist(wid),
                "collapseKey": key,
            },
        )


async def worklist_complete(
    settings: Settings,
    oidc: OidcClient,
    wid: str,
    name: str,
    owners: list[str],
    done: int,
    skipped: int,
) -> None:
    if not settings.notifications_url:
        return
    for who in sorted(owners):
        await _send(
            settings,
            oidc,
            "POST",
            json={
                "recipients": {"users": [who]},
                "category": COMPLETE,
                "title": f"Worklist complete: {name[:NAME_MAX]}"[:TITLE_MAX],
                "detail": f"{done} done, {skipped} skipped.",
                "link": _worklist(wid),
                "collapseKey": _key(wid, who, "complete"),
            },
        )


async def worklist_incomplete(
    settings: Settings, oidc: OidcClient, wid: str, people: list[str]
) -> None:
    """Withdraws the worklist's completion notice from `people`."""
    if not settings.notifications_url:
        return
    for who in sorted(people):
        await _withdraw(settings, oidc, _key(wid, who, "complete"))


async def worklist_deleted(
    settings: Settings, oidc: OidcClient, wid: str, people: list[str]
) -> None:
    if not settings.notifications_url:
        return
    for who in people:
        await worklist_left(settings, oidc, wid, who)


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
