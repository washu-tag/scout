"""XNAT saved searches behind every sorted, filtered, paged view, run as the signed-in user.

XNAT refuses a search rooted at xnat:imageSessionData to anyone but an administrator, so a view
runs one search per session type the user can browse and merges them. A saved search costs the
size of its result to build; its pages, sorts and facets re-use it until XNAT drops it an hour
after its last read, when it is built again.

Any text a user types is held to a small character set before it goes into a search."""

import asyncio
import heapq
import logging
import re
import secrets
import time
from collections import OrderedDict, deque
from collections.abc import Awaitable, Callable, Iterable
from dataclasses import dataclass, field
from datetime import UTC, date, datetime
from typing import Any
from xml.sax.saxutils import escape

from fastapi import HTTPException

from . import xnat
from .settings import Settings

log = logging.getLogger(__name__)

SUBJECT = "xnat:subjectData"
INACTIVE_ID = "~inactive"
# The display field that names a session's (or subject's) label in a given project, shared in
# or not, per type, from XNAT's display documents. A type without one shows its own labels.
IDENTIFIER = {
    SUBJECT: "SUB_PROJECT_IDENTIFIER",
    "xnat:mrSessionData": "MR_PROJECT_IDENTIFIER",
    **{
        f"xnat:{t}SessionData": f"XNAT_{t.upper()}SESSIONDATA_PROJECT_IDENTIFIER"
        for t in (
            "cr ct dx ecg eeg eps es esv gm gmv hd io meg mg nm op opt otherDicom petmr"
            " pet rf rg rt sm sr us xa xc xcv"
        ).split()
    },
}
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

# Typed words for label, subject and accession searches; an underscore matches any one
# character.
WORDS = re.compile(r"^[A-Za-z0-9][A-Za-z0-9 ._\-/+:#]{0,63}$")
WORDS_HELP = (
    "Search with letters, digits, spaces and . _ - / + : #, up to 64 characters."
)
SCAN_TERM = re.compile(r"^[a-z0-9][a-z0-9 ._/+-]{0,39}$")
MAX_SCAN_TERMS = 5
# The most sessions a Find that wants every scan type narrows to and then searches by ID.
ALL_SCANS_MAX = 5000
MODALITY = re.compile(r"^[A-Z0-9]{1,16}(\\[A-Z0-9]{1,16})?$")
ISO_DATE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
# The most sessions one request names: a lookup, a worklist, a download.
MAX_SESSIONS = 1000
MAX_SIZE = 100
# Paging a merged view reads each type's rows ahead in blocks of this many.
BLOCK = 2000
# Above this many projects, the relabelling of shared sessions splits into several searches.
LABEL_PROJECTS = 100
# The most sessions seen only through a share whose labels a Find learns ahead of its pages.
SHARED_MAX = 2000
SORTS = ("date", "label", "subject", "modality", "inserted", "project")
SEARCH_FAILED = "XNAT could not look up your sessions just now. Try again."


def bad(message: str) -> HTTPException:
    return HTTPException(400, message)


def words(value: Any, what: str = "search") -> str:
    """Typed text for a LIKE comparison: trimmed and held to WORDS."""
    if value is None:
        return ""
    if not isinstance(value, str):
        raise bad(f"That is not a valid {what}.")
    value = value.strip(" ")
    if value and not WORDS.fullmatch(value):
        raise bad(WORDS_HELP)
    return value


def iso_date(value: Any, what: str = "date") -> str:
    if value in (None, ""):
        return ""
    if not isinstance(value, str) or not ISO_DATE.fullmatch(value):
        raise bad(f"A {what} is written YYYY-MM-DD.")
    try:
        date.fromisoformat(value)
    except ValueError:
        raise bad(f"That {what} does not exist.") from None
    return value


def scan_terms(values: Any) -> tuple[str, ...]:
    if values in (None, []):
        return ()
    terms = (
        [str(t).strip().lower() for t in values if str(t).strip()]
        if isinstance(values, list)
        else None
    )
    if (
        not terms
        or len(terms) > MAX_SCAN_TERMS
        or not all(isinstance(t, str) and SCAN_TERM.fullmatch(t) for t in terms)
    ):
        raise bad(f"Give one to {MAX_SCAN_TERMS} scan types to look for.")
    return tuple(dict.fromkeys(terms))


def scan_all(value: Any) -> bool:
    if value not in (None, True, False):
        raise bad("Match any or all of the scan types.")
    return bool(value)


def modalities(values: Any) -> tuple[str, ...]:
    if values in (None, []):
        return ()
    if not isinstance(values, list) or not all(
        isinstance(v, str) and MODALITY.fullmatch(v) for v in values
    ):
        raise bad("Modalities are DICOM codes such as CT, MR or PT.")
    return tuple(sorted(set(values)))


def session_ids(values: Any) -> list[str]:
    if not isinstance(values, list) or len(values) > MAX_SESSIONS:
        raise bad(f"Look up at most {MAX_SESSIONS} sessions at a time.")
    if not all(isinstance(v, str) and xnat.XNAT_ID.fullmatch(v) for v in values):
        raise bad("That is not a session ID.")
    return list(dict.fromkeys(values))


# XML search bundles (xdat:bundle), one root element each.


