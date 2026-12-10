"""The projects a user can open, with their role in each, and every project's session counts.
Everything is fetched as that user, so it holds only what XNAT shows them."""

import asyncio
import logging
import time
from datetime import UTC, datetime

from fastapi import HTTPException

from . import xnat
from .search import INACTIVE_ID, Column, bundle
from .settings import Settings

log = logging.getLogger(__name__)

GROUP_ROLES = {"Owners": "owner", "Members": "member", "Collaborators": "collaborator"}
# XNAT's listing of the projects whose subjects the user may read, so whose data they can open.
# It leaves out the projects a site-wide group opens, so membership in one is asked separately.
READ_PERMISSION = {"permissions": "read", "dataType": "xnat:subjectData"}
SITE_WIDE_GROUPS = {"ALL_DATA_ACCESS", "ALL_DATA_ADMIN"}
PROJECT_COLUMNS = (
    "ID,secondary_ID,name,description,pi_firstname,pi_lastname,xnat:projectData/active"
)
ACTIVE_COLUMN = "xnat:projectdata/active"
PROJECT_ROOT = "xnat:projectData"
# Session counts per project; "other" is XNAT's count of sessions of every other type.
COUNT_FIELDS = {
    "MR": "PROJ_MR_COUNT",
    "CT": "PROJ_CT_COUNT",
    "PET": "PROJ_PET_COUNT",
    "other": "PROJ_UT_COUNT",
}


def _active(row: dict) -> str | None:
    return next((str(v) for k, v in row.items() if k.lower() == ACTIVE_COLUMN), None)


def _group(row: dict) -> str:
    return next(
        (str(v or "") for k, v in row.items() if k.startswith("user_role_")), ""
    )


async def _site_wide(settings: Settings, token: str) -> bool:
    try:
        groups = await xnat.json_get(settings, token, "/xapi/access/projects", {})
    except HTTPException as exc:
        log.warning("XNAT did not list the user's groups (%s).", exc.status_code)
        return False
    return isinstance(groups, list) and any(
        isinstance(g, dict) and g.get("group_id") in SITE_WIDE_GROUPS for g in groups
    )


async def projects(settings: Settings, token: str) -> list[dict[str, str]]:
    """The projects the user can open, with their role in each, then the protected projects
    they can only ask to join (role `none`). XNAT's plain listing also names protected projects
    the user can't open, so which ones they can open comes from its read-permission listing, or
    for a member of a site-wide group, all of them.
    The accessible listing names the user's group in a `user_role_<their id>` column, the
    project in `id` and its accessibility in `project_access`; the plain listing uses `ID`.
    """
    listed, accessible, can_read, site_wide = await asyncio.gather(
        xnat.rows(settings, token, "/data/projects", {"columns": PROJECT_COLUMNS}),
        xnat.rows(settings, token, "/data/projects", {"accessible": "true"}),
        xnat.rows(settings, token, "/data/projects", READ_PERMISSION),
        _site_wide(settings, token),
    )
    opens = (
        {p.get("ID") for p in listed}
        if site_wide
        else {r.get("id") or r.get("ID") for r in can_read}
    )
    readable = [p for p in listed if p.get("ID") in opens]
    if readable and all(_active(p) is None for p in readable):
        log.warning(
            "XNAT listed no project's active flag, so no project is shown as inactive."
        )
    roles = {
        row.get("id"): GROUP_ROLES.get(_group(row), "viewer") for row in accessible
    }
    access = {
        row.get("id"): str(row.get("project_access") or "").lower()
        for row in accessible
    }
    out = [
        {
            "id": p["ID"],
            "name": p.get("name") or p.get("secondary_ID") or p["ID"],
            "description": p.get("description") or "",
            "pi": " ".join(
                x for x in (p.get("pi_firstname"), p.get("pi_lastname")) if x
            ),
            "role": roles.get(p["ID"], "viewer"),
            "access": access.get(p["ID"]) or None,
            "inactive": (_active(p) or "").strip().lower() in ("0", "false"),
        }
        for p in readable
        if p.get("ID")
    ]
    opened = {p["id"] for p in out}
    return out + [
        {
            "id": row["id"],
            "name": row.get("name") or row.get("secondary_id") or row["id"],
            "description": row.get("description") or "",
            "pi": "",
            "role": "none",
            "access": access.get(row["id"]) or None,
        }
        for row in accessible
        if row.get("id") and row["id"] not in opened
    ]


