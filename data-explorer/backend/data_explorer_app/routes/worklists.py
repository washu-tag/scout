"""Shared worklists: made from Find results, shared with other Data Explorer users, assigned and
worked through, and for processing worklists, launched from."""

from datetime import UTC, datetime

from fastapi import APIRouter, Body, HTTPException, Query

from .. import db, process, search, views
from ..auth import CurrentUser
from ..delivery import UNRECORDED, Recorder, unrecorded
from .deps import AsViewer, Config, Directory, Lists, Made, projects_of, visibility

router = APIRouter(prefix="/api")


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
    user: CurrentUser,
    viewer: AsViewer,
    lists: Lists,
    sessions: list[str] = Body(embed=True),
):
    asked = sessions if len(sessions) <= search.MAX_SESSIONS else []
    n = await lists.add_items(
        user.username, wid, sessions, await projects_of(viewer, asked)
    )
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


@router.post("/worklists/{wid}/launch")
async def launch_worklist(
    wid: str,
    user: CurrentUser,
    viewer: AsViewer,
    settings: Config,
    lists: Lists,
    made: Made,
    sessions: list[str] = Body([], max_length=search.MAX_SESSIONS),
    scans: dict[str, list[str]] = Body({}),
    inputs: dict[str, str] | None = Body(None),
):
    """Launches a processing worklist's command on some of its sessions or their scans as a
    member, and records who launched each session and the bulk launch XNAT ran it in, or why XNAT
    started nothing on it."""
    process.require_launch(settings)
    targets = process.targets_of(sessions, scans)
    async with lists.launch_lock(wid):
        command, held = await lists.launching(user.username, wid)
        if not targets or any(s not in held for s, _ in targets):
            raise HTTPException(404, "That session is not in this worklist.")
        placed = await projects_of(viewer, [s for s, _ in targets])
        if targets[0][0] not in placed:
            raise HTTPException(404, "That session is not in your XNAT projects.")
        left = await views.not_picked(viewer, command.get("scans") or "", targets)
        targets = [t for t in targets if t not in left]
        chosen = (
            await process.kept_inputs(
                settings, user.token, command, placed[targets[0][0]], targets[0], inputs
            )
            if targets
            else {}
        )
        started = datetime.now(UTC)
        record = Recorder(made, user.username)
        try:
            found = (
                await process.launch(
                    settings,
                    user.token,
                    command["wrapperId"],
                    command["root"],
                    targets,
                    placed,
                    chosen,
                    record,
                    stored=command,
                )
                if targets
                else {
                    "launched": 0,
                    "failed": 0,
                    "messages": [],
                    "sessions": [],
                    "launchIds": {},
                    "refused": {},
                    "scans": {},
                }
            )
        finally:
            await record.close()
        found = process.with_left_out(found, left, process.NOT_PICKED)
        at = None
        failed = record.failed
        if found["launchIds"] or found["refused"]:
            try:
                at = await lists.launched(
                    user.username,
                    wid,
                    found["launchIds"],
                    found["refused"],
                    found["scans"],
                    found["launched"],
                    started,
                )
            except db.OUTAGES:
                if not found["launched"]:
                    raise
                if not failed:
                    unrecorded(user.username)
                failed = True
    if failed and not found["launched"]:
        raise HTTPException(503, db.UNAVAILABLE)
    answer = {**found, "launchedAt": at, "launchedBy": user.username}
    return {**answer, "unrecorded": UNRECORDED} if failed else answer


@router.delete("/worklists/{wid}")
async def delete_worklist(wid: str, user: CurrentUser, lists: Lists):
    await lists.delete(user.username, wid)
    return {"ok": True}


@router.put("/worklists/{wid}/members/{who}")
async def share_worklist(
    wid: str, who: str, user: CurrentUser, lists: Lists, role: str = Body(embed=True)
):
    await lists.share(user.username, wid, who, role)
    return {"ok": True}


@router.delete("/worklists/{wid}/members/{who}")
async def unshare_worklist(wid: str, who: str, user: CurrentUser, lists: Lists):
    await lists.unshare(user.username, wid, who)
    return {"ok": True}


@router.post("/worklists/{wid}/assign")
async def assign_items(
    wid: str, user: CurrentUser, viewer: AsViewer, lists: Lists, body: dict = Body()
):
    n = await lists.assign(user.username, wid, body, visibility(viewer))
    return {"assigned": n}


@router.put("/worklists/{wid}/items/{session}")
async def set_item(
    wid: str,
    session: str,
    user: CurrentUser,
    viewer: AsViewer,
    lists: Lists,
    body: dict = Body(),
):
    return await lists.set_item(user.username, wid, session, body, visibility(viewer))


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