@dataclass(frozen=True)
class Column:
    element: str
    field: str
    header: str
    value: str = ""


def criterion(path: str, op: str, value: str = "") -> str:
    return (
        '<xdat:criteria override_value_formatting="0">'
        f"<xdat:schema_field>{escape(path)}</xdat:schema_field>"
        f"<xdat:comparison_type>{escape(op)}</xdat:comparison_type>"
        f"<xdat:value>{escape(value)}</xdat:value></xdat:criteria>"
    )


def either(items: Iterable[str]) -> str:
    return f'<xdat:child_set method="OR">{"".join(items)}</xdat:child_set>'


def every(items: Iterable[str]) -> str:
    return f'<xdat:child_set method="AND">{"".join(items)}</xdat:child_set>'


def bundle(root: str, columns: list[Column], where: list[str]) -> str:
    """An XML search, with a bundle ID of its own each time, so searches made at once stay
    apart. Kept short: Postgres cuts table names at 63 characters."""
    fields = "".join(
        "<xdat:search_field>"
        f"<xdat:element_name>{escape(c.element)}</xdat:element_name>"
        f"<xdat:field_ID>{escape(c.field)}</xdat:field_ID>"
        f"<xdat:sequence>{n}</xdat:sequence>"
        + (f"<xdat:value>{escape(c.value)}</xdat:value>" if c.value else "")
        + f"<xdat:header>{escape(c.header)}</xdat:header></xdat:search_field>"
        for n, c in enumerate(columns)
    )
    return (
        '<?xml version="1.0" encoding="UTF-8"?>'
        f'<xdat:bundle ID="de{secrets.token_hex(3)}" brief-description="Data Explorer"'
        ' allow-diff-columns="0" secure="false" xmlns:xdat="http://nrg.wustl.edu/security">'
        f"<xdat:root_element_name>{escape(root)}</xdat:root_element_name>{fields}"
        f'<xdat:search_where method="AND">{"".join(where)}</xdat:search_where>'
        "</xdat:bundle>"
    )


def contains(paths: Iterable[str], text: str) -> str:
    return either(criterion(p, "LIKE", f"%{text}%") for p in paths)


def in_projects(root: str, projects: Iterable[str]) -> str:
    """Owned by, or shared into, any of the projects."""
    projects = list(projects)
    return either(
        [criterion(f"{root}/project", "=", p) for p in projects]
        + [criterion(f"{root}/sharing/share/project", "=", p) for p in projects]
    )


def any_id(root: str, ids: Iterable[str]) -> str:
    return either(criterion(f"{root}/ID", "=", i) for i in ids)


def scan_type(xsi: str, entry: str) -> str:
    """A scan whose type holds every word of the entry. XNAT joins a session's scans once per
    search, so every scan-type criterion in a search tests the same scan."""
    return every(
        criterion(f"{xsi}/scans/scan/type", "LIKE", f"%{w}%")
        for w in dict.fromkeys(entry.split())
    )


def session_columns(xsi: str, project: str | None = None) -> list[Column]:
    columns = [
        Column(xsi, f"{xsi}/ID", "id"),
        Column(xsi, f"{xsi}/label", "label"),
        Column(xsi, "DATE", "date"),
        Column(xsi, f"{xsi}/subject_ID", "subject_id"),
        Column(SUBJECT, f"{SUBJECT}/label", "subject_label"),
        Column(xsi, f"{xsi}/modality", "modality"),
        Column(xsi, f"{xsi}/dcmAccessionNumber", "accession"),
        Column(xsi, f"{xsi}/session_type", "type"),
        Column(xsi, "INSERT_DATE", "inserted"),
        Column(xsi, "PROJECT", "project"),
    ]
    if project and xsi in IDENTIFIER:
        columns += [
            Column(xsi, f"{IDENTIFIER[xsi]}={project}", "plabel", project),
            Column(SUBJECT, f"{IDENTIFIER[SUBJECT]}={project}", "psubject", project),
        ]
    return columns


def subject_columns(project: str | None = None) -> list[Column]:
    columns = [
        Column(SUBJECT, f"{SUBJECT}/ID", "id"),
        Column(SUBJECT, f"{SUBJECT}/label", "label"),
        Column(SUBJECT, "INSERT_DATE", "inserted"),
        Column(SUBJECT, "PROJECT", "project"),
    ]
    if project:
        columns.append(
            Column(SUBJECT, f"{IDENTIFIER[SUBJECT]}={project}", "plabel", project)
        )
    return columns