def fold(found: list[dict]) -> list[dict]:
    """The list the page shows: the projects marked inactive in XNAT as one, Inactive
    projects, whose `parts` are those projects."""
    off = sorted((p for p in found if p.get("inactive")), key=lambda p: p["id"])
    if not off:
        return found
    combined = {
        "id": INACTIVE_ID,
        "name": "Inactive projects",
        "description": "Projects marked inactive",
        "role": "viewer",
        "parts": [{"id": p["id"], "name": p["name"], "role": p["role"]} for p in off],
    }
    return [p for p in found if not p.get("inactive")] + [combined]


def _count(value) -> int:
    try:
        return max(0, int(str(value or "0").strip() or 0))
    except ValueError:
        return 0


class Counts:
    """Each project's whole-project session counts, shared-in sessions included, from one
    xnat:projectData search. They are the same for everyone, so one copy serves the site:
    built in the background as whoever asks, fresh for `fresh` seconds, and answered only for
    the projects in the caller's own list. A build adds the projects its user can see to
    those already counted, so private projects other users can't see are counted as their
    own users ask."""

    def __init__(self, fresh: float = 300):
        self.fresh = fresh
        self.counts: dict[str, dict[str, int]] = {}
        self.built: datetime | None = None
        self._at: dict[str, float] = {}
        self._by: dict[str, float] = {}
        self._task: asyncio.Task | None = None

    async def get(
        self, settings: Settings, username: str, token: str, wanted: list[str]
    ) -> tuple[dict[str, dict[str, int]], datetime | None]:
        while True:
            now = time.monotonic()
            missing = any(p not in self.counts for p in wanted)
            asked_lately = now - self._by.get(username, -float("inf")) < self.fresh
            stale = any(
                p in self.counts and now - self._at[p] >= self.fresh for p in wanted
            )
            if (stale or (missing and not asked_lately)) and (
                self._task is None or self._task.done()
            ):
                self._by[username] = now
                self._task = asyncio.create_task(self._build(settings, token))
                self._task.add_done_callback(lambda t: t.cancelled() or t.exception())
            if (
                self._task is None
                or self._task.done()
                or any(p in self.counts for p in wanted)
            ):
                break
            await asyncio.shield(self._task)
        return {p: self.counts[p] for p in wanted if p in self.counts}, self.built

    async def _build(self, settings: Settings, token: str) -> None:
        columns = [Column(PROJECT_ROOT, "ID", "id")] + [
            Column(PROJECT_ROOT, f, name) for name, f in COUNT_FIELDS.items()
        ]
        found = await xnat.search(
            settings, token, bundle(PROJECT_ROOT, columns, []), {}
        )
        keys = {
            str(c.get("header")): str(c.get("key"))
            for c in found.get("Columns") or []
            if isinstance(c, dict) and c.get("header") and c.get("key")
        }
        if "id" not in keys:
            raise HTTPException(502, "XNAT did not count the projects' sessions.")
        now = time.monotonic()
        for row in found.get("Result") or []:
            if not isinstance(row, dict) or not row.get(keys["id"]):
                continue
            counts = {
                name: _count(row.get(keys.get(name, ""))) for name in COUNT_FIELDS
            }
            self.counts[str(row[keys["id"]])] = {
                **counts,
                "total": sum(counts.values()),
            }
            self._at[str(row[keys["id"]])] = now
        self.built = datetime.now(UTC)
