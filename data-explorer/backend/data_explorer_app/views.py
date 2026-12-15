"""Each page's data, read from XNAT as the signed-in user when the page asks for it: a
project's sessions and subjects, a subject's sessions, Find and the quick search."""

import asyncio
import dataclasses
from typing import Any

from fastapi import HTTPException

from . import process, search, xnat
from .search import (
    EXTRA_COLUMNS,
    INACTIVE_ID,
    REST_COLUMNS,
    SUBJECT,
    Filters,
    Searches,
    Viewer,
    bad,
    build_part,
    contains,
    criterion,
    in_projects,
    is_session,
    rest_session,
    session_columns,
    subject_columns,
)

SESSION_FACETS = ("modality", "date")
FIND_FACETS = ("modality", "project", "date")
SUBJECT_SORTS = ("label", "inserted")
# With only these columns, a project's listing names its sessions by their labels there.
PROJECT_LABEL_COLUMNS = "ID,label,project,subject_label"
QUICK_PROJECTS, QUICK_SUBJECTS, QUICK_SESSIONS = 8, 10, 10
# XNAT's label filters match anywhere in a label, ignoring case, so quick search reads this many
# matches and ranks the labels that start with the words first.
QUICK_READ_SUBJECTS, QUICK_READ_SESSIONS = 1000, 200
SITE_LISTINGS = ("/data/experiments", "/data/subjects")
MAX_FIND_PROJECTS = 2000


def paging(number: int, size: int) -> tuple[int, int]:
    if number < 1 or not 1 <= size <= search.MAX_SIZE:
        raise bad(f"Pages start at 1 and hold 1 to {search.MAX_SIZE} rows.")
    return number, size


def ordering(
    sort: str | None, order: str | None, sorts=search.SORTS
) -> tuple[str, bool]:
    sort = sort or "date"
    if sort not in sorts:
        raise bad(f"Sort by {', '.join(sorts)}.")
    if order not in (None, "", "asc", "desc"):
        raise bad("Sort order is asc or desc.")
    return sort, order != "asc"


def _rows_of(rows: list[tuple[search.Part, dict]], project: str | None) -> list[dict]:
    return [search.session(r, part, project) for part, r in rows]


async def _project_searches(
    viewer: Viewer,
    searches: Searches,
    project: str,
    q: str | None,
    modality: list[str] | None,
    start: str | None,
    end: str | None,
    first: bool,
) -> search.Saved:
    """A project's (or Inactive projects') session searches for these filters; a real
    project's carry its labels, so a session shared in shows its labels there."""
    scope = viewer.project_scope(project)
    filters = Filters(
        projects=scope,
        modalities=search.modalities(modality),
        start=search.iso_date(start, "from date"),
        end=search.iso_date(end, "to date"),
        words=search.words(q),
    )
    labelled = None if project == INACTIVE_ID else project

    async def build() -> tuple[list[search.Part], tuple[str, ...]]:
        return await search.per_type(
            viewer.types,
            lambda xsi: build_part(
                viewer,
                xsi,
                session_columns(xsi, labelled),
                filters.where(xsi, shared_labels=True),
            ),
        )

    return await search.opened(
        searches,
        (viewer.username, "sessions", project, filters),
        viewer.username,
        build,
        first,
    )


async def project_sessions(
    viewer: Viewer,
    searches: Searches,
    project: str,
    q: str | None,
    modality: list[str] | None,
    start: str | None,
    end: str | None,
    sort: str | None,
    order: str | None,
    number: int,
    size: int,
) -> dict:
    sort, desc = ordering(sort, order, search.SORTS[:-1])
    number, size = paging(number, size)
    saved = await _project_searches(
        viewer, searches, project, q, modality, start, end, number == 1
    )
    rows, found = await asyncio.gather(
        search.page(viewer, saved, sort, desc, number, size),
        search.facets(viewer, saved, SESSION_FACETS),
    )
    labelled = None if project == INACTIVE_ID else project
    sessions = _rows_of(rows, labelled)
    if labelled is None:
        await search.relabel(viewer, sessions, viewer.inactive)
    return {
        "total": saved.total,
        "page": number,
        "size": size,
        "rows": sessions,
        "facets": found,
        "partial": list(saved.skipped),
    }