@dataclass(frozen=True)
class Filters:
    """What a session view or Find narrows to. Every value is checked before it gets here."""

    projects: tuple[str, ...] = ()
    modalities: tuple[str, ...] = ()
    start: str = ""
    end: str = ""
    words: str = ""
    accession: str = ""
    scan: tuple[str, ...] = ()
    # A scan for every entry, possibly different scans, rather than a scan for any of them.
    scan_all: bool = False
    added_since: str = ""

    def where(self, xsi: str, shared_labels: bool = False) -> list[str]:
        """The criteria for one session type; with `scan_all`, all but the scan types, which
        `all_scans_parts` searches one by one."""
        out = []
        if self.projects:
            out.append(in_projects(xsi, self.projects))
        if self.modalities:
            matches = [criterion(f"{xsi}/modality", "=", m) for m in self.modalities]
            if MODALITY_OF.get(xsi.lower()) in self.modalities:
                matches.append(criterion(f"{xsi}/modality", "IS NULL"))
            out.append(either(matches))
        if self.start:
            out.append(criterion(f"{xsi}/date", ">=", self.start))
        if self.end:
            out.append(criterion(f"{xsi}/date", "<=", self.end))
        if self.words:
            paths = [f"{xsi}/label", f"{SUBJECT}/label", f"{xsi}/dcmAccessionNumber"]
            # Not a subject's label in a project it is shared into: at 1M sessions that
            # join costs half a second on every keyword search.
            if shared_labels:
                paths.append(f"{xsi}/sharing/share/label")
            out.append(contains(paths, self.words))
        if self.accession == "present":
            out.append(criterion(f"{xsi}/dcmAccessionNumber", "IS NOT NULL"))
        elif self.accession == "missing":
            out.append(criterion(f"{xsi}/dcmAccessionNumber", "IS NULL"))
        elif self.accession:
            out.append(contains([f"{xsi}/dcmAccessionNumber"], self.accession))
        if self.scan and not self.scan_all:
            out.append(either(scan_type(xsi, entry) for entry in self.scan))
        if self.added_since:
            out.append(criterion(f"{xsi}.INSERT_DATE", ">=", self.added_since))
        return out

    def any(self) -> bool:
        return any(
            (
                self.projects,
                self.modalities,
                self.start,
                self.end,
                self.words,
                self.accession,
                self.scan,
                self.added_since,
            )
        )


# Who is asking, from their cached project list and session types.


async def per_type(
    types: Iterable[str], call: Callable[[str], Awaitable[Any]]
) -> tuple[list[Any], tuple[str, ...]]:
    """`call` for each session type at once, and the types left out. A type XNAT can't search
    (it answers 5xx, as for a type whose display document lacks a field asked for) is left out
    with a warning, so one odd type doesn't hide every other; if every type fails, so does this.
    """
    types = list(types)
    found = await asyncio.gather(*map(call, types), return_exceptions=True)
    out, skipped = [], []
    for xsi, result in zip(types, found, strict=True):
        if isinstance(result, HTTPException) and result.status_code == 502:
            log.warning("XNAT could not search %s: %s", xsi, result.detail)
            skipped.append(xsi)
        elif isinstance(result, BaseException):
            raise result
        else:
            out.append(result)
    if types and not out:
        raise HTTPException(502, "XNAT could not search any of your session types.")
    return out, tuple(skipped)


async def session_types(settings: Settings, token: str) -> list[str]:
    """The image session types the user may browse, which are the roots their searches take."""
    found = await xnat.json_get(settings, token, "/xapi/access/displays/browseable", {})
    return [
        str(d["elementName"])
        for d in (found if isinstance(found, list) else [])
        if isinstance(d, dict)
        and d.get("imageSession")
        and xnat.XSI_TYPE.fullmatch(str(d.get("elementName") or ""))
    ]


@dataclass(frozen=True)
class Viewer:
    settings: Settings
    username: str
    token: str
    types: tuple[str, ...]
    # Projects the user can open, in list order; Find and lookups label a shared session by
    # the first of these it is shared into.
    readable: tuple[str, ...]
    inactive: tuple[str, ...] = ()

    def project_scope(self, project: str) -> tuple[str, ...]:
        """The XNAT projects a project ID shown in the page stands for."""
        if project == INACTIVE_ID and self.inactive:
            return tuple(p for p in self.inactive if xnat.PROJECT_ID.fullmatch(p))
        if project in self.readable and xnat.PROJECT_ID.fullmatch(project):
            return (project,)
        raise HTTPException(404, "Not found in XNAT.")


# Saved searches and their merged pages.


@dataclass
class Part:
    root: str
    id: str
    total: int
    keys: dict[str, str]
    where: list[str] = field(default_factory=list)


@dataclass
class Saved:
    """One view's per-type saved searches, rebuilt from `build` when XNAT has dropped them."""

    username: str
    build: Callable[[], Awaitable[tuple[list[Part], tuple[str, ...]]]]
    parts: list[Part] = field(default_factory=list)
    # The session types XNAT couldn't search when the parts were built.
    skipped: tuple[str, ...] = ()
    built_at: float = 0.0
    # When the parts were built, by the wall clock, so a page can tell the newer of two reads.
    built_on: float = 0.0
    used_at: float = 0.0
    facets: dict[str, list] = field(default_factory=dict)
    # Each type's offset at the start of a page, per (sort, order, size): {page: offsets}.
    marks: dict[tuple[str, bool, int], dict[int, tuple[int, ...]]] = field(
        default_factory=dict
    )
    generation: int = 0
    # For Find: the sessions it holds that the user sees only through a share, by ID, with
    # their project, label and subject label there; None until learned.
    shared: dict[str, tuple[str, str, str]] | None = None
    learning: asyncio.Task | None = None
    filters: "Filters | None" = None
    lock: asyncio.Lock = field(default_factory=asyncio.Lock)

    @property
    def total(self) -> int:
        return sum(p.total for p in self.parts)


@dataclass
class FindView:
    key: tuple
    size: int
    sort: tuple[str, bool]


