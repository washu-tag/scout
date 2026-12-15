"""XNAT Container Service: the commands a user may run on a kind of session or scan, the inputs
a command takes, the runs XNAT shows the user, their logs and details, and launching or
cancelling runs. Every call goes out with the user's own token, so XNAT decides who may see or
launch what."""

import asyncio
import hashlib
import json
import re
from collections import Counter, defaultdict
from collections.abc import Awaitable, Callable, Iterable

from fastapi import HTTPException

from . import details, search, xnat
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
MAX_LAUNCH = 200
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
# The plugin's text filters take only these characters.
_LIKE = re.compile(r"^[A-Za-z0-9_.\-/ ]+$")
_FINAL = re.compile(r"^(complete|failed|killed|died|error)", re.IGNORECASE)
NEEDS_PLUGIN = "The Runs page needs XNAT's batch launch plugin."
# Container Service's record of each target of a launch: the session, its project, the bulk
# launch it was part of (its job ID), its status and why it failed, and its container once made.
WORKFLOW = "wrk:workflowData"
_WORKFLOW_COLUMNS = (
    ("WRK_WORKFLOWDATA_ID", "workflow"),
    ("ID", "session"),
    ("ExternalID", "project"),
    ("jobID", "launch"),
    ("status", "status"),
    ("details", "details"),
    ("comments", "container"),
    ("pipeline_name", "pipeline"),
    ("justification", "justification"),
    ("meta/insert_user/login", "user"),
)
# Launch, workflow or session IDs one search asks about, at most.
IDS_PER_SEARCH = 500
# How long the same workflow search by the same user is answered from memory, in seconds, so
# several tabs or views asking at once make one search.
SEARCH_FRESH = 5
_SEARCHED = search.Memo(SEARCH_FRESH)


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


async def commands(
    settings: Settings, token: str, project: str, xsi_type: str
) -> list[dict]:
    """The commands XNAT offers for a kind of session or scan in a project, limited to the site's
    list where it has one."""
    project = _check(project, xnat.PROJECT_ID, "project")
    xsi_type = _check(xsi_type, xnat.XSI_TYPE, "session type")
    found = await xnat.json_get(
        settings,
        token,
        f"/xapi/projects/{project}/commands/available",
        {"xsiType": xsi_type},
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
        and (
            not site
            or str(c.get("wrapper-name") or "").lower() in site
            or str(c.get("command-name") or "").lower() in site
        )
    ]


def _text(value, limit: int = 500) -> str:
    return value[:limit] if isinstance(value, str) else ""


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


async def launch_workflows(
    settings: Settings,
    token: str,
    *,
    login: str | None = None,
    projects: Iterable[str] | None = None,
    launches: Iterable[str] | None = None,
    workflows: Iterable[str] | None = None,
    sessions: Iterable[str] | None = None,
) -> list[dict]:
    """Container Service's workflows, one per target of a launch, read by an XNAT search: the
    ones `login` launched, or the ones in `projects`, and of those only the bulk launches
    `launches`, the workflows `workflows`, or those on `sessions`. Results are limited to the
    caller's launches (`login`) or to projects the caller can read (`projects`). Naming the
    sessions keeps a search by launch ID quick. The same search by the same user is answered
    from memory for SEARCH_FRESH seconds."""
    if (login is None) == (projects is None):
        raise ValueError("Give a launcher or projects.")
    allowed = None if projects is None else set(projects)
    if allowed is not None and not allowed:
        return []
    asked = [
        None if ids is None else tuple(dict.fromkeys(ids))
        for ids in (launches, workflows, sessions)
    ]
    if any(ids == () for ids in asked):
        return []
    key = (
        hashlib.sha256(token.encode()).hexdigest()[:24],
        login,
        None if allowed is None else tuple(sorted(allowed)),
        *asked,
    )
    return await _SEARCHED.get(
        key, lambda: _search_workflows(settings, token, login, allowed, *asked)
    )