async def project_session_ids(
    viewer: Viewer,
    searches: Searches,
    project: str,
    q: str | None,
    modality: list[str] | None,
    start: str | None,
    end: str | None,
    sort: str | None,
    order: str | None,
    limit: int,
) -> dict:
    """The first `limit` session IDs of a project's view, in its order, for select-all."""
    sort, desc = ordering(sort, order, search.SORTS[:-1])
    if not 1 <= limit <= search.MAX_SESSIONS:
        raise bad(f"Ask for 1 to {search.MAX_SESSIONS} sessions.")
    saved = await _project_searches(
        viewer, searches, project, q, modality, start, end, True
    )
    rows = await search.page(viewer, saved, sort, desc, 1, limit)
    return {"ids": [search.row_key(r, part) for part, r in rows]}


async def project_subjects(
    viewer: Viewer,
    searches: Searches,
    project: str,
    q: str | None,
    sort: str | None,
    order: str | None,
    number: int,
    size: int,
) -> dict:
    scope = viewer.project_scope(project)
    text = search.words(q)
    sort, desc = ordering(sort or "label", order or "asc", SUBJECT_SORTS)
    number, size = paging(number, size)
    labelled = None if project == INACTIVE_ID else project
    where = [in_projects(SUBJECT, scope)]
    if text:
        where.append(
            contains([f"{SUBJECT}/label", f"{SUBJECT}/sharing/share/label"], text)
        )

    async def build() -> tuple[list[search.Part], tuple[str, ...]]:
        return [await build_part(viewer, SUBJECT, subject_columns(labelled), where)], ()

    saved = await search.opened(
        searches,
        (viewer.username, "subjects", project, text),
        viewer.username,
        build,
        number == 1,
    )
    if labelled is None and viewer.settings.merge_inactive_subjects:
        by_label = desc and sort == "label"
        return await _merged_subjects(viewer, saved, scope, by_label, number, size)
    rows = await search.page(viewer, saved, sort, desc, number, size)

    def value(part: search.Part, row: dict, header: str) -> str:
        key = part.keys.get(header)
        return str(row.get(key) or "") if key else ""

    subjects = [
        {
            "id": search.row_key(r, part),
            "label": value(part, r, "plabel") or value(part, r, "label"),
            "project": labelled or value(part, r, "project"),
            "inserted": value(part, r, "inserted"),
        }
        for part, r in rows
    ]
    if labelled is None:
        await search.relabel_subjects(viewer, subjects, scope)
    return {"total": saved.total, "page": number, "size": size, "rows": subjects}


async def _merged_subjects(
    viewer: Viewer,
    saved: search.Saved,
    scope: tuple[str, ...],
    desc: bool,
    number: int,
    size: int,
) -> dict:
    """Inactive projects' subjects as one per label, for sites whose labels there name the
    patient: the label facet gives every label and how many subjects hold it, so pages and the
    total count labels. In label order, reversed with `desc`."""
    found = await search.facets(viewer, saved, ("label",))
    labels = sorted(
        (f for f in found["label"] if xnat.XNAT_ID.fullmatch(f["value"])),
        key=lambda f: f["value"],
        reverse=desc,
    )
    shown = labels[(number - 1) * size : number * size]
    held: dict[str, list[dict]] = {}
    if shown:
        columns = [
            search.Column(SUBJECT, f"{SUBJECT}/{c}", c) for c in ("ID", "label")
        ] + [search.Column(SUBJECT, c, c.lower()) for c in ("PROJECT", "INSERT_DATE")]
        where = [
            in_projects(SUBJECT, scope),
            search.either(
                criterion(f"{SUBJECT}/label", "=", f["value"]) for f in shown
            ),
        ]
        for r in await search.search_rows(viewer, SUBJECT, columns, where):
            held.setdefault(str(r.get("label") or ""), []).append(r)
    rows = []
    for f in shown:
        subjects = sorted(held.get(f["value"], []), key=lambda r: str(r.get("ID")))
        projects = sorted({str(r.get("project") or "") for r in subjects} - {""})
        rows.append(
            {
                "id": f"label:{f['value']}",
                "label": f["value"],
                "project": projects[0] if projects else "",
                "projects": projects,
                "subjects": f["count"],
                "inserted": min(
                    (str(r.get("insert_date") or "") for r in subjects), default=""
                ),
            }
        )
    return {
        "total": len(labels),
        "page": number,
        "size": size,
        "rows": rows,
        "merged": True,
    }


