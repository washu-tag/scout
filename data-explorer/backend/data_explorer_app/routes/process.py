"""XNAT Container Service as the signed-in user: commands and their inputs, runs, their logs and
details, launching, cancelling, project defaults, and the notice that a launch has ended."""

import logging
from datetime import datetime

from fastapi import APIRouter, Body, HTTPException, Query, Request

from .. import db, notices, process, search, xnat
from ..auth import CurrentUser
from ..delivery import UNRECORDED, Mine, Recorder
from .deps import AsViewer, Config, Made, Notices, projects_of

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
    user: CurrentUser,
    settings: Config,
    made: Made,
    project: str | None = None,
    mine: bool = True,
):
    """A project's runs, or the user's (or everyone's) in every project with their workflows as
    targets, each of those with the launch from Data Explorer its bulk launch was made in
    (`madeIn`), where it was, and what each such launch expects (`fromHere`): its bulk launches,
    the targets XNAT took in each, and whether a project is still to answer."""
    if project is not None:
        return {"runs": await process.runs(settings, user.token, project)}
    found = await process.all_runs(
        settings, user.token, xnat.login(user.username), mine
    )
    ids = sorted(
        {r["launch"] for r in [*found["runs"], *found["targets"]] if r["launch"]}
    )
    by = await made.of(ids) if ids else {}
    for r in [*found["runs"], *found["targets"]]:
        if r["launch"] in by:
            r["madeIn"] = by[r["launch"]]["id"]
    found["fromHere"] = {
        m["id"]: {k: m[k] for k in ("launchIds", "taken", "pending")}
        for m in by.values()
    }
    return found


@router.post("/launches")
async def launches(
    user: CurrentUser,
    settings: Config,
    launch: list[str] = Body([], alias="launches"),
    since: datetime | None = Body(None),
):
    """Every target of the bulk launches `launches` that XNAT made a workflow for and shows the
    user, read back to a day before `since`, when the oldest of them was launched, or else
    RUN_DAYS."""
    wanted = list(dict.fromkeys(launch))
    if len(wanted) > process.LOOKUP_LAUNCHES or not all(
        len(x) <= 200 and process.LAUNCH_ID.fullmatch(x) for x in wanted
    ):
        raise HTTPException(400, "Those are not valid launches.")
    if not wanted:
        return {"targets": []}
    days = process.RUN_DAYS if since is None else process.days_since(since)
    return {"targets": await process.launch_targets(settings, user.token, wanted, days)}


@router.post("/notify")
async def notify(
    request: Request,
    user: CurrentUser,
    settings: Config,
    told: Notices,
    made: Made,
):
    """Tells the user of each of their launches that has ended since they were last told. A
    user's first check records the launches it found ended as told, without a notice.
    `going` counts the launches still going and `unsent` the ended ones whose notice wasn't sent
    this time, whether another tab holds it, the launchpad refused it, the send failed or XNAT
    failed to give its runs, so the browser keeps checking. Without XNAT's batch launch plugin
    there are none, so it stops."""
    if not settings.notifications_url:
        return {"going": 0, "unsent": 0, "sent": 0}

    async def already(keys: list[str]) -> set[str]:
        return await told.told(user.username, keys)

    try:
        done, going, untold = await process.finished_launches(
            settings,
            user.token,
            xnat.login(user.username),
            NOTICE_DAYS,
            already,
            Mine(made, user.username, NOTICE_DAYS),
        )
    except HTTPException as exc:
        if exc.status_code != 501:
            raise
        return {"going": 0, "unsent": 0, "sent": 0}
    if await told.first_check(user.username):
        await told.mark_told(user.username, [d["launch"] for d in done] + untold)
        return {"going": going, "unsent": 0, "sent": 0}
    sent, unsent = 0, len(untold)
    for launch in done:
        key = launch["launch"]
        if not await told.claim(user.username, key):
            unsent += 1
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
            unsent += 1
    return {"going": going, "unsent": unsent, "sent": sent}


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
    made: Made,
    wrapper_id: int = Body(alias="wrapperId"),
    root: str = Body(),
    sessions: list[str] = Body([], max_length=search.MAX_SESSIONS),
    scans: dict[str, list[str]] = Body({}),
    inputs: dict[str, str] | None = Body(None),
):
    """Launches a command on sessions, or on scans grouped by session ({session: [scan]})."""
    targets = process.targets_of(sessions, scans)
    placed = await projects_of(viewer, [s for s, _ in targets])
    record = Recorder(made, user.username)
    try:
        found = await process.launch(
            settings, user.token, wrapper_id, root, targets, placed, inputs, record
        )
    finally:
        await record.close()
    if record.failed and not found["launched"]:
        raise HTTPException(503, db.UNAVAILABLE)
    return {**found, "unrecorded": UNRECORDED} if record.failed else found
