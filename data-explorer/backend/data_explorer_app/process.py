"""XNAT Container Service: the commands a user may run on a kind of session or scan, the inputs
a command takes, the runs XNAT shows the user, their logs and details, and launching or
cancelling runs. Every call goes out with the user's own token, so XNAT decides who may see or
launch what."""

import asyncio
import hashlib
import itertools
import json
import math
import re
import weakref
from collections import Counter, defaultdict
from collections.abc import Awaitable, Callable, Iterable
from datetime import UTC, datetime

from fastapi import HTTPException

from . import search, xnat
from .settings import Settings

_TARGET = re.compile(rf"/experiments/({xnat.ID})(?:/scans/({xnat.ID}))?$")
_INPUT = re.compile(r"^[A-Za-z0-9_.\-]{1,100}$")
_CONTAINER = re.compile(r"^[0-9]{1,18}$")
_WORKFLOW = re.compile(r"^[0-9]{1,18}$")
# Where a live log's last poll got to, as Container Service gives it: an ISO 8601 time.
_SINCE = re.compile(r"^[0-9][0-9T:.+\-Z]{0,39}$")
LOG_FILES = ("stdout", "stderr")
# The inputs a run's record shows: what it ran on and with, not the raw values sent to launch it.
RUN_INPUTS = ("wrapper-external", "wrapper-derived", "command")
# How Container Service shows a secret input's value.
MASKED = "*****"
# Launch IDs one lookup of their targets asks about, at most.
LOOKUP_LAUNCHES = 200
MAX_INPUTS = 50
MAX_VALUE = 10000
# Container Service refuses an input value holding any of these.
ILLEGAL = (";", "&&", "||", "`", "(")
INPUT_TYPES = {"text", "password", "boolean", "select-one", "select-many"}
# The batch launch plugin's listing of the workflows a user may see, in every project at once.
WORKFLOWS_PATH = "/xapi/workflows"
WORKFLOW_PAGE = 1000
WORKFLOW_PAGES = 5
RUN_DAYS = 90
LAUNCHED = "Container launch"
# How Container Service makes every bulk launch ID: "bulk-", the login, the time in milliseconds and
# a random number below 1,000. The plugin's jobId filter matches a part of a value, so only an ID
# of this shape bounds a launch's listing to that launch.
LAUNCH_ID = re.compile(r"^bulk-[A-Za-z0-9_.-]*[0-9]{14,}$")
# The plugin's text filters take only these characters.
_LIKE = re.compile(r"[A-Za-z0-9_.\-/ ]+")
_FINAL = re.compile(r"^(complete|failed|killed|died|error)", re.IGNORECASE)
NEEDS_PLUGIN = "The Runs page needs XNAT's batch launch plugin."
# What XNAT answers to a filter on a column the plugin's listing doesn't have.
_NO_JOB_ID = re.compile(
    rb"No column corresponding to jobid\b|Filtering on column jobid is not allowed",
    re.IGNORECASE,
)
# How long the same listing for the same user is answered from memory, in seconds, so several
# tabs or views asking at once make one call to XNAT.
LISTING_FRESH = 5
_LISTED = search.Memo(LISTING_FRESH)
# How long the answer to whether the batch launch plugin lists launch IDs is kept, in seconds.
PLUGIN_FRESH = 600
_PLUGIN = search.Memo(PLUGIN_FRESH)
# Workflow listings and project run listings read from XNAT at once, over every request.
XNAT_READS_AT_ONCE = 6
_GATES: weakref.WeakKeyDictionary = weakref.WeakKeyDictionary()


def _reading() -> asyncio.Semaphore:
    """The one limit on the workflow and run listings read from XNAT at once."""
    loop = asyncio.get_running_loop()
    if loop not in _GATES:
        _GATES[loop] = asyncio.Semaphore(XNAT_READS_AT_ONCE)
    return _GATES[loop]


def require_launch(settings: Settings) -> None:
    if not settings.allow_launch:
        raise HTTPException(
            403, "Launching XNAT processing is turned off for Data Explorer here."
        )


def _check(value: str, pattern: re.Pattern, what: str) -> str:
    if not isinstance(value, str) or not pattern.match(value):
        raise HTTPException(400, f"That is not a valid {what}.")
    return value


def _wrapper(wrapper_id) -> int:
    if (
        not isinstance(wrapper_id, int)
        or isinstance(wrapper_id, bool)
        or wrapper_id <= 0
    ):
        raise HTTPException(400, "That is not a valid command.")
    return wrapper_id


def check_inputs(inputs, root: str) -> dict[str, str]:
    """Input values chosen for a command: names and values Container Service will take, never
    one for the command's own target."""
    if inputs is None:
        return {}
    if not isinstance(inputs, dict) or len(inputs) > MAX_INPUTS:
        raise HTTPException(400, "Those are not valid command inputs.")
    for name, value in inputs.items():
        if name == root or not _INPUT.match(name):
            raise HTTPException(400, "Those are not valid command inputs.")
        if not isinstance(value, str) or len(value) > MAX_VALUE:
            raise HTTPException(400, f"The value for {name} is not valid.")
        if any(s in value for s in ILLEGAL):
            raise HTTPException(
                400,
                f"The value for {name} can't hold ; && || ` or (. XNAT refuses them.",
            )
    return dict(inputs)