async def _listing(viewer: Viewer, path: str, params: dict[str, str]) -> list[dict]:
    try:
        found = await xnat.json_get(viewer.settings, viewer.token, path, params)
    except HTTPException as exc:
        # XNAT 1.10 can answer 404 to the first listings it gets at once after a restart;
        # a site-wide listing is never missing, so it is asked once more.
        if exc.status_code != 404 or path not in SITE_LISTINGS:
            raise
        try:
            found = await xnat.json_get(viewer.settings, viewer.token, path, params)
        except HTTPException as again:
            if again.status_code != 404:
                raise
            found = {}
    return xnat.result_rows(found)


async def _experiments(viewer: Viewer, path: str, params: dict[str, str]) -> list[dict]:
    """A REST listing of sessions, with modality, accession and session type unless XNAT
    refuses those columns."""
    try:
        rows = await _listing(
            viewer, path, {**params, "columns": REST_COLUMNS + EXTRA_COLUMNS}
        )
    except HTTPException as exc:
        if exc.status_code not in (400, 502):
            raise
        rows = await _listing(viewer, path, {**params, "columns": REST_COLUMNS})
    return [rest_session(r) for r in rows if is_session(r)]


async def subject_sessions(viewer: Viewer, project: str, subject: str) -> dict:
    scope = viewer.project_scope(project)
    if project == INACTIVE_ID:
        rows, partial = await _inactive_subject_sessions(viewer, scope, subject)
        return {"rows": rows, "partial": partial}
    if not xnat.XNAT_ID.fullmatch(subject):
        raise HTTPException(404, "Not found in XNAT.")
    path = f"/data/projects/{project}/subjects/{subject}/experiments"
    sessions, labelled = await asyncio.gather(
        _experiments(viewer, path, {}),
        _listing(viewer, path, {"columns": PROJECT_LABEL_COLUMNS}),
    )
    labels = {str(r.get("ID")): r for r in labelled}
    for s in sessions:
        here = labels.get(s["id"], {})
        s["project"] = project
        s["label"] = str(here.get("label") or s["label"])
        s["subjectLabel"] = str(here.get("subject_label") or s["subjectLabel"])
    sessions.sort(key=lambda s: (s["date"], s["id"]), reverse=True)
    return {"rows": sessions, "partial": []}


async def _inactive_subject_sessions(
    viewer: Viewer, scope: tuple[str, ...], subject: str
) -> tuple[list[dict], list[str]]:
    """A subject in Inactive projects: an XNAT subject ID, or when the site merges subjects by
    label, `label:` and the label, for that subject in every inactive project; and the session
    types XNAT failed to search."""
    label = subject.removeprefix("label:") if subject.startswith("label:") else None
    if not xnat.XNAT_ID.fullmatch(label if label is not None else subject):
        raise HTTPException(404, "Not found in XNAT.")

    async def one(xsi: str) -> list[dict]:
        match = (
            criterion(f"{SUBJECT}/label", "=", label)
            if label is not None
            else criterion(f"{xsi}/subject_ID", "=", subject)
        )
        rows = await search.search_rows(
            viewer, xsi, session_columns(xsi), [in_projects(xsi, scope), match]
        )
        part = search.Part(xsi, "", 0, {h: h for h in rows[0]} if rows else {})
        return [search.session(r, part) for r in rows]

    lists, skipped = await search.per_type(viewer.types, one)
    found = [s for rows in lists for s in rows]
    found.sort(key=lambda s: (s["date"], s["id"]), reverse=True)
    await search.relabel(viewer, found, scope)
    return found, list(skipped)


