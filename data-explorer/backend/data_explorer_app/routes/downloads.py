"""Downloads: one zip XNAT builds for many sessions, a download tab's plan and progress, and a
single file or resource streamed from XNAT, each as the signed-in user."""

import logging

from fastapi import APIRouter, Body, Query, Request

from .. import db, downloads, search, xnat
from ..auth import CurrentUser
from .deps import AsViewer, Config, Downloads

log = logging.getLogger(__name__)
router = APIRouter(prefix="/api")


async def _index(viewer: search.Viewer, sessions) -> dict[str, tuple]:
    """The requested sessions the user can read, by XNAT project and labels there."""
    if not isinstance(sessions, list) or not 0 < len(sessions) <= search.MAX_SESSIONS:
        return {}
    found = await search.placed(viewer, [s for s in sessions if isinstance(s, str)])
    return {
        sid: (s["project"], s["subjectLabel"], s["label"], sid)
        for sid, s in found.items()
    }


@router.post("/archive/prepare")
async def prepare_archive(
    user: CurrentUser,
    viewer: AsViewer,
    settings: Config,
    history: Downloads,
    body: dict = Body(),
):
    index = await _index(viewer, body.get("sessions"))
    plan = downloads.check(body, index)
    found = await downloads.prepare(settings, user.token, plan, index)
    try:
        await history.record(
            user.username,
            "part" if body.get("part") else "zip",
            plan,
            found["id"],
            found["size"],
        )
    except db.OUTAGES:
        log.warning("Could not log a download for %s.", user.username)
    return found


@router.post("/archive/size")
async def archive_size(
    user: CurrentUser, viewer: AsViewer, settings: Config, body: dict = Body()
):
    """The exact size of what a download would hold, from XNAT's catalog, for selections too
    large to list file by file in the dialog. Not logged: nothing is downloaded."""
    index = await _index(viewer, body.get("sessions"))
    found = await downloads.prepare(
        settings, user.token, downloads.check(body, index), index
    )
    return {"size": found["size"]}


@router.get("/downloads")
async def list_downloads(user: CurrentUser, history: Downloads):
    return {"downloads": await history.recent(user.username)}


@router.post("/downloads")
async def create_download(
    user: CurrentUser, viewer: AsViewer, history: Downloads, body: dict = Body()
):
    plan = downloads.check(body, await _index(viewer, body.get("sessions")))
    mode = "parts" if body.get("mode") == "parts" else "folder"
    did = await history.record(user.username, mode, plan, download_id=body.get("id"))
    return {"id": did}


@router.get("/downloads/{download_id}")
async def get_download(download_id: str, user: CurrentUser, history: Downloads):
    return await history.get(user.username, download_id)


@router.patch("/downloads/{download_id}")
async def update_download(
    download_id: str, user: CurrentUser, history: Downloads, body: dict = Body()
):
    await history.progress(user.username, download_id, body)
    return {"ok": True}


@router.get("/archive/{catalog_id}")
async def download_archive(
    catalog_id: str,
    user: CurrentUser,
    settings: Config,
    name: str = Query("data-explorer.zip", max_length=120),
):
    return await downloads.archive(settings, user.token, catalog_id, name)


@router.get("/download/{path:path}")
async def download(path: str, request: Request, user: CurrentUser, settings: Config):
    return await xnat.download(
        settings, user.token, "/" + path, dict(request.query_params)
    )


@router.get("/text/{path:path}")
async def text(path: str, user: CurrentUser, settings: Config):
    return await xnat.text(settings, user.token, "/" + path)
