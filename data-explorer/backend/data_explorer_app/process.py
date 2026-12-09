"""XNAT Container Service for processing worklists: the commands a user may run on a kind of
session, the runs that user launched, and launching one command on many sessions. Every call
goes out with the user's own token, so XNAT decides who may see or launch what."""

import json
import re
from collections import defaultdict

from fastapi import HTTPException

from . import xnat
from .settings import Settings

_ID = re.compile(r"^[A-Za-z0-9_\-][A-Za-z0-9_.\-]{0,127}$")
_XSI = re.compile(r"^[A-Za-z0-9_]{1,32}:[A-Za-z0-9_]{1,64}$")
_SESSION = re.compile(r"/experiments/([A-Za-z0-9_\-][A-Za-z0-9_.\-]{0,127})")
MAX_LAUNCH = 200


def _check(value: str, pattern: re.Pattern, what: str) -> str:
    if not isinstance(value, str) or not pattern.match(value):
        raise HTTPException(400, f"That is not a valid {what}.")
    return value


async def _json(settings: Settings, token: str, path: str, query: dict[str, str]):
    body, content_type = await xnat.fetch(
        settings, token, path, query, settings.max_json_bytes
    )
    if content_type != "application/json":
        raise HTTPException(502, "XNAT did not return JSON.")
    return json.loads(body)


async def commands(
    settings: Settings, token: str, project: str, xsi_type: str
) -> list[dict]:
    project = _check(project, _ID, "project")
    xsi_type = _check(xsi_type, _XSI, "session type")
    found = await _json(
        settings,
        token,
        f"/xapi/projects/{project}/commands/available",
        {"xsiType": xsi_type},
    )
    return [
        {
            "wrapperId": c.get("wrapper-id"),
            "name": c.get("wrapper-name") or "",
            "label": c.get("wrapper-label") or c.get("wrapper-name") or "",
            "description": c.get("wrapper-description")
            or c.get("command-description")
            or "",
            "image": c.get("image-name") or "",
            "root": c.get("root-element-name") or "",
            "enabled": bool(c.get("enabled")),
        }
        for c in found
        if isinstance(found, list) and isinstance(c, dict)
    ]


async def runs(
    settings: Settings, token: str, project: str, username: str
) -> list[dict]:
    """The project's containers that this user launched."""
    project = _check(project, _ID, "project")
    found = await _json(settings, token, f"/xapi/projects/{project}/containers", {})
    out = []
    for c in found if isinstance(found, list) else []:
        if not isinstance(c, dict) or c.get("user-id") != username:
            continue
        session = next(
            (
                m.group(1)
                for i in c.get("inputs") or []
                if isinstance(i, dict)
                and i.get("type") == "wrapper-external"
                and (m := _SESSION.search(str(i.get("value") or "")))
            ),
            None,
        )
        if session:
            out.append(
                {
                    "id": c.get("id"),
                    "session": session,
                    "wrapperId": c.get("wrapper-id"),
                    "status": c.get("status") or "",
                    "at": c.get("status-time"),
                }
            )
    return out


async def launch(
    settings: Settings,
    token: str,
    wrapper_id: int,
    root: str,
    sessions: list[str],
    project_of: dict[str, str],
) -> dict:
    """Launches one wrapper on each session, one bulk launch per project. Sessions are placed in
    projects from the user's own index, never from the request."""
    if not settings.allow_launch:
        raise HTTPException(
            403, "Launching XNAT processing is turned off for Data Explorer here."
        )
    if not isinstance(wrapper_id, int) or wrapper_id <= 0:
        raise HTTPException(400, "That is not a valid command.")
    root = _check(root, _ID, "command input")
    if not sessions or len(sessions) > MAX_LAUNCH:
        raise HTTPException(400, f"Launch on one to {MAX_LAUNCH} sessions at a time.")
    by_project: dict[str, list[str]] = defaultdict(list)
    for sid in dict.fromkeys(sessions):
        if sid not in project_of:
            raise HTTPException(
                404, f"{_check(sid, _ID, 'session')} is not in your XNAT projects."
            )
        by_project[project_of[sid]].append(sid)
    launched, failed = 0, []
    for project, ids in by_project.items():
        body = {root: json.dumps([f"/archive/experiments/{sid}" for sid in ids])}
        path = f"/xapi/projects/{_check(project, _ID, 'project')}/wrappers/{wrapper_id}"
        report = await xnat.post_json(
            settings, token, f"{path}/root/{root}/bulklaunch", body
        )
        report = report if isinstance(report, dict) else {}
        launched += len(report.get("successes") or [])
        failed += [
            str(f.get("message") or "")[:200]
            for f in report.get("failures") or []
            if isinstance(f, dict)
        ]
    messages = list(dict.fromkeys(failed))[:5]
    return {"launched": launched, "failed": len(failed), "messages": messages}