def find_filters(viewer: Viewer, body: dict) -> Filters:
    if not isinstance(body, dict):
        raise bad("Send the filters as a JSON object.")
    projects: list[str] = []
    asked = body.get("projects") or []
    if not isinstance(asked, list) or len(asked) > MAX_FIND_PROJECTS:
        raise bad("Choose up to 2,000 projects.")
    for p in asked:
        if not isinstance(p, str):
            raise bad("That is not a project ID.")
        try:
            projects += viewer.project_scope(p)
        except HTTPException:
            raise bad(f"{p[:64]!r} is not a project you can open.") from None
    accession = body.get("accession")
    if accession not in (None, "", "present", "missing"):
        accession = search.words(accession, "accession number")
    scan = search.scan_terms(body.get("scan"))
    return Filters(
        projects=tuple(dict.fromkeys(projects)),
        modalities=search.modalities(body.get("modalities")),
        start=search.iso_date(body.get("from"), "from date"),
        end=search.iso_date(body.get("to"), "to date"),
        words=search.words(body.get("q")),
        accession=accession or "",
        scan=scan,
        scan_all=search.scan_all(body.get("scanAll")) and len(scan) > 1,
        added_since=search.iso_date(body.get("addedSince"), "added-since date"),
    )


def _shown_in(viewer: Viewer, saved: search.Saved) -> tuple[str, ...]:
    """The projects a Find's rows show under: the ones it is limited to, else every project
    the user can open."""
    return (saved.filters and saved.filters.projects) or tuple(viewer.readable)


async def _find_rows(viewer: Viewer, saved: search.Saved, rows) -> list[dict]:
    sessions = _rows_of(rows, None)
    shown_in = _shown_in(viewer, saved)
    if not search.apply_shared(saved, sessions, shown_in):
        await search.relabel(viewer, sessions, shown_in)
    return sessions


def _learn_shared(viewer: Viewer, saved: search.Saved) -> None:
    """Starts learning a Find's sessions seen only through a share, unless it is learned,
    under way, or its project facet shows only projects the user can open."""
    if (
        saved.shared is not None
        or saved.filters is None
        or "project" not in saved.facets
    ):
        return
    if saved.learning is not None and not saved.learning.done():
        return
    shown_in = _shown_in(viewer, saved)
    homes = {f["value"] for f in saved.facets["project"]}
    others = sorted(homes - set(shown_in))
    if not others:
        saved.shared = {}
        return
    saved.learning = asyncio.create_task(
        search.learn_shared(viewer, saved, others, shown_in)
    )
    saved.learning.add_done_callback(lambda t: t.cancelled() or t.exception())


def _find_build(viewer: Viewer, filters: Filters):
    async def build() -> tuple[list[search.Part], tuple[str, ...]]:
        if filters.scan_all:
            return await search.all_scans_parts(viewer, filters)
        return await search.per_type(
            viewer.types,
            lambda xsi: build_part(
                viewer, xsi, session_columns(xsi), filters.where(xsi)
            ),
        )

    return build


async def _modalities_to_add(
    viewer: Viewer, searches: Searches, filters: Filters
) -> list | None:
    """The modality facet of the same Find without its modalities, so the ones not picked
    keep their counts and picking one adds its sessions. None when the modalities are the
    only filter: that search would be every session."""
    rest = dataclasses.replace(filters, modalities=())
    if not filters.modalities or not rest.any():
        return None
    key = (viewer.username, "find", rest)
    saved = await search.opened(
        searches, key, viewer.username, _find_build(viewer, rest), True
    )
    saved.filters = rest
    return (await search.facets(viewer, saved, ("modality",)))["modality"]


async def find(viewer: Viewer, searches: Searches, body: dict) -> dict:
    filters = find_filters(viewer, body)
    if not filters.any():
        raise bad("Set at least one filter to find sessions.")
    sort, desc = ordering(body.get("sort"), body.get("dir"))
    size = body.get("size") or 50
    if not isinstance(size, int) or isinstance(size, bool):
        raise bad("A page size is a whole number.")
    _, size = paging(1, size)
    key = (viewer.username, "find", filters)
    saved = await search.opened(
        searches, key, viewer.username, _find_build(viewer, filters), True
    )
    saved.filters = filters
    rows, found, modality = await asyncio.gather(
        search.page(viewer, saved, sort, desc, 1, size),
        search.facets(viewer, saved, FIND_FACETS),
        _modalities_to_add(viewer, searches, filters),
    )
    if modality is not None:
        found = {**found, "modality": modality}
    if len(filters.projects) == 1:
        found = {
            **found,
            "project": [{"value": filters.projects[0], "count": saved.total}],
        }
    else:
        shown_in = set(_shown_in(viewer, saved))
        found = {
            **found,
            "project": [f for f in found["project"] if f["value"] in shown_in],
        }
    _learn_shared(viewer, saved)
    return {
        "token": searches.token(viewer.username, key, size, (sort, desc)),
        "total": saved.total,
        "page": 1,
        "size": size,
        "rows": await _find_rows(viewer, saved, rows),
        "facets": found,
        "partial": list(saved.skipped),
    }


