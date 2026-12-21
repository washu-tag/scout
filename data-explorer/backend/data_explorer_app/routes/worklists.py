"""Shared worklists: made from Find results, shared with other Data Explorer users, assigned and
worked through. Their people are told in the launchpad bell when a worklist is shared with them or
sessions in it are assigned to them, and its owners when it is complete."""

import logging

from fastapi import APIRouter, BackgroundTasks, Body, HTTPException, Query, Request

from .. import db, notices, search, sharing, xnat
from ..auth import CurrentUser
from ..worklists import Worklists
from .deps import (
    AsViewer,
    Config,
    Directory,
    Lists,
    display_name,
    projects_of,
    user_projects,
    visibility,
)

router = APIRouter(prefix="/api")
log = logging.getLogger(__name__)


async def _progress(lists: Worklists, wid: str) -> dict | None:
    try:
        return await lists.progress(wid)
    except db.OUTAGES:
        log.warning("Could not read worklist %s for its notices", wid)
        return None


async def _assigned(
    settings, oidc, lists: Worklists, wid: str, gained: set, lost: set, by: str
) -> None:
    """Tells those given sessions how many they now have to do, and withdraws that from those
    left with none."""
    p = await _progress(lists, wid)
    if not p:
        return
    todo = {who: p["assigned"].get(who, 0) for who in gained}
    todo |= {who: 0 for who in lost if not p["assigned"].get(who)}
    await notices.worklist_assigned(settings, oidc, wid, p["name"], todo, by)


async def _item_saved(
    settings, oidc, lists: Worklists, wid: str, assignee: str, closed: bool, actor: str
) -> None:
    """Once a session is closed, withdraws its assignee's assignment notice if they have none
    left, and tells the owners if none is left at all; once one is reopened, withdraws that.
    """
    p = await _progress(lists, wid)
    if not p:
        return
    if not closed:
        await notices.worklist_incomplete(settings, oidc, wid, p["owners"])
        return
    if not p["assigned"].get(assignee):
        await notices.worklist_assigned(
            settings, oidc, wid, p["name"], {assignee: 0}, ""
        )
    if not p["todo"]:
        await notices.worklist_complete(
            settings,
            oidc,
            wid,
            p["name"],
            [o for o in p["owners"] if o != actor],
            p["done"],
            p["skipped"],
        )


async def _items_added(settings, oidc, lists: Worklists, wid: str) -> None:
    if p := await _progress(lists, wid):
        await notices.worklist_incomplete(settings, oidc, wid, p["owners"])


@router.get("/people")
async def people(
    user: CurrentUser,
    directory: Directory,
    q: str = Query(min_length=1, max_length=100),
):
    return {"people": await directory.search(q)}


@router.get("/worklists")
async def list_worklists(user: CurrentUser, lists: Lists):
    return {"worklists": await lists.summaries(user.username)}


@router.post("/worklists")
async def create_worklist(
    user: CurrentUser, viewer: AsViewer, lists: Lists, body: dict = Body()
):
    items = body.get("items")
    asked = (
        [i.get("session") for i in items if isinstance(i, dict)]
        if isinstance(items, list) and len(items) <= search.MAX_SESSIONS
        else []
    )
    wid = await lists.create(user.username, body, await projects_of(viewer, asked))
    return {"id": wid}


@router.post("/worklists/{wid}/items")
async def add_items(
    wid: str,
    request: Request,
    user: CurrentUser,
    viewer: AsViewer,
    lists: Lists,
    settings: Config,
    background: BackgroundTasks,
    sessions: list[str] = Body(embed=True),
):
    asked = sessions if len(sessions) <= search.MAX_SESSIONS else []
    n = await lists.add_items(
        user.username, wid, sessions, await projects_of(viewer, asked)
    )
    if n and settings.notifications_url:
        background.add_task(_items_added, settings, request.app.state.oidc, lists, wid)
    return {"added": n}


@router.get("/worklists/{wid}")
async def get_worklist(wid: str, user: CurrentUser, viewer: AsViewer, lists: Lists):
    return await lists.detail(user.username, wid, visibility(viewer))


