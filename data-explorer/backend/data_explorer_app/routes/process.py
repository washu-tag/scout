"""XNAT Container Service as the signed-in user: commands and their inputs, runs, their logs and
details, launching, cancelling, project defaults, and the notice that a launch has ended."""

import logging

from fastapi import APIRouter, Body, HTTPException, Query, Request

from .. import notices, process, search, xnat
from ..auth import CurrentUser
from .deps import AsViewer, Config, Notices, projects_of, viewer_of

# Launches ended this many days ago still get their notice.
NOTICE_DAYS = 7

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/api/process")


@router.get("/commands")
async def commands(
    user: CurrentUser, settings: Config, project: str, xsiType: str  # noqa: N803
):
    return {"commands": await process.commands(settings, user.token, project, xsiType)}


@router.get("/commands/{command_id}")
async def wrappers(command_id: int, user: CurrentUser, settings: Config):
    return {"wrappers": await process.wrappers(settings, user.token, command_id)}


@router.get("/inputs")
async def inputs(
    user: CurrentUser,
    settings: Config,
    project: str,
    root: str,
    session: str,
    wrapper_id: int = Query(alias="wrapperId"),
    scan: str | None = None,
):
    return {
        "inputs": await process.inputs(
            settings, user.token, project, wrapper_id, root, session, scan
        )
    }


@router.get("/runs")
async def runs(
    request: Request,
    user: CurrentUser,
    settings: Config,
    project: str | None = None,
    mine: bool = True,
):
    if project is None:
        readable = () if mine else (await viewer_of(request, user)).readable
        return await process.all_runs(
            settings, user.token, xnat.login(user.username), mine, readable
        )
    return {"runs": await process.runs(settings, user.token, project)}


@router.post("/launches")
async def launches(
    request: Request,
    user: CurrentUser,
    settings: Config,
    launch: list[str] = Body([], alias="launches"),
    sessions: list[str] | None = Body(None, max_length=search.MAX_SESSIONS),
    mine: bool = Body(True),
):
    """Every target of the bulk launches `launches` that XNAT made a workflow for, on `sessions`
    where those are known: of the caller's own launches, or with `mine` false of anyone's in
    projects the caller can read."""
    wanted = list(dict.fromkeys(launch))
    if len(wanted) > process.MAX_LAUNCH or not all(
        0 < len(x) <= 200 and x.isprintable() for x in wanted
    ):
        raise HTTPException(400, "Those are not valid launches.")
    if sessions is not None:
        sessions = search.session_ids(sessions)
    if not wanted:
        return {"targets": []}
    scope = (
        {"login": xnat.login(user.username)}
        if mine
        else {"projects": (await viewer_of(request, user)).readable}
    )
    return {
        "targets": await process.launch_targets(
            settings, user.token, wanted, sessions, **scope
        )
    }


@router.post("/notify")
async def notify(
    request: Request,
    user: CurrentUser,
    settings: Config,
    told: Notices,
):
    """Tells the user of each of their launches that has ended since they were last told. A
    user's first check records the launches that had already ended as told, without a notice.
    `pending` counts the launches still going and the notices not sent yet, whether another tab
    holds them or the launchpad refused them, so the browser keeps checking. Without XNAT's
    batch launch plugin nothing is pending, so it stops."""
    if not settings.notifications_url:
        return {"pending": 0, "sent": 0}
    first = None

    async def already(keys: list[str]) -> set[str]:
        nonlocal first
        first = await told.first_check(user.username)
        if first:
            await told.mark_told(user.username, keys)
            return set(keys)
        return await told.told(user.username, keys)

    try:
        done, pending = await process.finished_launches(
            settings, user.token, xnat.login(user.username), NOTICE_DAYS, already
        )
    except HTTPException as exc:
        if exc.status_code != 501:
            raise
        return {"pending": 0, "sent": 0}
    if first is None:
        await told.first_check(user.username)
    sent = 0
    for launch in done:
        key = launch["launch"]
        if not await told.claim(user.username, key):
            pending += 1
            continue
        result = await notices.runs_finished(
            settings, request.app.state.oidc, user.username, launch
        )
        if result == "sent":
            await told.sent(user.username, key)
            sent += 1
        elif (
            result == "refused"
            and await told.refused(user.username, key) >= notices.REFUSALS
        ):
            await told.sent(user.username, key)
            logger.warning(
                "The launchpad refused the notice for launch %r %d times; gave up.",
                key,
                notices.REFUSALS,
            )
        else:
            if result == "failed":
                await told.release(user.username, key)
            pending += 1
    return {"pending": pending, "sent": sent}


@router.get("/runs/{container}")
async def run(container: str, user: CurrentUser, settings: Config):
    return await process.detail(settings, user.token, container)


@router.get("/runs/{container}/log/{file}")
async def log(
    container: str,
    file: str,
    user: CurrentUser,
    settings: Config,
    since: str | None = Query(None, max_length=40),
):
    return await process.log(settings, user.token, container, file, since)


@router.put("/settings/{project}/{wrapper_id}/defaults")
async def defaults(
    project: str,
    wrapper_id: int,
    user: CurrentUser,
    settings: Config,
    inputs: dict[str, str] = Body(embed=True),
):
    await process.save_defaults(settings, user.token, project, wrapper_id, inputs)
    return {"ok": True}


@router.post("/runs/{container}/kill")
async def kill(
    container: str,
    user: CurrentUser,
    settings: Config,
    project: str = Body(embed=True),
):
    await process.kill(settings, user.token, project, container)
    return {"ok": True}


@router.post("/launch")
async def launch(
    user: CurrentUser,
    viewer: AsViewer,
    settings: Config,
    wrapper_id: int = Body(alias="wrapperId"),
    root: str = Body(),
    sessions: list[str] = Body([], max_length=process.MAX_LAUNCH),
    scans: list[dict[str, str]] = Body([], max_length=process.MAX_LAUNCH),
    inputs: dict[str, str] | None = Body(None),
):
    targets = [(s, None) for s in sessions] + [
        (t.get("session"), t.get("scan")) for t in scans
    ]
    return await process.launch(
        settings,
        user.token,
        wrapper_id,
        root,
        targets,
        await projects_of(viewer, [s for s, _ in targets]),
        inputs,
    )