async def _search_workflows(
    settings: Settings,
    token: str,
    login: str | None,
    allowed: set[str] | None,
    launches: tuple[str, ...] | None,
    workflows: tuple[str, ...] | None,
    sessions: tuple[str, ...] | None,
) -> list[dict]:
    scope = (
        search.criterion(f"{WORKFLOW}/meta/insert_user/login", "=", login)
        if login is not None
        else search.either(
            search.criterion(f"{WORKFLOW}/ExternalID", "=", p) for p in sorted(allowed)
        )
    )
    where = [search.criterion(f"{WORKFLOW}/justification", "=", LAUNCHED), scope]
    narrowing: list[list[str]] = [[]]
    for field, ids in (
        ("ID", sessions),
        ("jobID", launches),
        ("WRK_WORKFLOWDATA_ID", workflows),
    ):
        if ids is None:
            continue
        narrowing = [
            [
                *extra,
                search.either(
                    search.criterion(f"{WORKFLOW}/{field}", "=", i)
                    for i in ids[n : n + IDS_PER_SEARCH]
                ),
            ]
            for extra in narrowing
            for n in range(0, len(ids), IDS_PER_SEARCH)
        ]
    columns = [
        search.Column(WORKFLOW, f"{WORKFLOW}/{f}", h) for f, h in _WORKFLOW_COLUMNS
    ]
    found = await asyncio.gather(
        *(
            xnat.search(
                settings, token, search.bundle(WORKFLOW, columns, where + extra), {}
            )
            for extra in narrowing
        )
    )
    out: dict[str, dict] = {}
    for result in found:
        keys = xnat.columns(result)
        for r in xnat.results(result):
            w = {
                h: _text(str(r.get(keys.get(h, "")) or ""), 2000)
                for _, h in _WORKFLOW_COLUMNS
            }
            if (
                _WORKFLOW.match(w["workflow"])
                and w["justification"] == LAUNCHED
                and (sessions is None or w["session"] in sessions)
                and (login is None or w["user"] == login)
                and (allowed is None or w["project"] in allowed)
            ):
                out[w["workflow"]] = w
    return list(out.values())


async def workflows(
    settings: Settings, token: str, login: str, mine: bool, days: int
) -> tuple[list[dict], bool]:
    """The Container Service workflows of the last `days` days the user may see in any project,
    or only those they launched, newest first, from the batch launch plugin's listing, and
    whether the listing was cut at WORKFLOW_PAGES pages, so older ones may be left out.
    """
    filters = {"justification": {"backend": "sql_string", "like": LAUNCHED}}
    if mine and _LIKE.match(login):
        filters["createUser"] = {"backend": "sql_string", "like": login}
    out = []
    for page in range(1, WORKFLOW_PAGES + 1):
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
        ]
        if len(rows) < WORKFLOW_PAGE:
            return out, False
    return out, True


async def _listed(
    settings: Settings,
    token: str,
    login: str,
    mine: bool,
    days: int,
    projects: Iterable[str] = (),
) -> tuple[list[dict], bool]:
    """The workflows the plugin lists for the user, of their own launches or of everyone's in
    `projects`, as launch_workflows gives them, and whether the listing was cut."""
    flows, cut = await workflows(settings, token, login, mine, days)
    found = await launch_workflows(
        settings,
        token,
        workflows=[str(w["wfid"]) for w in flows],
        **({"login": login} if mine else {"projects": projects}),
    )
    return found, cut


async def runs(
    settings: Settings, token: str, project: str, only: dict[str, str] | None = None
) -> list[dict]:
    """The project's containers XNAT shows this user, each with the command, the launch it was
    part of, who launched it and when, and the session, and the scan for a scan's run, it ran on.
    XNAT shows a user the runs they launched, and every run in a project they own. A run's first
    history entry is its creation, a few seconds after the launch that queued it. With `only`,
    just the runs of those XNAT workflows, each of the launch `only` gives it; else each run's
    launch is read from the project's workflows."""
    project = _check(project, xnat.PROJECT_ID, "project")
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
        rows = await launch_workflows(
            settings,
            token,
            projects=[project],
            workflows=[workflow[id(c)] for c in found if id(c) in workflow],
        )
        jobs = {w["workflow"]: w["launch"] for w in rows}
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