class Searches:
    """Saved searches per (user, view, filters), most recently used kept, up to `size`. One
    older than `opening` is built again when its view is opened, and one older than `age` on
    any read, so new sessions show up; one unused for `idle` is dropped, since XNAT has dropped
    it by then."""

    def __init__(
        self, size: int = 500, age: float = 600, idle: float = 3000, opening: float = 60
    ):
        self.size, self.age, self.idle, self.opening = size, age, idle, opening
        self._saved: OrderedDict[tuple, Saved] = OrderedDict()
        self._tokens: OrderedDict[tuple[str, str], FindView] = OrderedDict()

    def get(self, key: tuple) -> Saved | None:
        saved = self._saved.get(key)
        if saved and time.monotonic() - saved.used_at > self.idle:
            self._drop(key)
            saved = None
        if saved:
            self._saved.move_to_end(key)
            saved.used_at = time.monotonic()
        return saved

    def put(self, key: tuple, saved: Saved) -> Saved:
        self._saved[key] = saved
        self._saved.move_to_end(key)
        now = time.monotonic()
        for k in [k for k, s in self._saved.items() if now - s.used_at > self.idle]:
            if k != key:
                self._drop(k)
        while len(self._saved) > self.size:
            self._drop(next(iter(self._saved)))
        return saved

    def token(
        self, username: str, key: tuple, size: int = 50, sort=("date", True)
    ) -> str:
        token = secrets.token_urlsafe(16)
        self._tokens[(username, token)] = FindView(key, size, sort)
        while len(self._tokens) > self.size:
            self._tokens.popitem(last=False)
        return token

    def find_token(self, username: str, token: str) -> tuple[Saved, FindView] | None:
        view = self._tokens.get((username, token))
        saved = self.get(view.key) if view else None
        if saved is None:
            return None
        self._tokens.move_to_end((username, token))
        return saved, view

    def drop_user(self, username: str) -> None:
        for key in [k for k, s in self._saved.items() if s.username == username]:
            self._drop(key)

    def _drop(self, key: tuple) -> None:
        self._saved.pop(key, None)
        for t in [t for t, v in self._tokens.items() if v.key == key]:
            del self._tokens[t]


async def build_part(
    viewer: Viewer, root: str, columns: list[Column], where: list[str]
) -> Part:
    found = await xnat.search(
        viewer.settings,
        viewer.token,
        bundle(root, columns, where),
        {"cache": "true", "limit": "0"},
    )
    keys = xnat.columns(found)
    search_id = str(found.get("ID") or "")
    if not search_id or "id" not in keys:
        raise HTTPException(502, "XNAT did not save the search.")
    return Part(root, search_id, xnat.count(found.get("totalRecords")), keys, where)


async def _with_every_scan(viewer: Viewer, xsi: str, filters: Filters) -> list[str]:
    """The sessions of one type with a scan for each of the filters' scan types, possibly
    different scans: one search per scan type. The scan types matching few enough sessions to
    read whole are intersected; one matching more is checked by ID against what is left.
    """
    where, columns = filters.where(xsi), [Column(xsi, f"{xsi}/ID", "id")]

    async def matching(entry: str) -> tuple[int, set[str]]:
        found = await xnat.search(
            viewer.settings,
            viewer.token,
            bundle(xsi, columns, where + [scan_type(xsi, entry)]),
            {"cache": "true", "limit": str(ALL_SCANS_MAX + 1)},
        )
        keys = xnat.columns(found)
        if "id" not in keys:
            raise HTTPException(502, "XNAT did not save the search.")
        ids = {str(r.get(keys["id"]) or "") for r in xnat.results(found)} - {""}
        return xnat.count(found.get("totalRecords")), ids

    async def among(entry: str, ids: set[str]) -> set[str]:
        found = await asyncio.gather(
            *(
                search_rows(
                    viewer, xsi, columns, [scan_type(xsi, entry), any_id(xsi, c)]
                )
                for c in _chunks(sorted(ids), MAX_SESSIONS)
            )
        )
        return {str(r.get("id") or "") for rows in found for r in rows} & ids

    found = await asyncio.gather(*map(matching, filters.scan))
    whole = [ids for total, ids in found if total <= ALL_SCANS_MAX]
    if not whole:
        raise too_many_for_all()
    held = set.intersection(*whole)
    for entry, (total, _) in zip(filters.scan, found, strict=True):
        if total > ALL_SCANS_MAX and held:
            held = await among(entry, held)
    return sorted(held)


def too_many_for_all() -> HTTPException:
    return bad(
        f"Matching all scan types works on up to {ALL_SCANS_MAX:,} sessions."
        " Add a filter or choose Any."
    )


async def all_scans_parts(
    viewer: Viewer, filters: Filters
) -> tuple[list[Part], tuple[str, ...]]:
    """A Find's saved searches when it wants every scan type: the sessions found to have them,
    by ID, at most MAX_SESSIONS to a search, since XNAT can't join a session's scans twice in one
    search."""

    async def one(xsi: str) -> tuple[str, list[str]]:
        return xsi, await _with_every_scan(viewer, xsi, filters)

    found, skipped = await per_type(viewer.types, one)
    if sum(len(ids) for _, ids in found) > ALL_SCANS_MAX:
        raise too_many_for_all()
    parts = await asyncio.gather(
        *(
            build_part(viewer, xsi, session_columns(xsi), [any_id(xsi, chunk)])
            for xsi, ids in found
            for chunk in _chunks(ids, MAX_SESSIONS)
        )
    )
    return list(parts), skipped