def _target(session: str, scan: str | None = None) -> str:
    path = f"/archive/experiments/{_check(session, xnat.XNAT_ID, 'session')}"
    return path + (
        f"/scans/{_check(scan, xnat.XNAT_ID, 'scan')}" if scan is not None else ""
    )


def _whole(value) -> int | None:
    return value if isinstance(value, int) and not isinstance(value, bool) else None


def _container(container_id) -> str:
    return _check(str(container_id), _CONTAINER, "run")


def phase(status: str) -> dict:
    """Whether a run is over (`final`) or not (`live`), and if over, how it ended. A status
    Container Service may add later counts as live, so nothing stops waiting on it."""
    if not _FINAL.match(status):
        return {"phase": "live", "outcome": None}
    return {"phase": "final", "outcome": _outcome(status)}


def _status(c: dict) -> str:
    """A run's status, kept "Failed (Killed)" once someone cancelled it: Container Service names it
    so at the kill, then the Kubernetes backend reports the stopped run as plainly Failed.
    """
    status = _text(c.get("status"), 100)
    killed = any(
        isinstance(h, dict) and h.get("status") == "kill"
        for h in c.get("history") or []
    )
    return "Failed (Killed)" if killed and status.startswith("Failed") else status


async def detail(settings: Settings, token: str, container_id) -> dict:
    """What a run ran with and made: its image, inputs, outputs, status history and exit code,
    picked from Container Service's record field by field. The environment, mounts, command
    line, labels and secrets are never read out, nor an input Container Service marks secret or
    the raw values the launcher sent. To anyone but the launcher, project owners and site data
    admins Container Service gives the status alone and redacts the command line."""
    container = _container(container_id)
    found = await xnat.json_get(settings, token, f"/xapi/containers/{container}", {})
    if not isinstance(found, dict):
        raise HTTPException(502, "XNAT did not describe the run.")
    inputs, named = [], set()
    for i in found.get("inputs") or []:
        if (
            not isinstance(i, dict)
            or i.get("type") not in RUN_INPUTS
            or i.get("sensitive")
            or not isinstance(i.get("name"), str)
            or not isinstance(i.get("value"), str)
            or i["value"] == MASKED
            or i["name"] in named
        ):
            continue
        named.add(i["name"])
        inputs.append({"name": _text(i["name"], 100), "value": _text(i["value"], 2000)})
    history = sorted(
        (h for h in found.get("history") or [] if isinstance(h, dict)),
        key=lambda h: h.get("time-recorded") or 0,
    )
    codes = [h.get("exitCode") for h in history if h.get("exitCode")]
    return {
        "id": found.get("id"),
        "status": _status(found),
        **phase(_status(found)),
        "at": found.get("status-time"),
        "user": _text(found.get("user-id"), 200),
        "image": _text(found.get("docker-image")),
        "exitCode": _text(codes[-1], 20) if codes else None,
        "redacted": found.get("command-line") == "[REDACTED]",
        "inputs": inputs,
        "outputs": [
            {
                "name": _text(o.get("name"), 200),
                "label": _text(o.get("label"), 200),
                "type": _text(o.get("type"), 100),
            }
            for o in found.get("outputs") or []
            if isinstance(o, dict)
        ],
        "history": [
            {
                "status": _text(h.get("status"), 100),
                "at": h.get("time-recorded"),
                "message": _text(h.get("message")),
                "by": (
                    _text(h.get("entity-id"), 200)
                    if h.get("entity-type") == "user"
                    else None
                ),
            }
            for h in history[-50:]
        ],
    }


async def kill(settings: Settings, token: str, project: str, container_id) -> None:
    """Stops a run. Container Service lets its launcher, the project's owners and site data
    admins do it, and answers anyone else 401."""
    require_launch(settings)
    path = (
        f"/xapi/projects/{_check(project, xnat.PROJECT_ID, 'project')}"
        f"/containers/{_container(container_id)}/kill"
    )
    await xnat.refused_as(
        xnat.post(settings, token, path),
        "XNAT did not let you cancel this run. The person who launched it, the"
        " project's owners and site data admins can.",
    )


async def log(
    settings: Settings, token: str, container_id, file: str, since: str | None
) -> dict:
    """A run's stdout or stderr, as text: all of it, or with ``since`` only what came after a
    poll of a live run. Container Service answers from the saved log file once the run is over,
    all of it again, so ``whole`` says the text replaces what was shown. A log over TEXT_BYTES
    is not returned."""
    container = _container(container_id)
    if file not in LOG_FILES:
        raise HTTPException(400, "That is not a valid log.")
    query = {"since": _check(since, _SINCE, "log position")} if since else {}
    try:
        found = await xnat.refused_as(
            xnat.json_get(
                settings,
                token,
                f"/xapi/containers/{container}/logSince/{file}",
                query,
                2 * xnat.TEXT_BYTES,
            ),
            "XNAT does not let you read this run's log. The person who launched it"
            " and the project's owners can.",
        )
    except xnat.TooLarge:
        return {
            "text": "",
            "since": None,
            "done": True,
            "whole": True,
            "tooLarge": True,
        }
    text = found.get("content") if isinstance(found, dict) else None
    if not isinstance(text, str):
        raise HTTPException(502, "XNAT did not return the log.")
    if len(text.encode()) > xnat.TEXT_BYTES:
        return {
            "text": "",
            "since": None,
            "done": True,
            "whole": True,
            "tooLarge": True,
        }
    stamp = found.get("timestamp")
    done = not isinstance(stamp, str) or stamp == "-1"
    return {
        "text": text,
        "since": None if done else stamp,
        "done": done,
        "whole": bool(found.get("fromFile")) or not since,
        "tooLarge": False,
    }