async def all_runs(
    settings: Settings,
    token: str,
    login: str,
    mine: bool,
    projects: Iterable[str],
) -> dict:
    """The runs of the user's launches of the last RUN_DAYS days, or of everyone's in the
    projects they can read (`projects`), in every project: the plugin's listing names the
    workflows, a search of those gives their launches and projects, then each project that holds
    one is read. Lists the projects whose runs XNAT didn't list, and says whether the listing was
    cut."""
    flows, cut = await _listed(settings, token, login, mine, RUN_DAYS, projects)
    by_project: dict[str, dict[str, str]] = defaultdict(dict)
    for w in flows:
        if xnat.PROJECT_ID.fullmatch(w["project"]):
            by_project[w["project"]][w["workflow"]] = w["launch"]
    projects = sorted(by_project)
    gate = asyncio.Semaphore(6)

    async def one(project: str) -> list[dict] | None:
        async with gate:
            try:
                found = await runs(settings, token, project, by_project[project])
            except HTTPException:
                return None
        return [dict(r, project=project) for r in found]

    lists = await asyncio.gather(*(one(p) for p in projects))
    return {
        "runs": [r for found in lists if found for r in found],
        "failed": [p for p, found in zip(projects, lists) if found is None],
        "truncated": cut,
    }


async def launch_targets(
    settings: Settings,
    token: str,
    launches: list[str],
    sessions: list[str] | None = None,
    login: str | None = None,
    projects: Iterable[str] | None = None,
) -> list[dict]:
    """Every target of these bulk launches that Container Service made a workflow for, limited
    to the caller's launches (`login`) or to the projects they can read (`projects`): its
    session and project, its status and whether it is going or how it ended, whether its
    container was made, and, for one that ended without a container, XNAT's reason."""
    wanted = set(launches)
    rows = await launch_workflows(
        settings,
        token,
        login=login,
        projects=projects,
        launches=launches,
        sessions=sessions,
    )
    out = []
    for w in rows:
        if w["launch"] not in wanted:
            continue
        state = phase(w["status"])
        made = bool(w["container"])
        out.append(
            {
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
            }
        )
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
) -> tuple[list[dict], int]:
    """The user's launches of the last `days` days whose every target has ended and that `told`
    doesn't name, each with its command, sessions and outcomes, and how many launches are still
    going. A launch is the targets Container Service queued together, read whole by its launch
    ID; a workflow without one is a launch of its own. A launch's runs, its command's name and
    how each run ended come from the projects' runs, as the Runs page shows them; a target
    without a run there counts by its workflow's status. A launch whose project's runs or
    command XNAT failed to give is told of on a later check."""
    flows, _ = await _listed(settings, token, login, True, days)
    groups: dict[str, list[dict]] = defaultdict(list)
    for w in flows:
        groups[w["launch"] or f"wf-{w['workflow']}"].append(w)
    final = {
        k for k, ws in groups.items() if all(_FINAL.match(w["status"]) for w in ws)
    }
    going = len(groups) - len(final)
    final -= await told(sorted(final)) if final else set()
    whole = sorted(k for k in final if not k.startswith("wf-"))
    if whole:
        for w in await launch_workflows(settings, token, login=login, launches=whole):
            if w["launch"] in final and w not in groups[w["launch"]]:
                groups[w["launch"]].append(w)
    ended = {
        k: ws
        for k, ws in groups.items()
        if k in final and all(_FINAL.match(w["status"]) for w in ws)
    }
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
    done, named = [], {}
    for key, ws in ended.items():
        ran = [by_workflow.get(w["workflow"]) for w in ws]
        if {w["project"] for w in ws} & unread or any(
            r and r["phase"] == "live" for r in ran
        ):
            going += 1
            continue
        first = next((r for r in ran if r), None)
        label = await _label(settings, token, first, named) if first else ""
        if label is None:
            going += 1
            continue
        done.append(
            {
                "launch": key,
                "command": label or _text(ws[0]["pipeline"], 100),
                "project": _text(ws[0]["project"], 100),
                "sessions": len({w["session"] for w in ws}),
                "outcomes": Counter(
                    r["outcome"] if r else _outcome(w["status"])
                    for w, r in zip(ws, ran, strict=True)
                ),
            }
        )
    return done, going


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