@router.patch("/worklists/{wid}")
async def update_worklist(
    wid: str, user: CurrentUser, lists: Lists, body: dict = Body()
):
    await lists.update(user.username, wid, body)
    return {"ok": True}


@router.delete("/worklists/{wid}")
async def delete_worklist(
    wid: str,
    request: Request,
    user: CurrentUser,
    lists: Lists,
    settings: Config,
    background: BackgroundTasks,
):
    people = await lists.delete(user.username, wid)
    background.add_task(
        notices.worklist_deleted, settings, request.app.state.oidc, wid, people
    )
    return {"ok": True}


@router.put("/worklists/{wid}/members/{who}")
async def share_worklist(
    wid: str,
    who: str,
    request: Request,
    user: CurrentUser,
    lists: Lists,
    settings: Config,
    background: BackgroundTasks,
    role: str = Body(embed=True),
):
    shared = await lists.share(user.username, wid, who, role)
    oidc = request.app.state.oidc
    if shared["was"] != role and who != user.username:
        background.add_task(
            notices.worklist_shared,
            settings,
            oidc,
            wid,
            shared["name"],
            who,
            role,
            display_name(request, user),
        )
    if shared["was"] == "owner" and role != "owner":
        background.add_task(notices.worklist_incomplete, settings, oidc, wid, [who])
    return {"ok": True}


@router.delete("/worklists/{wid}/members/{who}")
async def unshare_worklist(
    wid: str,
    who: str,
    request: Request,
    user: CurrentUser,
    lists: Lists,
    settings: Config,
    background: BackgroundTasks,
):
    await lists.unshare(user.username, wid, who)
    background.add_task(
        notices.worklist_left, settings, request.app.state.oidc, wid, who
    )
    return {"ok": True}


@router.get("/worklists/{wid}/access/{who}")
async def share_access(
    wid: str,
    who: str,
    request: Request,
    user: CurrentUser,
    lists: Lists,
    settings: Config,
    people: Directory,
):
    """For an owner: the worklist's projects whose sessions `who` may not be able to open."""
    if not xnat.USERNAME.match(who):
        raise HTTPException(400, "That is not a valid username.")
    kind, spans = await lists.spans(user.username, wid)
    mine = {p["id"]: p for p in await user_projects(request, user)}
    found, unchecked = await sharing.missing(
        settings, user.token, xnat.login(who), spans, mine
    )
    return {
        "account": await people.knows_xnat(who),
        "role": "member" if kind == "qc" else "collaborator",
        "projects": found,
        "unchecked": unchecked,
    }


@router.post("/worklists/{wid}/assign")
async def assign_items(
    wid: str,
    request: Request,
    user: CurrentUser,
    viewer: AsViewer,
    lists: Lists,
    settings: Config,
    background: BackgroundTasks,
    body: dict = Body(),
):
    n, gained, lost = await lists.assign(user.username, wid, body, visibility(viewer))
    gained.discard(user.username)
    if settings.notifications_url and (gained or lost):
        background.add_task(
            _assigned,
            settings,
            request.app.state.oidc,
            lists,
            wid,
            gained,
            lost,
            display_name(request, user),
        )
    return {"assigned": n}


@router.put("/worklists/{wid}/items/{session}")
async def set_item(
    wid: str,
    session: str,
    request: Request,
    user: CurrentUser,
    viewer: AsViewer,
    lists: Lists,
    settings: Config,
    background: BackgroundTasks,
    body: dict = Body(),
):
    saved = await lists.set_item(user.username, wid, session, body, visibility(viewer))
    closed, reopened = saved.pop("closed"), saved.pop("reopened")
    if settings.notifications_url and (closed or reopened):
        background.add_task(
            _item_saved,
            settings,
            request.app.state.oidc,
            lists,
            wid,
            saved["assignee"],
            closed,
            user.username,
        )
    return saved


@router.post("/worklists/{wid}/next")
async def take_next(
    wid: str,
    user: CurrentUser,
    viewer: AsViewer,
    lists: Lists,
    after: str | None = Body(None, embed=True),
):
    found = await lists.take_next(user.username, wid, visibility(viewer), after)
    return {"session": found}