async def opened(
    searches: Searches,
    key: tuple,
    username: str,
    build: Callable[[], Awaitable[tuple[list[Part], tuple[str, ...]]]],
    first: bool = False,
) -> Saved:
    """The saved searches for a view, built now if there are none or they are too old: older
    than `searches.opening` when the view is being opened (`first`), else `searches.age`.
    """
    saved = searches.get(key)
    if saved is None:
        saved = searches.put(key, Saved(username, build, used_at=time.monotonic()))
    # A rebuild runs as the latest request, with its token and session types.
    saved.build = build
    age = searches.opening if first else searches.age
    async with saved.lock:
        if not saved.parts or time.monotonic() - saved.built_at > age:
            await rebuild(saved)
    saved.used_at = time.monotonic()
    return saved


_last_built_on = 0.0


def _built_on() -> float:
    """The wall clock, but never at or before the last build's time, should the clock go back."""
    global _last_built_on
    _last_built_on = max(datetime.now(UTC).timestamp(), _last_built_on + 0.001)
    return _last_built_on


async def rebuild(saved: Saved) -> None:
    saved.parts, saved.skipped = await saved.build()
    saved.built_at = time.monotonic()
    saved.built_on = _built_on()
    saved.facets, saved.marks, saved.shared = {}, {}, None
    saved.generation += 1


async def reading(saved: Saved, read: Callable[[], Awaitable[Any]]) -> Any:
    """Runs a read of the saved searches, building them again once if XNAT dropped them."""
    generation = saved.generation
    try:
        return await read()
    except xnat.Expired:
        async with saved.lock:
            if saved.generation == generation:
                await rebuild(saved)
        try:
            return await read()
        except xnat.Expired:
            raise HTTPException(502, "XNAT could not keep this search.") from None


SORT_HEADERS = {
    "date": ("date",),
    "label": ("plabel", "label"),
    "subject": ("psubject", "subject_label"),
    "modality": ("modality",),
    "inserted": ("inserted",),
    "project": ("project",),
}


def sort_key(part: Part, sort: str) -> str:
    for header in SORT_HEADERS[sort]:
        if header in part.keys:
            return part.keys[header]
    raise bad("Data Explorer can't sort this list that way.")


class _Ordered:
    """A row's place in a merged list: by the sort value, then XNAT's tie-break, the row key
    ascending. Postgres puts empty values last ascending and first descending."""

    __slots__ = ("empty", "value", "key", "desc")

    def __init__(self, value: Any, key: str, desc: bool):
        text = "" if value is None else str(value)
        self.empty, self.value, self.key, self.desc = not text, text, key, desc

    def __lt__(self, other: "_Ordered") -> bool:
        mine, theirs = (self.empty, self.value), (other.empty, other.value)
        if mine != theirs:
            return mine > theirs if self.desc else mine < theirs
        return self.key < other.key


def row_key(row: dict, part: Part) -> str:
    return str(row.get("key") or row.get(part.keys["id"]) or "")


async def _rows(
    viewer: Viewer, part: Part, sort: str, desc: bool, offset: int, limit: int
) -> list[dict]:
    found = await xnat.saved_search(
        viewer.settings,
        viewer.token,
        part.id,
        params={
            "offset": str(offset),
            "limit": str(limit),
            "sortBy": sort_key(part, sort),
            "sortOrder": "DESC" if desc else "ASC",
        },
    )
    return xnat.results(found)


async def page(
    viewer: Viewer, saved: Saved, sort: str, desc: bool, number: int, size: int
) -> list[tuple[Part, dict]]:
    """Rows of one page (from 1) of the merged view. With one type holding rows, XNAT pages it;
    otherwise each type is read from its offset at the nearest page start already known, and
    the offsets at every page start passed are kept."""
    return await reading(saved, lambda: _page(viewer, saved, sort, desc, number, size))


async def _page(
    viewer: Viewer, saved: Saved, sort: str, desc: bool, number: int, size: int
) -> list[tuple[Part, dict]]:
    start = (number - 1) * size
    parts = [p for p in saved.parts if p.total]
    if start >= saved.total or not parts:
        return []
    if len(parts) == 1:
        rows = await _rows(viewer, parts[0], sort, desc, start, size)
        return [(parts[0], r) for r in rows]
    marks = saved.marks.setdefault((sort, desc, size), {1: (0,) * len(parts)})
    known = max(n for n in marks if n <= number)
    offsets = list(marks[known])
    readers = [
        _Reader(viewer, part, sort, desc, offset)
        for part, offset in zip(parts, offsets, strict=True)
    ]
    want = (number - known + 1) * size
    await asyncio.gather(*(r.fill(want) for r in readers))
    out: list[tuple[Part, dict]] = []
    at = known
    heads: list[tuple[_Ordered, int]] = []
    for n, r in enumerate(readers):
        if r.head() is not None:
            heads.append((r.order(), n))
    heapq.heapify(heads)
    taken = 0
    while heads:
        _, n = heapq.heappop(heads)
        reader = readers[n]
        row = reader.take()
        if at == number:
            out.append((reader.part, row))
        offsets[n] += 1
        taken += 1
        if taken == size:
            taken, at = 0, at + 1
            marks.setdefault(at, tuple(offsets))
            if at > number:
                break
        if reader.head() is None and reader.offset < reader.part.total:
            await reader.fill((number - at + 1) * size - taken)
        if reader.head() is not None:
            heapq.heappush(heads, (reader.order(), n))
    return out