def _found(
    searches: Searches, viewer: Viewer, token: str
) -> tuple[search.Saved, search.FindView]:
    found = searches.find_token(viewer.username, token)
    if found is None:
        raise HTTPException(410, "This search has expired. Run it again.")
    saved, view = found
    if saved.filters is not None:
        saved.build = _find_build(viewer, saved.filters)
    return saved, view


async def find_page(
    viewer: Viewer,
    searches: Searches,
    token: str,
    number: int,
    sort: str | None,
    order: str | None,
) -> dict:
    saved, view = _found(searches, viewer, token)
    if sort is None and order is None:
        sort, desc = view.sort
    else:
        sort, desc = ordering(sort, order)
    number, size = paging(number, view.size)
    view.sort = (sort, desc)
    rows = await search.page(viewer, saved, sort, desc, number, size)
    _learn_shared(viewer, saved)
    return {
        "total": saved.total,
        "page": number,
        "size": size,
        "rows": await _find_rows(viewer, saved, rows),
        "partial": list(saved.skipped),
    }


async def find_ids(viewer: Viewer, searches: Searches, token: str, limit: int) -> dict:
    saved, view = _found(searches, viewer, token)
    if not 1 <= limit <= search.MAX_SESSIONS:
        raise bad(f"Ask for 1 to {search.MAX_SESSIONS} sessions.")
    sort, desc = view.sort
    rows = await search.page(viewer, saved, sort, desc, 1, limit)
    return {"ids": [search.row_key(r, part) for part, r in rows]}


def _ranked(rows: list[dict], text: str, keys: tuple[str, ...]) -> list[dict]:
    """The rows whose `keys` hold `text`, those starting with it first, then by label."""

    def place(row: dict) -> int | None:
        values = [str(row.get(k) or "").lower() for k in keys]
        if any(v.startswith(text) for v in values):
            return 0
        return 1 if any(text in v for v in values) else None

    placed = [(p, r) for r in rows if (p := place(r)) is not None]
    placed.sort(key=lambda pr: (pr[0], str(pr[1]["label"]).lower(), str(pr[1]["id"])))
    return [r for _, r in placed]


async def quick(viewer: Viewer, shown: list[dict], q: str) -> dict:
    """Projects from the user's list whose ID or name holds the words; subjects and sessions
    whose label (or a session's accession number) holds them, those starting with them first,
    a few of each."""
    text = q.strip(" ").lower()
    projects = [
        {"id": p["id"], "name": p["name"]}
        for p in shown
        if p.get("role") != "none"
        and (text in p["id"].lower() or text in str(p.get("name") or "").lower())
    ][:QUICK_PROJECTS]
    if not search.WORDS.fullmatch(text):
        return {"projects": projects, "subjects": [], "sessions": []}
    pattern = f"{text}*"

    async def subjects() -> list[dict]:
        rows = await _listing(
            viewer,
            "/data/subjects",
            {
                "label": pattern,
                "columns": "ID,label,project",
                "limit": str(QUICK_READ_SUBJECTS),
            },
        )
        found = [
            {
                "id": str(r.get("ID") or ""),
                "label": str(r.get("label") or ""),
                "project": str(r.get("project") or ""),
            }
            for r in rows
        ]
        found = _ranked(found, text, ("label",))[:QUICK_SUBJECTS]
        await search.relabel_subjects(viewer, found, viewer.readable)
        return found

    async def sessions() -> list[dict]:
        limit = str(QUICK_READ_SESSIONS)

        async def one(xsi: str) -> list[dict]:
            found = await asyncio.gather(
                *(
                    _experiments(
                        viewer,
                        "/data/experiments",
                        {"xsiType": xsi, field: pattern, "limit": limit},
                    )
                    for field in ("label", "dcmAccessionNumber")
                )
            )
            return [s for rows in found for s in rows]

        found, skipped = await search.per_type(viewer.types, one)
        unique = {s["id"]: s for rows in found for s in rows}
        picked = _ranked(list(unique.values()), text, ("label", "accession"))
        picked = picked[:QUICK_SESSIONS]
        await search.relabel(viewer, picked, viewer.readable)
        return picked, list(skipped)

    found_subjects, (found_sessions, partial) = await asyncio.gather(
        subjects(), sessions()
    )
    return {
        "projects": projects,
        "subjects": found_subjects,
        "sessions": found_sessions,
        "partial": partial,
    }