async def launch(
    settings: Settings,
    token: str,
    wrapper_id: int,
    root: str,
    targets: list[tuple[str, str | None]],
    project_of: dict[str, str],
    chosen: dict | None = None,
) -> dict:
    """Launches one wrapper on each target, a session or one of its scans, one bulk launch per
    project, with the same input values for every run. Sessions are placed in projects from a
    lookup as the user, never from the request."""
    require_launch(settings)
    wrapper_id = _wrapper(wrapper_id)
    root = _check(root, xnat.XNAT_ID, "command input")
    chosen = check_inputs(chosen, root)
    if not targets or len(targets) > MAX_LAUNCH:
        raise HTTPException(
            400, f"Launch on one to {MAX_LAUNCH} sessions or scans at a time."
        )
    by_project: dict[str, list[str]] = defaultdict(list)
    for sid, scan in dict.fromkeys(targets):
        if sid not in project_of:
            raise HTTPException(
                404,
                f"{_check(sid, xnat.XNAT_ID, 'session')} is not in your XNAT projects.",
            )
        by_project[project_of[sid]].append(_target(sid, scan))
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
            continue
        report = report if isinstance(report, dict) else {}
        launch = _text(report.get("bulk-launch-id"), 200)
        for s in report.get("successes") or []:
            if not isinstance(s, dict):
                continue
            launched += 1
            if m := _TARGET.search(_param(s, root)):
                launch_ids[m.group(1)] = launch
                scan_of(m, True)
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
    """A worklist launch's input values: those its owners keep on the worklist, and of the rest
    only what the launcher types, a password, which is never kept. Container Service's bulk
    launcher says which inputs are passwords, read for one target."""
    kept = dict(command.get("inputs") or {})
    extra = {k: v for k, v in (given or {}).items() if k not in kept}
    if extra:
        found = await inputs(
            settings, token, project, command["wrapperId"], command["root"], *target
        )
        secret = {i["name"] for i in found if i["type"] == "password"}
        kept.update((k, v) for k, v in extra.items() if k in secret)
    return kept


def picks(words: str, scan: dict) -> bool:
    """Whether a worklist's choice of scans, comma-separated words, takes this scan: every scan
    when it has none, else those whose type or series description holds one."""
    wanted = [w.strip().lower() for w in words.split(",") if w.strip()]
    names = f"{scan.get('type') or ''} {scan.get('desc') or ''}".lower()
    return not wanted or any(w in names for w in wanted)


NOT_PICKED = "Not one of the scans this worklist runs on."


async def left_out(
    settings: Settings, token: str, words: str, targets: list[tuple[str, str | None]]
) -> set[tuple[str, str]]:
    """The scan targets the worklist's choice of scans doesn't take."""
    by_session: dict[str, set[str]] = defaultdict(set)
    for session, scan in targets:
        if scan is not None:
            by_session[session].add(scan)
    if not words or not by_session:
        return set()
    gate = asyncio.Semaphore(6)

    async def one(session: str) -> set[str]:
        async with gate:
            found = await details.scans(settings, token, session)
        return {s["id"] for s in found if picks(words, s)}

    taken = await asyncio.gather(*map(one, by_session))
    return {
        (session, scan)
        for (session, asked), ok in zip(by_session.items(), taken, strict=True)
        for scan in asked - ok
    }


def with_left_out(found: dict, left: set[tuple[str, str]], reason: str) -> dict:
    """A launch's answer with the targets left out of it as refused, with why."""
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