async def _site_enabled(settings: Settings, token: str, xsi_type: str) -> set[int]:
    """The wrappers for a kind of session or scan that XNAT has on site-wide."""
    found = await xnat.json_get(
        settings, token, "/xapi/commands/available/site", {"xsiType": xsi_type}
    )
    return {
        c["wrapper-id"]
        for c in (found if isinstance(found, list) else [])
        if isinstance(c, dict)
        and _whole(c.get("wrapper-id")) is not None
        and c.get("enabled") is True
    }


async def commands(
    settings: Settings, token: str, project: str, xsi_type: str
) -> list[dict]:
    """The commands XNAT offers the user for a kind of session or scan in a project and has on
    site-wide, limited to the site's list where it has one. XNAT's per-project switch is left
    aside: Container Service doesn't check it at launch."""
    project = _check(project, xnat.PROJECT_ID, "project")
    xsi_type = _check(xsi_type, xnat.XSI_TYPE, "session type")
    found, enabled = await asyncio.gather(
        xnat.json_get(
            settings,
            token,
            f"/xapi/projects/{project}/commands/available",
            {"xsiType": xsi_type},
        ),
        _site_enabled(settings, token, xsi_type),
    )
    site = {n.lower() for n in settings.processing_commands}
    return [
        {
            "wrapperId": c.get("wrapper-id"),
            "commandId": _whole(c.get("command-id")),
            "name": c.get("wrapper-name") or "",
            "label": c.get("wrapper-label") or c.get("wrapper-name") or "",
            "description": c.get("wrapper-description")
            or c.get("command-description")
            or "",
            "image": c.get("image-name") or "",
            "root": c.get("root-element-name") or "",
        }
        for c in found
        if isinstance(found, list)
        and isinstance(c, dict)
        and c.get("wrapper-id") in enabled
        and (
            not site
            or str(c.get("wrapper-name") or "").lower() in site
            or str(c.get("command-name") or "").lower() in site
        )
    ]


def _text(value, limit: int = 500) -> str:
    return value[:limit] if isinstance(value, str) else ""


async def _contexts(settings: Settings, token: str, wrapper_id: int) -> list[str]:
    """The XNAT types a wrapper runs on, from the commands XNAT shows the user."""
    found = await xnat.json_get(settings, token, "/xapi/commands", {})
    for c in found if isinstance(found, list) else []:
        for w in (c.get("xnat") if isinstance(c, dict) else None) or []:
            if isinstance(w, dict) and w.get("id") == wrapper_id:
                return [
                    x
                    for x in w.get("contexts") or []
                    if isinstance(x, str) and xnat.XSI_TYPE.match(x)
                ][:20]
    raise HTTPException(404, "XNAT has no such command.")


async def offered(
    settings: Settings, token: str, wrapper_id: int, projects: Iterable[str]
) -> dict[str, dict | HTTPException]:
    """A wrapper's command in each of these projects as `commands` gives it, asked for the types
    the wrapper runs on, or why the user can't run it there."""
    wrapper_id = _wrapper(wrapper_id)
    contexts = await _contexts(settings, token, wrapper_id)

    async def one(project: str) -> dict | HTTPException:
        try:
            for xsi_type in contexts:
                for c in await commands(settings, token, project, xsi_type):
                    if c["wrapperId"] == wrapper_id:
                        return c
        except HTTPException as exc:
            return exc
        return HTTPException(
            403, "XNAT doesn't offer you this command, or it is turned off."
        )

    projects = list(dict.fromkeys(projects))
    return dict(zip(projects, await asyncio.gather(*(one(p) for p in projects))))


async def inputs(
    settings: Settings,
    token: str,
    project: str,
    wrapper_id: int,
    root: str,
    session: str,
    scan: str | None = None,
) -> list[dict]:
    """The inputs a user may set on a command, with this project's defaults, as Container
    Service's bulk launcher shows them for one sample target. Every input taken from the target
    is derived there, so what is left is the command's own settings. A secret's value is never
    returned."""
    project = _check(project, xnat.PROJECT_ID, "project")
    wrapper_id = _wrapper(wrapper_id)
    root = _check(root, xnat.XNAT_ID, "command input")
    found = await xnat.json_get(
        settings,
        token,
        f"/xapi/projects/{project}/wrappers/{wrapper_id}/bulklaunch",
        {"sampleTarget": _target(session, scan), "rootElement": root},
    )
    if not isinstance(found, dict):
        raise HTTPException(502, "XNAT did not describe the command's inputs.")
    values = {
        v.get("name"): v.get("values")
        for v in found.get("input-values") or []
        if isinstance(v, dict)
    }
    out = []
    for c in found.get("input-config") or []:
        if not isinstance(c, dict):
            continue
        name, kind = c.get("name"), c.get("input-type")
        if (
            not isinstance(name, str)
            or not _INPUT.match(name)
            or name == root
            or kind in ("derived", "static")
            or c.get("user-settable") is False
        ):
            continue
        given = values.get(name)
        first = given[0] if isinstance(given, list) and given else {}
        default = first.get("value") if isinstance(first, dict) else None
        secret = kind == "password"
        out.append(
            {
                "name": name,
                "label": _text(c.get("label")) or name,
                "description": _text(c.get("description"), 2000),
                "type": kind if kind in INPUT_TYPES else "other",
                "required": bool(c.get("required")),
                "advanced": bool(c.get("advanced")),
                "options": [
                    t for o in (c.get("select-values") or [])[:200] if (t := _text(o))
                ],
                "default": (
                    ""
                    if secret or not isinstance(default, str)
                    else default[:MAX_VALUE]
                ),
                "hasDefault": isinstance(default, str) and default != "",
            }
        )
    return out


