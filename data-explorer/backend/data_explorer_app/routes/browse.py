"""Reading XNAT as the signed-in user: projects, their sessions and subjects, a session and its
scans, Find and the quick search; and the one field the app writes on a scan."""

import asyncio
import logging
import re
from urllib.parse import quote

from fastapi import APIRouter, Body, HTTPException, Query, Request

from .. import db, details, llm, projects, search, views, worklists, xnat
from ..auth import CurrentUser
from .deps import (
    AsViewer,
    Config,
    Directory,
    UserProjects,
    session_types,
    user_projects,
)

SCAN_XSI = re.compile(r"^[a-z]+:[A-Za-z0-9]+ScanData$")
NOT_YOURS = "This session is not in your XNAT projects."

log = logging.getLogger(__name__)
router = APIRouter(prefix="/api")


async def one_session(viewer: search.Viewer, session_id: str) -> dict:
    """A session the user can read, under its XNAT project, or 404."""
    found = (
        (await search.placed(viewer, [session_id])).get(session_id)
        if xnat.XNAT_ID.fullmatch(session_id)
        else None
    )
    if not found:
        raise HTTPException(404, NOT_YOURS)
    return found


@router.get("/projects")
async def list_projects(
    request: Request, user: CurrentUser, people: Directory, fresh: bool = False
):
    found = await user_projects(request, user, renew=fresh)
    try:
        await people.xnat_seen(user.username)
    except db.OUTAGES:
        log.warning("Could not record that %s has an XNAT account.", user.username)
    return {"projects": projects.fold(found)}


@router.get("/projects/counts")
async def project_counts(
    request: Request, user: CurrentUser, settings: Config, found: UserProjects
):
    shown = projects.fold(found)
    wanted = [x["id"] for p in shown for x in (p.get("parts") or [p]) if x["id"]]
    counts, built = await request.app.state.counts.get(
        settings, user.username, user.token, wanted
    )
    return {
        "counts": views.counts_for(shown, counts),
        "built": built.isoformat() if built else None,
    }


@router.get("/projects/{project}/sessions")
async def project_sessions(
    project: str,
    request: Request,
    viewer: AsViewer,
    q: str | None = Query(None, max_length=200),
    modality: list[str] | None = Query(None, max_length=50),
    start: str | None = Query(None, alias="from", max_length=10),
    end: str | None = Query(None, alias="to", max_length=10),
    sort: str | None = Query(None, max_length=20),
    dir: str | None = Query(None, max_length=4),  # noqa: A002
    page: int = 1,
    size: int = 50,
):
    return await views.project_sessions(
        viewer,
        request.app.state.searches,
        project,
        q,
        modality,
        start,
        end,
        sort,
        dir,
        page,
        size,
    )


@router.get("/projects/{project}/sessions/ids")
async def project_session_ids(
    project: str,
    request: Request,
    viewer: AsViewer,
    q: str | None = Query(None, max_length=200),
    modality: list[str] | None = Query(None, max_length=50),
    start: str | None = Query(None, alias="from", max_length=10),
    end: str | None = Query(None, alias="to", max_length=10),
    sort: str | None = Query(None, max_length=20),
    dir: str | None = Query(None, max_length=4),  # noqa: A002
    limit: int = search.MAX_SESSIONS,
):
    return await views.project_session_ids(
        viewer,
        request.app.state.searches,
        project,
        q,
        modality,
        start,
        end,
        sort,
        dir,
        limit,
    )


@router.get("/projects/{project}/subjects")
async def project_subjects(
    project: str,
    request: Request,
    viewer: AsViewer,
    q: str | None = Query(None, max_length=200),
    sort: str | None = Query(None, max_length=20),
    dir: str | None = Query(None, max_length=4),  # noqa: A002
    page: int = 1,
    size: int = 50,
):
    return await views.project_subjects(
        viewer, request.app.state.searches, project, q, sort, dir, page, size
    )


@router.get("/projects/{project}/subjects/{subject}/sessions")
async def subject_sessions(project: str, subject: str, viewer: AsViewer):
    return await views.subject_sessions(viewer, project, subject)


@router.post("/sessions/lookup")
async def lookup_sessions(viewer: AsViewer, body: dict = Body()):
    return {
        "sessions": await search.lookup(viewer, search.session_ids(body.get("ids")))
    }


@router.post("/sessions/scan-types")
async def scan_types(viewer: AsViewer, body: dict = Body()):
    return await views.scan_types(viewer, body.get("ids"))


@router.get("/sessions/{session_id}")
async def get_session(session_id: str, viewer: AsViewer):
    return await one_session(viewer, session_id)


@router.get("/sessions/{session_id}/scans")
async def scans(session_id: str, user: CurrentUser, settings: Config):
    return {"scans": await details.scans(settings, user.token, session_id)}