class _Reader:
    """One type's rows from an offset, read ahead in blocks."""

    def __init__(self, viewer: Viewer, part: Part, sort: str, desc: bool, offset: int):
        self.viewer, self.part, self.sort, self.desc = viewer, part, sort, desc
        self.offset = self.read = offset
        self.rows: deque[dict] = deque()
        self.key = sort_key(part, sort)

    async def fill(self, want: int) -> None:
        left = self.part.total - self.read
        if left <= 0:
            return
        count = min(max(want, 1), left, BLOCK)
        rows = await _rows(
            self.viewer, self.part, self.sort, self.desc, self.read, count
        )
        self.read += len(rows) if rows else left
        self.rows.extend(rows)

    def head(self) -> dict | None:
        return self.rows[0] if self.rows else None

    def take(self) -> dict:
        self.offset += 1
        return self.rows.popleft()

    def order(self) -> _Ordered:
        row = self.rows[0]
        return _Ordered(row.get(self.key), row_key(row, self.part), self.desc)


async def facets(viewer: Viewer, saved: Saved, headers: Iterable[str]) -> dict:
    """Values and counts of each column, summed over the types; `year` from the date. Each
    column is read once per build and kept."""
    names = {_facet_name(h): h for h in headers}

    async def read(missing: list[str]) -> dict:
        wanted = [
            (p, h) for p in saved.parts if p.total for h in missing if h in p.keys
        ]
        found = await asyncio.gather(
            *(
                xnat.saved_search(viewer.settings, viewer.token, p.id, p.keys[h])
                for p, h in wanted
            )
        )
        sums: dict[str, dict[str, int]] = {}
        for (part, header), result in zip(wanted, found, strict=True):
            counts = sums.setdefault(_facet_name(header), {})
            for r in xnat.results(result):
                value = str(r.get("values") or "")
                if header == "date":
                    value = value[:4] if value[:4].isdigit() else ""
                elif header == "modality" and not value:
                    value = MODALITY_OF.get(part.root.lower(), "")
                if value:
                    counts[value] = counts.get(value, 0) + xnat.count(r.get("count"))
        out = {}
        for name in map(_facet_name, missing):
            counts = sums.get(name, {})
            ordered = (
                sorted(counts.items())
                if name == "year"
                else sorted(counts.items(), key=lambda kv: (-kv[1], kv[0]))
            )
            out[name] = [{"value": v, "count": n} for v, n in ordered]
        return out

    while missing := [h for n, h in names.items() if n not in saved.facets]:
        saved.facets.update(await reading(saved, lambda: read(missing)))
    return {name: saved.facets[name] for name in names}


def _facet_name(header: str) -> str:
    return "year" if header == "date" else header


# Sessions as the page shows them.


REST_COLUMNS = "ID,label,project,date,xsiType,subject_ID,subject_label,insert_date"
EXTRA_COLUMNS = ",modality,dcmAccessionNumber,session_type"
# Sessions asked for at once by ID in a REST listing, to keep its address short.
LISTED_IDS = 100


def rest_session(r: dict) -> dict[str, str]:
    xsi = str(r.get("xsiType") or "")
    return {
        "id": str(r.get("ID") or ""),
        "label": str(r.get("label") or ""),
        "project": str(r.get("project") or ""),
        "subjectId": str(r.get("subject_ID") or ""),
        "subjectLabel": str(r.get("subject_label") or ""),
        "date": str(r.get("date") or ""),
        "modality": str(r.get("modality") or MODALITY_OF.get(xsi.lower(), "")),
        "accession": str(r.get("dcmAccessionNumber") or ""),
        "type": str(r.get("session_type") or ""),
        "inserted": str(r.get("insert_date") or ""),
        "xsiType": xsi,
    }


def is_session(r: dict) -> bool:
    return str(r.get("xsiType") or "").lower().endswith("sessiondata")


async def _listed(viewer: Viewer, ids: list[str]) -> list[dict]:
    """These sessions as XNAT's REST listing gives them to the user, by ID."""
    out = []
    for chunk in _chunks(ids, LISTED_IDS):
        params = {"ID": ",".join(chunk), "format": "json"}
        try:
            found = await xnat.json_get(
                viewer.settings,
                viewer.token,
                "/data/experiments",
                {**params, "columns": REST_COLUMNS + EXTRA_COLUMNS},
            )
        except HTTPException as exc:
            if exc.status_code not in (400, 502):
                raise
            found = await xnat.json_get(
                viewer.settings,
                viewer.token,
                "/data/experiments",
                {**params, "columns": REST_COLUMNS},
            )
        out += [rest_session(r) for r in xnat.result_rows(found) if is_session(r)]
    return out