async def workflows(
    settings: Settings,
    token: str,
    login: str,
    mine: bool,
    days: int,
    job: str | None = None,
    project: str | None = None,
) -> tuple[list[dict], bool]:
    """The Container Service workflows of the last `days` days the user may see in any project,
    or only those they launched, or only those of the bulk launch `job` or in `project`, newest
    first, from the batch launch plugin's listing, and whether the listing was cut at
    WORKFLOW_PAGES pages, so older ones may be left out; one launch's is never cut. The same
    listing for the same user is answered from memory for LISTING_FRESH seconds."""
    key = (_user_key(token), login if mine else None, days, job, project)
    return await _LISTED.get(
        key, lambda: _workflows(settings, token, login, mine, days, job, project)
    )


async def lists_launches(settings: Settings, token: str) -> bool:
    """Whether XNAT's batch launch plugin lists each workflow's launch ID (jobId), which
    launching needs: its listing filtered by one answers. Kept for PLUGIN_FRESH seconds once
    XNAT says either way (no listing, or no jobId column); False, not kept, while XNAT fails
    otherwise."""
    try:
        return await _PLUGIN.get(None, lambda: _lists_launches(settings, token))
    except HTTPException:
        return False


async def _lists_launches(settings: Settings, token: str) -> bool:
    body = {
        "data_type": "xdat:user",
        "sortable": True,
        "days": 1,
        "page": 1,
        "size": 1,
        "sort_col": "wfid",
        "sort_dir": "desc",
        "filters": {"jobId": {"backend": "sql_string", "like": "bulk-"}},
    }
    async with _reading():
        status, answer = await xnat.post_answer(settings, token, WORKFLOWS_PATH, body)
    if status == 200:
        return True
    if status in (404, 405) or (status == 500 and _NO_JOB_ID.search(answer)):
        return False
    raise HTTPException(502, f"XNAT answered {status}.")


