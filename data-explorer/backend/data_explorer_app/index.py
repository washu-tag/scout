"""The project list and session index the app opens with, built on the server: XNAT's calls run
in parallel, sessions travel as compact rows, and each user's copy is serialised and gzipped once
and reused briefly so moving between pages doesn't wait for a rebuild. Everything is fetched as
that user, so it holds only what XNAT shows them."""

import asyncio
import gzip
import json
import logging
import re
import time
from collections import OrderedDict
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Any

from fastapi import HTTPException

from . import xnat
from .settings import MIB, Settings

SESSION_COLUMNS = "ID,label,project,date,xsiType,subject_ID,subject_label,insert_date"
EXTRA_COLUMNS = ",modality,dcmAccessionNumber,session_type"
SESSION_FIELDS = [
    "id",
    "label",
    "project",
    "subjectId",
    "subjectLabel",
    "date",
    "modality",
    "accession",
    "type",
    "inserted",
    "xsiType",
]

log = logging.getLogger(__name__)


GROUP_ROLES = {"Owners": "owner", "Members": "member", "Collaborators": "collaborator"}
# XNAT's listing of the projects whose subjects the user may read, so whose data they can open.
READ_PERMISSION = {"permissions": "read", "dataType": "xnat:subjectData"}
# The DICOM modality of XNAT's built-in session types, for sessions XNAT lists without one.
MODALITY_OF = {
    "xnat:crsessiondata": "CR",
    "xnat:ctsessiondata": "CT",
    "xnat:dxsessiondata": "DX",
    "xnat:esvsessiondata": "ES",
    "xnat:gmsessiondata": "GM",
    "xnat:mgsessiondata": "MG",
    "xnat:mrsessiondata": "MR",
    "xnat:nmsessiondata": "NM",
    "xnat:optsessiondata": "OPT",
    "xnat:otherdicomsessiondata": "OT",
    "xnat:petsessiondata": "PT",
    "xnat:petmrsessiondata": "PT\\MR",
    "xnat:rfsessiondata": "RF",
    "xnat:smsessiondata": "SM",
    "xnat:ussessiondata": "US",
    "xnat:xasessiondata": "XA",
}
PROJECT_COLUMNS = (
    "ID,secondary_ID,name,description,pi_firstname,pi_lastname,xnat:projectData/active"
)
# The page shows the projects marked inactive in XNAT as one, under this id; not a valid XNAT
# project ID (frontend inactive.ts).
INACTIVE_ID = "~inactive"
SCAN_TERM = re.compile(r"^[a-z0-9][a-z0-9 ._/+-]{0,39}$")
MAX_SCAN_TERMS = 5
GZIP_LEVEL = 6


ACTIVE_COLUMN = "xnat:projectdata/active"


def _active(row: dict) -> str | None:
    return next((str(v) for k, v in row.items() if k.lower() == ACTIVE_COLUMN), None)


def _group(row: dict) -> str:
    return next(
        (str(v or "") for k, v in row.items() if k.startswith("user_role_")), ""
    )


async def projects(settings: Settings, token: str) -> list[dict[str, str]]:
    """The projects the user can open, with their role in each, then the protected projects
    they can only ask to join (role `none`). XNAT's plain listing also names protected projects
    the user can't open, so which ones they can open comes from its read-permission listing.
    The accessible listing names the user's group in a `user_role_<their id>` column, the
    project in `id` and its accessibility in `project_access`; the plain listing uses `ID`.
    """
    listed, accessible, can_read = await asyncio.gather(
        xnat.rows(settings, token, "/data/projects", {"columns": PROJECT_COLUMNS}),
        xnat.rows(settings, token, "/data/projects", {"accessible": "true"}),
        xnat.rows(settings, token, "/data/projects", READ_PERMISSION),
    )
    opens = {r.get("id") or r.get("ID") for r in can_read}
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


async def sessions(settings: Settings, token: str) -> dict[str, Any]:
    try:
        rows = await xnat.rows(
            settings,
            token,
            "/data/experiments",
            {"columns": SESSION_COLUMNS + EXTRA_COLUMNS},
        )
    except xnat.TooLarge:
        raise HTTPException(
            502,
            "XNAT's list of your sessions is larger than the "
            f"{settings.max_json_bytes / MIB:.0f} MiB Data Explorer reads at once, so it "
            "can't be shown. An administrator can raise the limit (maxJsonBytes).",
        ) from None
    except HTTPException as exc:
        if exc.status_code not in (400, 502):
            raise
        rows = await xnat.rows(
            settings, token, "/data/experiments", {"columns": SESSION_COLUMNS}
        )
    out = []
    for r in rows:
        xsi = r.get("xsiType") or ""
        if not xsi.lower().endswith("sessiondata"):
            continue
        out.append(
            [
                r.get("ID"),
                r.get("label"),
                r.get("project"),
                r.get("subject_ID"),
                r.get("subject_label"),
                r.get("date") or "",
                r.get("modality") or MODALITY_OF.get(xsi.lower(), ""),
                r.get("dcmAccessionNumber") or "",
                r.get("session_type") or "",
                r.get("insert_date") or "",
                xsi,
            ]
        )
    return {"fields": SESSION_FIELDS, "rows": out}