def session(row: dict, part: Part, project: str | None = None) -> dict[str, str]:
    def value(header: str) -> str:
        key = part.keys.get(header)
        found = row.get(key) if key else None
        return "" if found is None else str(found)

    xsi = part.root
    return {
        "id": row_key(row, part) or value("id"),
        "label": value("plabel") or value("label"),
        "project": project or value("project"),
        "subjectId": value("subject_id"),
        "subjectLabel": value("psubject") or value("subject_label"),
        "date": value("date"),
        "modality": value("modality") or MODALITY_OF.get(xsi.lower(), ""),
        "accession": value("accession"),
        "type": value("type"),
        "inserted": value("inserted"),
        "xsiType": xsi,
    }


async def search_rows(viewer: Viewer, root: str, columns, where) -> list[dict]:
    """All rows of an unsaved search: only for searches bounded by a list of IDs."""
    found = await xnat.search(
        viewer.settings, viewer.token, bundle(root, columns, where), {}
    )
    keys = xnat.columns(found)
    return [{h: r.get(k) for h, k in keys.items()} for r in xnat.results(found)]


def _chunks(values: list[str], n: int) -> list[list[str]]:
    return [values[i : i + n] for i in range(0, len(values), n)]


async def labels_in(
    viewer: Viewer, root: str, ids: list[str], projects: list[str]
) -> dict[str, dict[str, str]]:
    """Each ID's label in each of `projects` that holds it, owned or shared in: one
    share-aware label column per project. XNAT's share columns can't say this, since for most
    users they return one share per row, not the one asked for."""
    if root not in IDENTIFIER or not ids or not projects:
        return {}

    async def labels(chunk: list[str], some: list[str]) -> list[dict]:
        columns = [Column(root, f"{root}/ID", "id")] + [
            Column(root, f"{IDENTIFIER[root]}={p}", f"in_{n}", p)
            for n, p in enumerate(some)
        ]
        rows = await search_rows(viewer, root, columns, [any_id(root, chunk)])
        return [
            {"id": r.get("id"), **{p: r.get(f"in_{n}") for n, p in enumerate(some)}}
            for r in rows
        ]

    found = await asyncio.gather(
        *(
            labels(chunk, some)
            for chunk in _chunks(ids, MAX_SESSIONS)
            for some in _chunks(projects, LABEL_PROJECTS)
        )
    )
    inside: dict[str, dict[str, str]] = {}
    for rows in found:
        for r in rows:
            for p in projects:
                if r.get(p):
                    inside.setdefault(str(r["id"]), {})[p] = str(r[p])
    return inside


def _preferred(prefer: Iterable[str]) -> list[str]:
    return [p for p in dict.fromkeys(prefer) if xnat.PROJECT_ID.fullmatch(p)]


async def relabel(viewer: Viewer, sessions: list[dict], prefer: Iterable[str]) -> None:
    """Gives a session whose own project isn't in `prefer` the ID and labels of the first
    project in `prefer` it is shared into, its subject's label there too. The sessions' and
    their subjects' labels are asked for together."""
    prefer = _preferred(prefer)
    wanted = set(prefer)
    pending = [s for s in sessions if s["project"] not in wanted and s["id"]]
    if not pending or not prefer:
        return
    by_type: dict[str, list[dict]] = {}
    for s in pending:
        by_type.setdefault(s["xsiType"], []).append(s)
    subjects = list(dict.fromkeys(s["subjectId"] for s in pending if s["subjectId"]))
    *found, subject_labels = await asyncio.gather(
        *(
            labels_in(viewer, xsi, [s["id"] for s in group], prefer)
            for xsi, group in by_type.items()
        ),
        labels_in(viewer, SUBJECT, subjects, prefer),
    )
    for group, places in zip(by_type.values(), found, strict=True):
        for s in group:
            here = places.get(s["id"], {})
            project = next((p for p in prefer if p in here), None)
            if project:
                s["project"], s["label"] = project, here[project]
                subject = subject_labels.get(s["subjectId"], {})
                s["subjectLabel"] = subject.get(project) or s["subjectLabel"]


async def learn_shared(
    viewer: Viewer, saved: Saved, homes: Iterable[str], shown_in: Iterable[str]
) -> None:
    """Learns, once per build, which sessions in a cross-project view show under a project
    other than their own, and their labels in one of `shown_in`, so its pages and sorts need
    no lookups for them. Those are the sessions whose own project (`homes`, from the view's
    project facet) is not in `shown_in`. Gives up past SHARED_MAX such sessions; pages then
    look them up."""
    generation, readable = saved.generation, _preferred(shown_in)
    homes = _preferred(homes)
    pending = [p for p in saved.parts if p.total]
    if not homes:
        return

    async def one(part: Part) -> list[dict] | None:
        xsi = part.root
        not_theirs = [either(criterion(f"{xsi}/project", "=", h) for h in homes)]
        found = await xnat.search(
            viewer.settings,
            viewer.token,
            bundle(
                xsi,
                [
                    Column(xsi, f"{xsi}/ID", "id"),
                    Column(xsi, f"{xsi}/subject_ID", "subject"),
                ],
                part.where + not_theirs,
            ),
            {"cache": "true", "limit": str(SHARED_MAX + 1)},
        )
        keys = xnat.columns(found)
        rows = xnat.results(found)
        if len(rows) > SHARED_MAX or "id" not in keys:
            return None
        return [
            {
                "id": str(r.get(keys["id"]) or ""),
                "subjectId": str(r.get(keys.get("subject", "")) or ""),
                "xsiType": xsi,
                "project": "",
                "label": "",
                "subjectLabel": "",
            }
            for r in rows
        ]

    found = await asyncio.gather(*map(one, pending))
    if any(rows is None for rows in found):
        return
    sessions = [s for rows in found for s in rows if s["id"]]
    if len(sessions) > SHARED_MAX:
        return
    for chunk in _chunks(sessions, MAX_SESSIONS):
        await relabel(viewer, chunk, readable)
    if saved.generation == generation:
        saved.shared = {
            s["id"]: (s["project"], s["label"], s["subjectLabel"])
            for s in sessions
            if s["project"]
        }