def counts_for(shown: list[dict], counts: dict[str, dict[str, int]]) -> dict:
    """The caller's projects' counts; Inactive projects sums its parts, which are given too."""
    out: dict[str, Any] = {}
    for p in shown:
        if p["id"] == INACTIVE_ID:
            parts = [counts[x["id"]] for x in p.get("parts") or [] if x["id"] in counts]
            out.update(
                (x["id"], counts[x["id"]])
                for x in p.get("parts") or []
                if x["id"] in counts
            )
            if parts:
                out[INACTIVE_ID] = {
                    k: sum(c[k] for c in parts)
                    for k in ("MR", "CT", "PET", "other", "total")
                }
        elif p["id"] in counts:
            out[p["id"]] = counts[p["id"]]
    return out


async def session_scans(
    viewer: Viewer, ids: list[str]
) -> tuple[dict[str, list[dict]], list[str]]:
    """Each of these sessions' scans ({id, type, desc}), from one search per session type, and
    the session types XNAT failed to search."""
    ids = search.session_ids(ids)
    if not ids or not viewer.types:
        return {}, []
    wanted = set(ids)

    async def one(xsi: str) -> list[dict]:
        columns = [
            search.Column(xsi, f"{xsi}/ID", "id"),
            search.Column(xsi, f"{xsi}/scans/scan/ID", "scan"),
            search.Column(xsi, f"{xsi}/scans/scan/type", "type"),
            search.Column(xsi, f"{xsi}/scans/scan/series_description", "desc"),
        ]
        return await search.search_rows(viewer, xsi, columns, [search.any_id(xsi, ids)])

    found, skipped = await search.per_type(viewer.types, one)
    out: dict[str, dict[str, dict]] = {}
    for rows in found:
        for r in rows:
            if r.get("id") in wanted and r.get("scan"):
                out.setdefault(str(r["id"]), {})[str(r["scan"])] = {
                    "id": str(r["scan"]),
                    "type": str(r.get("type") or "")[:200],
                    "desc": str(r.get("desc") or "")[:200],
                }
    return {s: list(scans.values()) for s, scans in out.items()}, list(skipped)


async def not_picked(
    viewer: Viewer, words: str, targets: list[tuple[str, str | None]]
) -> set[tuple[str, str]]:
    """The scan targets a worklist's choice of scans doesn't take, read from one search per
    session type."""
    asked = sorted({s for s, scan in targets if scan is not None})
    if not words or not asked:
        return set()
    found, skipped = await session_scans(viewer, asked)
    unread = sorted(set(asked) - found.keys())
    if skipped and unread:
        kinds = await search.placed(viewer, unread)
        if any(k.get("xsiType") in skipped for k in kinds.values()):
            raise HTTPException(
                502, "XNAT failed to list the scans of some of these sessions."
            )
    taken = {
        (s, x["id"])
        for s, scans in found.items()
        for x in scans
        if process.picks(words, x)
    }
    return {(s, scan) for s, scan in targets if scan is not None} - taken


async def scan_types(viewer: Viewer, ids: list[str]) -> dict:
    """The scan types among these sessions, each with how many of the sessions and scans hold it,
    most sessions first: a scan's type, else its series description. One search per session
    type, reading every scan; names the session types XNAT failed to search."""
    found, skipped = await session_scans(viewer, ids)
    scans: dict[tuple[str, str], str] = {
        (s, x["id"]): x["type"] or x["desc"]
        for s, held in found.items()
        for x in held
        if x["type"] or x["desc"]
    }
    sessions: dict[str, set[str]] = {}
    counts: dict[str, int] = {}
    for (session, _), name in scans.items():
        sessions.setdefault(name, set()).add(session)
        counts[name] = counts.get(name, 0) + 1
    return {
        "types": [
            {"type": name, "sessions": len(held), "scans": counts[name]}
            for name, held in sorted(sessions.items(), key=lambda t: (-len(t[1]), t[0]))
        ],
        "partial": list(skipped),
    }