async def scan_matches(settings: Settings, token: str, terms: list[str]) -> set[str]:
    """The sessions that have, for every term, a scan whose type contains it, ignoring case.
    XNAT does the matching, so only matching rows come back."""
    terms = [t.strip().lower() for t in terms if t.strip()]
    if (
        not terms
        or len(terms) > MAX_SCAN_TERMS
        or not all(SCAN_TERM.match(t) for t in terms)
    ):
        raise HTTPException(
            400, f"Give one to {MAX_SCAN_TERMS} words to look for in scan types."
        )
    found = await asyncio.gather(
        *(
            xnat.rows(
                settings,
                token,
                "/data/experiments",
                {"columns": "ID,label", xnat.SCAN_TYPE_FILTER: f"*{t}*"},
            )
            for t in terms
        )
    )
    return set.intersection(*({r["ID"] for r in rows if r.get("ID")} for rows in found))


@dataclass(frozen=True)
class Copy:
    """A built index: what the app reads, and the JSON body it sends, plain and gzipped."""

    data: Any
    body: bytes
    gzipped: bytes


def pack(data: Any, sent: Any = None) -> Copy:
    body = json.dumps(
        data if sent is None else sent, ensure_ascii=False, separators=(",", ":")
    ).encode()
    return Copy(data, body, gzip.compress(body, GZIP_LEVEL))


async def built(settings: Settings, token: str, kind: str) -> Copy:
    if kind == "projects":
        found = await projects(settings, token)
        return await asyncio.to_thread(pack, found, {"projects": found})
    return await asyncio.to_thread(pack, await sessions(settings, token))


@dataclass
class _Entry:
    at: float = 0.0
    data: Any = None
    task: asyncio.Task | None = None


class Cache:
    """Per-user copies: served as-is while fresh, served and refreshed in the background while
    stale, rebuilt before answering after that. One build per key at a time. Copies past the
    stale window are dropped, and the least recently used go once the copies' JSON passes
    `max_bytes` in all."""

    def __init__(
        self,
        fresh: float = 60,
        stale: float = 180,
        size: int = 128,
        max_bytes: float = float("inf"),
    ):
        self.fresh, self.stale, self.size = fresh, stale, size
        self.max_bytes = max_bytes
        self._entries: OrderedDict[tuple, _Entry] = OrderedDict()

    async def get(self, key: tuple, build: Callable[[], Awaitable[Copy]]) -> Copy:
        return (await self.aged(key, build))[0]

    async def aged(
        self, key: tuple, build: Callable[[], Awaitable[Copy]]
    ) -> tuple[Copy, float]:
        """The copy and how many seconds ago it was built."""
        now = time.monotonic()
        for k, e in self._idle():
            if now - e.at >= self.stale:
                del self._entries[k]
        entry = self._entries.setdefault(key, _Entry())
        self._entries.move_to_end(key)
        while len(self._entries) > self.size:
            self._entries.popitem(last=False)
        age = time.monotonic() - entry.at
        if entry.data is not None and age < self.fresh:
            return entry.data, age
        if entry.task is None or entry.task.done():
            entry.task = asyncio.create_task(self._build(key, entry, build))
            entry.task.add_done_callback(lambda t: t.cancelled() or t.exception())
        if entry.data is not None and age < self.stale:
            return entry.data, age
        return await asyncio.shield(entry.task), 0.0

    def drop(self, key: tuple) -> None:
        self._entries.pop(key, None)

    def renew(self, key: tuple, older_than: float = 10) -> None:
        """Makes the next read rebuild this copy before answering, unless it is newer than
        `older_than` seconds."""
        entry = self._entries.get(key)
        if (
            entry
            and entry.data is not None
            and time.monotonic() - entry.at >= older_than
        ):
            entry.at = -float("inf")

    def _idle(self) -> list[tuple[tuple, _Entry]]:
        return [
            (k, e) for k, e in self._entries.items() if e.task is None or e.task.done()
        ]

    def _trim(self) -> None:
        total = sum(len(e.data.body) for e in self._entries.values() if e.data)
        for k, e in self._idle():
            if total <= self.max_bytes:
                break
            if e.data:
                total -= len(e.data.body)
                del self._entries[k]

    async def _build(
        self, key: tuple, entry: _Entry, build: Callable[[], Awaitable[Copy]]
    ) -> Copy:
        start = time.monotonic()
        copy = await build()
        entry.data, entry.at = copy, time.monotonic()
        self._trim()
        data = copy.data
        size = (
            len(data["rows"])
            if isinstance(data, dict) and "rows" in data
            else len(data)
        )
        log.info(
            "built %s for %s: %d rows in %.1fs", key[1], key[0], size, entry.at - start
        )
        return copy