def _user_key(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()[:24]


async def _workflows(
    settings: Settings,
    token: str,
    login: str,
    mine: bool,
    days: int,
    job: str | None,
    project: str | None,
) -> tuple[list[dict], bool]:
    filters = {"justification": {"backend": "sql_string", "like": LAUNCHED}}
    for name, value in (
        ("createUser", login if mine else None),
        ("jobId", job),
        ("externalId", project),
    ):
        # The plugin matches a part of the value; the rows are kept below only where it is all.
        part = max(_LIKE.findall(value), key=len, default="") if value else ""
        if part:
            filters[name] = {"backend": "sql_string", "like": part}
        elif name == "jobId" and value:
            return [], False
    out = []
    # One launch's listing is read to its end; it holds no more than that launch.
    for page in itertools.count(1) if job else range(1, WORKFLOW_PAGES + 1):
        body = {
            "data_type": "xdat:user",
            "sortable": True,
            "days": days,
            "page": page,
            "size": WORKFLOW_PAGE,
            "sort_col": "wfid",
            "sort_dir": "desc",
            "filters": filters,
        }
        try:
            async with _reading():
                found = await xnat.post_json(settings, token, WORKFLOWS_PATH, body)
        except HTTPException as exc:
            if exc.status_code == 404:
                raise HTTPException(501, NEEDS_PLUGIN) from None
            raise
        rows = (
            [w for w in found if isinstance(w, dict)] if isinstance(found, list) else []
        )
        out += [
            w
            for w in rows
            if w.get("justification") == LAUNCHED
            and _WORKFLOW.match(str(w.get("wfid") or ""))
            and (not mine or w.get("createUser") == login)
            and (job is None or w.get("jobId") == job)
            and (project is None or w.get("externalId") == project)
        ]
        if len(rows) < WORKFLOW_PAGE:
            return out, False
    return out, True


def days_since(at: datetime) -> int:
    """Days enough to read back to a day before `at`."""
    if at.tzinfo is None:
        at = at.replace(tzinfo=UTC)
    return math.ceil(max((datetime.now(UTC) - at).total_seconds(), 0) / 86400) + 1


def _row(w: dict) -> dict:
    """A listed workflow: the target of a launch, its project, the bulk launch it was part of
    (none for a workflow of its own), its status and why it failed, and its container once
    made."""
    return {
        "workflow": str(w["wfid"]),
        "session": _text(w.get("id"), 200),
        "project": _text(w.get("externalId"), 200),
        "launch": _text(w.get("jobId"), 200),
        "status": _text(w.get("status"), 200),
        "details": _text(w.get("details"), 2000),
        "container": _text(str(w.get("comments") or ""), 200),
        "pipeline": _text(w.get("pipelineName"), 200),
        "user": _text(w.get("createUser"), 200),
        "at": _text(str(w.get("launchTime") or ""), 40),
    }


def _as_target(w: dict) -> dict:
    """A listed workflow as the page reads a launch's target: its session and project, its status
    and whether it is going or how it ended, whether its container was made, and, for one that
    ended without a container, XNAT's reason."""
    state = phase(w["status"])
    made = bool(w["container"])
    return {
        "launch": w["launch"],
        "workflow": w["workflow"],
        "session": w["session"],
        "project": w["project"],
        "status": _text(w["status"], 100),
        **state,
        "made": made,
        "reason": (
            _text(w["details"] or w["status"])
            if state["phase"] == "final" and not made
            else ""
        ),
        "user": w["user"],
        "at": w["at"],
        "pipeline": w["pipeline"],
    }


async def runs(
    settings: Settings, token: str, project: str, only: dict[str, str] | None = None
) -> list[dict]:
    """The project's containers XNAT shows this user, each with the command, the launch it was
    part of, who launched it and when, and the session, and the scan for a scan's run, it ran on.
    XNAT shows a user the runs they launched, and every run in a project they own. A run's first
    history entry is its creation, a few seconds after the launch that queued it. With `only`,
    just the runs of those XNAT workflows, each of the launch `only` gives it; else each run's
    launch comes from the plugin's listing of the project's workflows of the last RUN_DAYS days,
    and without the plugin each run is a launch of its own."""
    project = _check(project, xnat.PROJECT_ID, "project")
    async with _reading():
        found = await xnat.json_get(
            settings, token, f"/xapi/projects/{project}/containers", {}
        )
    found = [c for c in found if isinstance(c, dict)] if isinstance(found, list) else []
    workflow = {
        id(c): w for c in found if _WORKFLOW.match(w := str(c.get("workflow-id") or ""))
    }
    if only is not None:
        found = [c for c in found if workflow.get(id(c)) in only]
        jobs = only
    else:
        try:
            listed, _ = await workflows(
                settings, token, "", False, RUN_DAYS, project=project
            )
        except HTTPException as exc:
            if exc.status_code != 501:
                raise
            listed = []
        jobs = {r["workflow"]: r["launch"] for r in map(_row, listed)}
    out = []
    for c in found:
        on = next(
            (
                (i.get("name"), m)
                for i in c.get("inputs") or []
                if isinstance(i, dict)
                and i.get("type") == "wrapper-external"
                and (m := _TARGET.search(str(i.get("value") or "")))
            ),
            None,
        )
        if not on:
            continue
        recorded = [
            h.get("time-recorded")
            for h in c.get("history") or []
            if isinstance(h, dict)
        ]
        times = [
            t for t in recorded if isinstance(t, int) and not isinstance(t, bool)
        ] or [t for t in recorded if isinstance(t, str) and len(t) <= 40]
        out.append(
            {
                "id": c.get("id"),
                "session": on[1].group(1),
                "scan": on[1].group(2),
                "wrapperId": c.get("wrapper-id"),
                "commandId": c.get("command-id"),
                "root": _text(on[0], 100),
                "image": _text(c.get("docker-image")),
                "status": _status(c),
                **phase(_status(c)),
                "at": c.get("status-time"),
                "launched": min(times) if times else None,
                "launch": jobs.get(workflow.get(id(c), ""), ""),
                "workflow": workflow.get(id(c), ""),
                "user": _text(c.get("user-id"), 200),
                "backend": _text(c.get("backend"), 40),
            }
        )
    return out


async def all_runs(settings: Settings, token: str, login: str, mine: bool) -> dict:
    """The runs of the user's Container Service workflows, or of every one they may see, in every
    project, and each of those workflows as a target of its launch, run or not: the plugin's
    listing names the workflows with their launches, then each project that holds one is read.
    Lists the projects whose runs XNAT didn't list, and says whether the listing was cut.
    """
    flows, cut = await workflows(settings, token, login, mine, RUN_DAYS)
    rows = list(map(_row, flows))
    by_project: dict[str, dict[str, str]] = defaultdict(dict)
    for w in rows:
        if xnat.PROJECT_ID.fullmatch(w["project"]):
            by_project[w["project"]][w["workflow"]] = w["launch"]
    projects = sorted(by_project)

    async def one(project: str) -> list[dict] | None:
        try:
            found = await runs(settings, token, project, by_project[project])
        except HTTPException:
            return None
        return [dict(r, project=project) for r in found]

    lists = await asyncio.gather(*(one(p) for p in projects))
    return {
        "runs": [r for found in lists if found for r in found],
        "targets": sorted(map(_as_target, rows), key=lambda t: int(t["workflow"])),
        "failed": [p for p, found in zip(projects, lists) if found is None],
        "truncated": cut,
    }


async def _members(
    settings: Settings,
    token: str,
    login: str,
    mine: bool,
    launches: Iterable[str],
    days: int = RUN_DAYS,
) -> list[dict]:
    """Every workflow of each of these bulk launches of the last `days` days, from the plugin's
    listing of that launch, one call each."""

    async def one(launch: str) -> list[dict]:
        found, _ = await workflows(settings, token, login, mine, days, job=launch)
        return [_row(w) for w in found]

    found = await asyncio.gather(*map(one, dict.fromkeys(launches)))
    return [w for rows in found for w in rows]


async def launch_targets(
    settings: Settings, token: str, launches: list[str], days: int
) -> list[dict]:
    """Every target of these bulk launches of the last `days` days that Container Service made a
    workflow for."""
    out = map(_as_target, await _members(settings, token, "", False, launches, days))
    return sorted(out, key=lambda t: (t["launch"], int(t["workflow"])))


def _outcome(status) -> str:
    status = str(status or "")
    if re.match(r"^complete", status, re.IGNORECASE):
        return "complete"
    if re.match(r"^(killed|failed \(killed\))", status, re.IGNORECASE):
        return "cancelled"
    return "failed"


async def _label(settings: Settings, token: str, run: dict, named: dict) -> str | None:
    """A run's command as the Runs page names it, from the command's wrappers; '' where XNAT
    doesn't name it, None where XNAT failed to answer."""
    command = run.get("commandId")
    if command not in named:
        try:
            named[command] = await wrappers(settings, token, command)
        except HTTPException as exc:
            named[command] = [] if exc.status_code in (400, 404) else None
    if named[command] is None:
        return None
    return next(
        (w["label"] for w in named[command] if w["wrapperId"] == run.get("wrapperId")),
        "",
    )


async def finished_launches(
    settings: Settings,
    token: str,
    login: str,
    days: int,
    told: Callable[[list[str]], Awaitable[set[str]]],
    made,
) -> tuple[list[dict], int, list[str]]:
    """The user's launches of the last `days` days whose every target has ended and that `told`
    doesn't name, each with its bulk launches, command, projects, sessions and outcomes, and how
    many launches are still going. A launch made from Data Explorer (`made.of` names it by any
    of its bulk launches, and `made.recent` gives the user's of the last `days` days, workflows
    or not) is all its bulk launches, one per project, and is going while a project is still to
    answer or until each lists as many workflows as XNAT took targets in it; one in which XNAT
    took no target is never told of. Any other is the targets
    Container Service queued together in one bulk launch, and a workflow without one is a launch
    of its own. Each bulk launch is read whole from the plugin's listing of its launch ID, back to
    the day before it was made where that is known. A launch's runs, its command's name and how
    each run ended come from the projects' runs, as the Runs page shows them; a target without a
    run there counts by its workflow's status. A launch that has ended but whose project's runs
    or command XNAT failed to give is named apart, to be told of on a later check."""
    flows, _ = await workflows(settings, token, login, True, days)
    rows = list(map(_row, flows))
    ids = sorted({w["launch"] for w in rows if w["launch"]})
    here = await made.of(ids) if ids else {}
    groups: dict[str, list[dict]] = defaultdict(list)
    parts: dict[str, list[str]] = {}
    since: dict[str, datetime] = {}
    taken: dict[str, dict[str, int]] = {}
    pending: set[str] = set()

    def place(launch: dict) -> str:
        key = launch["id"]
        parts[key] = sorted(launch["launchIds"])
        since[key] = launch["at"]
        taken[key] = launch["taken"]
        if launch["pending"]:
            pending.add(key)
        return key

    for launch in await made.recent():
        if launch["pending"] or any(launch["taken"].values()):
            groups[place(launch)]
    for w in rows:
        if w["launch"] in here:
            key = place(here[w["launch"]])
        else:
            key = w["launch"] or f"wf-{w['workflow']}"
            parts[key] = [w["launch"]] if w["launch"] else []
        groups[key].append(w)
    final = {
        k for k, ws in groups.items() if all(_FINAL.match(w["status"]) for w in ws)
    }
    going = len(groups) - len(final)
    final -= await told(sorted(final)) if final else set()
    whole = sorted(k for k in final if parts[k])
    read = await asyncio.gather(
        *(
            _members(
                settings,
                token,
                login,
                True,
                parts[k],
                days_since(since[k]) if k in since else RUN_DAYS,
            )
            for k in whole
        )
    )
    for k, more in zip(whole, read, strict=True):
        seen = {x["workflow"] for x in groups[k]}
        groups[k] += [w for w in more if w["workflow"] not in seen]

    def settled(key: str, ws: list[dict]) -> bool:
        listed = Counter(w["launch"] for w in ws)
        return (
            key not in pending
            and all(_FINAL.match(w["status"]) for w in ws)
            and all(listed[launch] >= n for launch, n in taken.get(key, {}).items())
        )

    ended = {k: ws for k, ws in groups.items() if k in final and settled(k, ws)}
    going += len(final) - len(ended)
    by_project: dict[str, dict[str, str]] = defaultdict(dict)
    for ws in ended.values():
        for w in ws:
            if xnat.PROJECT_ID.fullmatch(w["project"]):
                by_project[w["project"]][w["workflow"]] = w["launch"]
    projects = sorted(by_project)
    found = await asyncio.gather(
        *(runs(settings, token, p, by_project[p]) for p in projects),
        return_exceptions=True,
    )
    by_workflow, unread = {}, set()
    for project, result in zip(projects, found, strict=True):
        if isinstance(result, BaseException) and not isinstance(result, HTTPException):
            raise result
        if isinstance(result, list):
            by_workflow.update({r["workflow"]: r for r in result})
        else:
            unread.add(project)
    done, untold, named = [], [], {}
    for key, ws in ended.items():
        ran = [by_workflow.get(w["workflow"]) for w in ws]
        if any(r and r["phase"] == "live" for r in ran):
            going += 1
            continue
        if {w["project"] for w in ws} & unread:
            untold.append(key)
            continue
        first = next((r for r in ran if r), None)
        label = await _label(settings, token, first, named) if first else ""
        if label is None:
            untold.append(key)
            continue
        done.append(
            {
                "launch": key,
                "launches": parts[key],
                "command": label or _text(ws[0]["pipeline"], 100),
                "projects": sorted({_text(w["project"], 100) for w in ws}),
                "sessions": len({w["session"] for w in ws}),
                "outcomes": Counter(
                    r["outcome"] if r else _outcome(w["status"])
                    for w, r in zip(ws, ran, strict=True)
                ),
            }
        )
    return done, going, untold


async def wrappers(settings: Settings, token: str, command_id) -> list[dict]:
    """The names of a command's wrappers, to label its runs, and the XNAT types each runs on. A
    label two wrappers share gets each wrapper's name after it."""
    if (
        not isinstance(command_id, int)
        or isinstance(command_id, bool)
        or command_id <= 0
    ):
        raise HTTPException(400, "That is not a valid command.")
    found = await xnat.json_get(settings, token, f"/xapi/commands/{command_id}", {})
    named = [
        (
            w.get("id"),
            _text(w.get("name"), 200),
            _text(w.get("label"), 200),
            [
                c
                for c in w.get("contexts") or []
                if isinstance(c, str) and xnat.XSI_TYPE.match(c)
            ][:20],
        )
        for w in (found.get("xnat") if isinstance(found, dict) else None) or []
        if isinstance(w, dict) and isinstance(w.get("id"), int)
    ]
    shared = Counter(label for _, _, label, _ in named if label)
    return [
        {
            "wrapperId": wid,
            "name": name,
            "label": (
                f"{label} ({name})" if shared[label] > 1 and name else label or name
            ),
            "contexts": contexts,
        }
        for wid, name, label, contexts in named
    ]


def targets_of(
    sessions: list[str], scans: dict[str, list[str]]
) -> list[tuple[str, str | None]]:
    """A launch's targets: each session, and each scan by its session."""
    return [(s, None) for s in sessions] + [
        (session, scan) for session, ids in scans.items() for scan in ids
    ]


async def launch(
    settings: Settings,
    token: str,
    wrapper_id: int,
    root: str,
    targets: list[tuple[str, str | None]],
    project_of: dict[str, str],
    chosen: dict | None = None,
    record=None,
    stored: dict | None = None,
) -> dict:
    """Launches one wrapper on each target, a session or one of its scans, one bulk launch per
    project, with the same input values for every run; a project where XNAT doesn't offer the user
    its command is refused like one XNAT refuses. Sessions are placed in projects from a lookup as
    the user, never from the request. A worklist's `stored` command must still label the wrapper
    as XNAT does.
    `record` is told the projects before the first bulk launch goes out (`start`), then each
    project's bulk launch and how many targets XNAT took in it as soon as XNAT answers
    (`answered`; '' and 0 where it refused the project).
    """
    require_launch(settings)
    wrapper_id = _wrapper(wrapper_id)
    root = _check(root, xnat.XNAT_ID, "command input")
    chosen = check_inputs(chosen, root)
    if not targets or len({s for s, _ in targets}) > search.MAX_SESSIONS:
        raise HTTPException(
            400, f"Launch on one to {search.MAX_SESSIONS:,} sessions at a time."
        )
    by_project: dict[str, list[str]] = defaultdict(list)
    for sid, scan in dict.fromkeys(targets):
        if sid not in project_of:
            raise HTTPException(
                404,
                f"{_check(sid, xnat.XNAT_ID, 'session')} is not in your XNAT projects.",
            )
        by_project[project_of[sid]].append(_target(sid, scan))
    allowed = await offered(settings, token, wrapper_id, by_project)
    for command in allowed.values():
        if isinstance(command, HTTPException):
            continue
        if command["root"] != root:
            raise HTTPException(400, "That is not what the command runs on.")
        if stored is not None and stored.get("label") != command["label"]:
            raise HTTPException(
                409,
                "XNAT labels this worklist's command differently now. "
                "Its owner can choose the command again.",
            )
    if record:
        await record.start(sorted(by_project))
    launched, failed, refused = 0, [], []
    # Each session XNAT took a run for, by its bulk launch, and each it took none for, with why;
    # for scan targets, the scans of each session it took and those it refused, with why.
    launch_ids: dict[str, str] = {}
    why: dict[str, str] = {}
    scans: dict[str, dict] = {}

    def scan_of(m, taken: bool, reason: str = "") -> None:
        if m.group(2) is None:
            return
        entry = scans.setdefault(m.group(1), {"launched": [], "refused": {}})
        if taken:
            entry["launched"].append(m.group(2))
        else:
            entry["refused"].setdefault(m.group(2), reason)

    for project, paths in by_project.items():
        body = {**chosen, root: json.dumps(paths)}
        path = f"/xapi/projects/{_check(project, xnat.PROJECT_ID, 'project')}/wrappers/{wrapper_id}"
        try:
            if isinstance(allowed[project], HTTPException):
                raise allowed[project]
            report = await xnat.post_json(
                settings, token, f"{path}/root/{root}/bulklaunch", body
            )
        except HTTPException as exc:
            refused.append(exc)
            reason = f"{project}: {exc.detail}"[:200]
            failed += [reason] * len(paths)
            for p in paths:
                m = _TARGET.search(p)
                why.setdefault(m.group(1), reason)
                scan_of(m, False, reason)
            if record:
                await record.answered(project, "", 0)
            continue
        report = report if isinstance(report, dict) else {}
        launch = _text(report.get("bulk-launch-id"), 200)
        taken = 0
        for s in report.get("successes") or []:
            if not isinstance(s, dict):
                continue
            launched += 1
            taken += 1
            if m := _TARGET.search(_param(s, root)):
                launch_ids[m.group(1)] = launch
                scan_of(m, True)
        if record:
            await record.answered(project, launch if taken else "", taken)
        for f in report.get("failures") or []:
            if not isinstance(f, dict):
                continue
            reason = str(f.get("message") or "")[:200]
            failed.append(reason)
            if m := _TARGET.search(_param(f, root)):
                why.setdefault(m.group(1), reason)
                scan_of(m, False, reason)
    if len(refused) == len(by_project):
        raise refused[0]
    messages = list(dict.fromkeys(failed))[:5]
    return {
        "launched": launched,
        "failed": len(failed),
        "messages": messages,
        "sessions": list(launch_ids),
        "launchIds": launch_ids,
        "refused": {s: r for s, r in why.items() if s not in launch_ids},
        "scans": scans,
    }


async def kept_inputs(
    settings: Settings,
    token: str,
    command: dict,
    project: str,
    target: tuple[str, str | None],
    given: dict | None,
) -> dict[str, str]:
    """A worklist launch's input values: those its owners keep on the worklist that the launcher
    may set, and the passwords the launcher types, which are never kept. Container Service's bulk
    launcher says which inputs the launcher may set and which are passwords, read for one
    target."""
    found = await inputs(
        settings, token, project, command["wrapperId"], command["root"], *target
    )
    settable = {i["name"] for i in found}
    secret = {i["name"] for i in found if i["type"] == "password"}
    kept = {
        k: v
        for k, v in (command.get("inputs") or {}).items()
        if k in settable and k not in secret
    }
    kept.update((k, v) for k, v in (given or {}).items() if k in secret)
    return kept


def picks(words: str, scan: dict) -> bool:
    """Whether a worklist's choice of scans, comma-separated words, takes this scan: every scan
    when it has none, else those whose type or series description holds one."""
    wanted = [w.strip().lower() for w in words.split(",") if w.strip()]
    names = f"{scan.get('type') or ''} {scan.get('desc') or ''}".lower()
    return not wanted or any(w in names for w in wanted)


NOT_PICKED = "Not one of the scans this worklist runs on."


def with_left_out(found: dict, left: set[tuple[str, str]], reason: str) -> dict:
    """A launch's answer with the targets left out of it as refused, with why."""
    if not left:
        return found
    found = {
        **found,
        "failed": found["failed"] + len(left),
        "messages": list(dict.fromkeys([*found["messages"], reason]))[:5],
        "refused": dict(found["refused"]),
        "scans": {s: dict(t) for s, t in found["scans"].items()},
    }
    for session, scan in sorted(left):
        entry = found["scans"].setdefault(session, {"launched": [], "refused": {}})
        entry["refused"] = {**entry["refused"], scan: reason}
        if session not in found["launchIds"]:
            found["refused"].setdefault(session, reason)
    return found


def _param(entry: dict, root: str) -> str:
    """The target a bulk launch's success or failure entry was for."""
    params = entry.get("params")
    return str(params.get(root) or "") if isinstance(params, dict) else ""


_OWNERS_ONLY = "XNAT lets only the project's owners change its command defaults."


def _settings_path(settings: Settings, project: str, wrapper_id) -> str:
    require_launch(settings)
    project = _check(project, xnat.PROJECT_ID, "project")
    return f"/xapi/projects/{project}/wrappers/{_wrapper(wrapper_id)}"


async def save_defaults(
    settings: Settings, token: str, project: str, wrapper_id, values
) -> None:
    """Sets a project's default values for a command's inputs. Container Service keeps one
    configuration per project, laid over the site's, and replaces it whole, so this writes back
    the configuration it reads with only these defaults changed, as XNAT's own settings page
    does. ``enable=false`` leaves Container Service's own on/off switch for the project as it
    is."""
    path = _settings_path(settings, project, wrapper_id) + "/config"
    values = check_inputs(values, "")
    config = await xnat.refused_as(
        xnat.json_get(settings, token, path, {}), _OWNERS_ONLY
    )
    inputs = config.get("inputs") if isinstance(config, dict) else None
    if not isinstance(inputs, dict):
        raise HTTPException(502, "XNAT did not describe the command's settings.")
    for name, value in values.items():
        if not isinstance(inputs.get(name), dict):
            raise HTTPException(400, f"{name} is not an input of this command.")
        inputs[name]["default-value"] = value
    await xnat.refused_as(
        xnat.post(settings, token, path, config, {"enable": "false"}), _OWNERS_ONLY
    )