def apply_shared(saved: Saved, sessions: list[dict], shown_in: Iterable[str]) -> bool:
    """Labels the sessions shown under a project other than their own from what
    learn_shared found; False when that isn't known yet."""
    if saved.shared is None:
        return False
    mine = set(shown_in)
    for s in sessions:
        if s["project"] not in mine and s["id"] in saved.shared:
            s["project"], s["label"], s["subjectLabel"] = saved.shared[s["id"]]
    return True


async def relabel_subjects(
    viewer: Viewer, subjects: list[dict], prefer: Iterable[str]
) -> None:
    """The same for subjects ({id, label, project})."""
    prefer = _preferred(prefer)
    pending = [s for s in subjects if s["project"] not in set(prefer) and s["id"]]
    places = await labels_in(viewer, SUBJECT, [s["id"] for s in pending], prefer)
    for s in pending:
        here = places.get(s["id"], {})
        project = next((p for p in prefer if p in here), None)
        if project:
            s["project"], s["label"] = project, here[project]


async def lookup(viewer: Viewer, ids: list[str]) -> list[dict]:
    """The sessions among `ids` the user can read, in the order asked, each under its own
    project if the user can open it, else under a project it is shared into. One search per
    session type, by an OR of IDs. When a session isn't found and XNAT couldn't search one of
    the types, the missing ones are read from XNAT's REST listing, and this fails only when
    that fails too."""
    ids = session_ids(ids)
    if not ids or not viewer.types:
        return []

    async def one(xsi: str) -> list[dict]:
        rows = await search_rows(viewer, xsi, session_columns(xsi), [any_id(xsi, ids)])
        part = Part(xsi, "", 0, {h: h for h in rows[0]} if rows else {})
        return [session(r, part) for r in rows]

    found, skipped = await per_type(viewer.types, one)
    unique = {s["id"]: s for rows in found for s in rows if s["id"] in set(ids)}
    if skipped and len(unique) < len(ids):
        try:
            more = await _listed(viewer, [i for i in ids if i not in unique])
        except HTTPException:
            raise HTTPException(502, SEARCH_FAILED) from None
        unique.update((s["id"], s) for s in more if s["id"] in set(ids))
    sessions = [unique[i] for i in ids if i in unique]
    await relabel(viewer, sessions, viewer.readable)
    return sessions


async def placed(viewer: Viewer, ids: list[str]) -> dict[str, dict]:
    """Each of these sessions the user can read, by ID, with its XNAT project and labels, for
    checks and for calls to XNAT about it; asked MAX_SESSIONS at a time."""
    out = {}
    for chunk in _chunks(list(dict.fromkeys(ids)), MAX_SESSIONS):
        for s in await lookup(viewer, chunk):
            out[s["id"]] = s
    return out


class Memo:
    """A value per key, reused while fresh; one build per key at a time; least recently used
    dropped past `size`."""

    def __init__(self, fresh: float, size: int = 1000):
        self.fresh, self.size = fresh, size
        self._values: OrderedDict[Any, tuple[float, Any]] = OrderedDict()
        self._tasks: dict[Any, asyncio.Task] = {}

    async def get(
        self, key: Any, build: Callable[[], Awaitable[Any]], renew: bool = False
    ) -> Any:
        found = self._values.get(key)
        if found and not renew and time.monotonic() - found[0] < self.fresh:
            self._values.move_to_end(key)
            return found[1]
        task = self._tasks.get(key)
        if task is None or task.done():
            task = self._tasks[key] = asyncio.create_task(self._build(key, build))
            task.add_done_callback(lambda t: t.cancelled() or t.exception())
        return await asyncio.shield(task)

    async def _build(self, key: Any, build: Callable[[], Awaitable[Any]]) -> Any:
        try:
            value = await build()
            if self._tasks.get(key) is asyncio.current_task():
                self._values[key] = (time.monotonic(), value)
                self._values.move_to_end(key)
                while len(self._values) > self.size:
                    self._values.popitem(last=False)
            return value
        finally:
            if self._tasks.get(key) is asyncio.current_task():
                self._tasks.pop(key, None)

    def drop(self, key: Any) -> None:
        self._values.pop(key, None)
        self._tasks.pop(key, None)

    def keys(self) -> list[Any]:
        return list(dict.fromkeys([*self._values, *self._tasks]))