@router.get("/sessions/{session_id}/scans/{scan_id}/resources")
async def scan_resources(
    session_id: str, scan_id: str, user: CurrentUser, settings: Config
):
    return {
        "resources": await details.scan_resources(
            settings, user.token, session_id, scan_id
        )
    }


@router.get("/sessions/{session_id}/scans/{scan_id}/images")
async def scan_images(
    session_id: str, scan_id: str, user: CurrentUser, settings: Config
):
    return {"urls": await details.images(settings, user.token, session_id, scan_id)}


@router.get("/sessions/{session_id}/scans/{scan_id}/dicom")
async def dicom_header(
    session_id: str,
    scan_id: str,
    user: CurrentUser,
    settings: Config,
    project: str = Query(max_length=64),
):
    return {
        "tags": await details.dicom_header(
            settings, user.token, project, session_id, scan_id
        )
    }


@router.get("/sessions/{session_id}/scans/{scan_id}/thumbnail")
async def scan_thumbnail(
    session_id: str, scan_id: str, user: CurrentUser, settings: Config
):
    return await xnat.get(
        settings,
        user.token,
        f"/xapi/experiments/{session_id}/scan/{scan_id}/thumbnail",
        {},
    )


@router.get("/sessions/{session_id}/scans/{scan_id}/snapshot")
async def scan_snapshot(
    session_id: str, scan_id: str, user: CurrentUser, settings: Config
):
    return await xnat.get(
        settings,
        user.token,
        f"/xapi/experiments/{session_id}/scan/{scan_id}/snapshot",
        {},
    )


@router.get("/sessions/{session_id}/files")
async def session_files(session_id: str, user: CurrentUser, settings: Config):
    return {"groups": await details.files(settings, user.token, session_id)}


@router.get("/sessions/{session_id}/extras")
async def session_extras(session_id: str, user: CurrentUser, settings: Config):
    return await details.extras(settings, user.token, session_id)


@router.put("/scans/{session_id}/{scan_id}/quality")
async def set_scan_quality(
    session_id: str,
    scan_id: str,
    user: CurrentUser,
    viewer: AsViewer,
    settings: Config,
    body: dict = Body(),
):
    """The one field the app writes on a scan, as the signed-in user: XNAT decides who may."""
    quality = body.get("quality")
    if quality not in worklists.QUALITY:
        raise HTTPException(400, "Quality is usable, questionable or unusable.")
    await one_session(viewer, session_id)
    scans = await xnat.rows(
        settings, user.token, f"/data/experiments/{session_id}/scans", {}
    )
    xsi = next(
        (str(s.get("xsiType") or "") for s in scans if s.get("ID") == scan_id), None
    )
    if xsi is None:
        raise HTTPException(404, "This scan is not in the session.")
    if not SCAN_XSI.match(xsi):
        raise HTTPException(502, "XNAT did not say what kind of scan this is.")
    await xnat.put_fields(
        settings,
        user.token,
        f"/data/experiments/{session_id}/scans/{quote(scan_id, safe='')}",
        {"xsiType": xsi, f"{xsi}/quality": quality},
    )
    return {"quality": quality}


@router.get("/find/interpret")
async def interpret(
    request: Request,
    user: CurrentUser,
    settings: Config,
    q: str = Query(min_length=2, max_length=500),
):
    found, types = await asyncio.gather(
        user_projects(request, user), session_types(request, user)
    )
    found = [p for p in found if p["role"] != "none"]
    counts, _ = await request.app.state.counts.get(
        settings, user.username, user.token, [p["id"] for p in found]
    )
    held = {k for c in counts.values() for k in ("MR", "CT", "PET", "other") if c[k]}
    named = {"MR": "MR", "CT": "CT", "PET": "PT"}
    modalities = {named[k] for k in held if k in named}
    if "other" in held:
        modalities |= {
            search.MODALITY_OF.get(t.lower(), "")
            for t in types
            if search.MODALITY_OF.get(t.lower()) not in ("MR", "CT", "PT")
        }
    return await llm.interpret(settings, q, llm.vocabulary(found, modalities))


@router.post("/find")
async def find(request: Request, viewer: AsViewer, body: dict = Body()):
    return await views.find(viewer, request.app.state.searches, body)


@router.get("/find/{token}")
async def find_page(
    token: str,
    request: Request,
    viewer: AsViewer,
    page: int = 1,
    sort: str | None = Query(None, max_length=20),
    dir: str | None = Query(None, max_length=4),  # noqa: A002
):
    return await views.find_page(
        viewer, request.app.state.searches, token, page, sort, dir
    )


@router.get("/find/{token}/ids")
async def find_ids(
    token: str, request: Request, viewer: AsViewer, limit: int = search.MAX_SESSIONS
):
    return await views.find_ids(viewer, request.app.state.searches, token, limit)


@router.get("/quick")
async def quick(
    viewer: AsViewer, found: UserProjects, q: str = Query(min_length=2, max_length=64)
):
    return await views.quick(viewer, projects.fold(found), q)
