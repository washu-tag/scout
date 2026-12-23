"""Whether someone a worklist is shared with can open its sessions, as far as its owner can tell.
A worklist never shares images: each reader sees only the sessions their own XNAT access shows.
The owner reads each project's people from XNAT as themselves; site-wide access and a site that
lists people only to administrators don't show there, so someone missing from a project's people
may not be able to open its sessions, and a project the owner can't read the people of is left
unchecked."""

import asyncio

from fastapi import HTTPException

from . import xnat
from .settings import Settings

# Projects checked per share, the ones holding the most of the worklist's sessions first.
MAX_PROJECTS = 20


def _name(row: dict) -> str:
    return (
        " ".join(x for x in (row.get("firstname"), row.get("lastname")) if x)
        or row.get("login")
        or ""
    )


async def _people(settings: Settings, token: str, project: str) -> list[dict] | None:
    try:
        return await xnat.rows(settings, token, f"/data/projects/{project}/users", {})
    except HTTPException:
        return None


async def missing(
    settings: Settings,
    token: str,
    login: str,
    spans: list[str],
    mine: dict[str, dict],
) -> tuple[list[dict], int]:
    """Of the projects a worklist spans, those whose people, read as the owner, don't include
    the XNAT login `login`, each with whether the owner can add people to it and its owners'
    names; and how many projects went unchecked. Public projects need no check."""
    asked = [
        p
        for p in spans
        if xnat.PROJECT_ID.fullmatch(p)
        and (mine.get(p) or {}).get("access") != "public"
    ]
    checked = asked[:MAX_PROJECTS]
    found = await asyncio.gather(*(_people(settings, token, p) for p in checked))
    out, unchecked = [], len(asked) - len(checked)
    for project, rows in zip(checked, found):
        if rows is None:
            unchecked += 1
            continue
        if any(r.get("login") == login for r in rows):
            continue
        owners = {
            _name(r)
            for r in rows
            if r.get("GROUP_ID") == f"{project}_owner" and _name(r)
        }
        held = mine.get(project) or {}
        out.append(
            {
                "id": project,
                "name": held.get("name") or project,
                "canAdd": held.get("role") == "owner",
                "owners": sorted(owners)[:5],
            }
        )
    return out, unchecked
