"""What the page shows of a session, a project's people and the prearchive, read from XNAT's
listings as the signed-in user and given in the page's own shapes. XNAT decides what each user
may read."""

import asyncio
import html
import re
import xml.etree.ElementTree as ElementTree
from urllib.parse import quote, unquote

from fastapi import HTTPException

from . import xnat
from .members import ROLES
from .settings import Settings

SCAN_COLUMNS = "ID,type,series_description,quality,frames,modality,note,UID,xsiType"
_DICOM_TAG = re.compile(r"^\([0-9A-F]{4},[0-9A-F]{4}\)$", re.IGNORECASE)
_FILE_URI = re.compile(
    r"/experiments/[^/]+/(?:(scans|assessors|reconstructions)/([^/]+)/(?:(?:in|out)/)?)?"
    r"resources/([^/]+)/files/(.+)$"
)
_KIND_RANK = {"scan": 0, "session": 1, "reconstruction": 2, "assessor": 3}
# Files in a DICOM resource that aren't images.
_NOT_IMAGES = re.compile(r"\.(?:xml|txt|json|gif|png|jpe?g)$", re.IGNORECASE)
_LEADING_NUMBER = re.compile(r"^\s*[-+]?(\d+(\.\d*)?|\.\d+)")
_CATALOG_ENTRY = "{http://nrg.wustl.edu/catalog}entry"


def _session(session: str) -> str:
    if not xnat.XNAT_ID.fullmatch(session):
        raise HTTPException(404, "Not found in XNAT.")
    return session


def _scan(scan: str) -> str:
    if not re.fullmatch(xnat.LABEL, scan):
        raise HTTPException(404, "Not found in XNAT.")
    return scan


def _number(value) -> int | None:
    if value in (None, ""):
        return None if value is None else 0
    try:
        return int(float(value))
    except (TypeError, ValueError):
        return None


def _leading(value: str) -> float:
    found = _LEADING_NUMBER.match(value)
    return float(found[1]) if found else 0.0


def _natural(name: str) -> list:
    return [int(t) if t.isdigit() else t.lower() for t in re.split(r"(\d+)", name)]


def _in_instance_order(catalog: bytes) -> list[str] | None:
    """A resource catalog's files in the instance order XNAT recorded as it archived them, the
    rest after them by name; None unless every entry names its file by a path inside the
    resource."""
    try:
        root = ElementTree.fromstring(catalog)
    except ElementTree.ParseError:
        return None
    entries = [
        (e.get("URI") or "", e.get("instanceNumber")) for e in root.iter(_CATALOG_ENTRY)
    ]
    if not entries or any(not u or u.startswith("/") or "://" in u for u, _ in entries):
        return None
    numbered = {u: int(n) for u, n in entries if n and n.lstrip("-").isdigit()}
    return sorted(
        (u for u, _ in entries),
        key=lambda u: (u not in numbered, numbered.get(u, 0), _natural(u)),
    )


async def scans(settings: Settings, token: str, session: str) -> list[dict]:
    """A session's scans in ID order, with their descriptions, quality and frames; without
    the extra columns when XNAT refuses them."""
    path = f"/data/experiments/{_session(session)}/scans"
    try:
        rows = await xnat.rows(settings, token, path, {"columns": SCAN_COLUMNS})
    except HTTPException as exc:
        if exc.status_code not in (400, 502):
            raise
        rows = await xnat.rows(settings, token, path, {})
    found = [
        {
            "id": str(x.get("ID") or ""),
            "desc": x.get("series_description")
            or x.get("type")
            or f"Scan {x.get('ID')}",
            "type": x.get("type") or "",
            "quality": x.get("quality") or "",
            "frames": _number(x.get("frames")) or None,
            "modality": x.get("modality") or "",
            "note": x.get("note") or "",
            "uid": x.get("UID") or "",
            "xsiType": x.get("xsiType") or "",
        }
        for x in rows
    ]
    return sorted(found, key=lambda s: _leading(s["id"]))


def _resource(x: dict) -> dict:
    return {
        "label": x.get("label") or "Files",
        "format": x.get("format") or "",
        "count": _number(x.get("file_count")),
        "size": _number(x.get("file_size")),
    }


async def scan_resources(
    settings: Settings, token: str, session: str, scan: str
) -> list[dict]:
    path = f"/data/experiments/{_session(session)}/scans/{_scan(scan)}/resources"
    return [_resource(x) for x in await xnat.rows(settings, token, path, {})]


async def images(settings: Settings, token: str, session: str, scan: str) -> list[str]:
    """Where the page downloads a scan's DICOM images from, in the instance order XNAT recorded
    in the resource's catalog or else by name; none without a DICOM resource."""
    path = f"/data/experiments/{_session(session)}/scans/{_scan(scan)}/resources"
    resources = [_resource(x) for x in await xnat.rows(settings, token, path, {})]
    dicom = next((r for r in resources if r["label"] == "DICOM"), None) or next(
        (
            r
            for r in resources
            if r["format"].lower() == "dicom" and r["label"].lower() != "secondary"
        ),
        None,
    )
    if not dicom or not re.fullmatch(xnat.LABEL, dicom["label"]):
        return []
    base = f"{path}/{dicom['label']}"
    catalog, _ = await xnat.fetch(
        settings, token, base, {"format": "xml"}, settings.max_json_bytes
    )
    names = _in_instance_order(catalog)
    if names is None:
        listed = [
            unquote(uri[uri.index("/files/") + 7 :])
            for f in await xnat.rows(settings, token, f"{base}/files", {})
            if "/files/" in (uri := str(f.get("URI") or ""))
        ]
        names = sorted(listed, key=_natural)
    shown = [quote(n) for n in names if not _NOT_IMAGES.search(n)]
    url = "/api/download" + quote(
        f"/data/experiments/{session}/scans/{scan}/resources/{dicom['label']}/files",
        safe="/",
    )
    return [f"{url}/{n}" for n in shown]


def dicom_tags(rows: list[dict]) -> list[dict]:
    """XNAT's dicomdump rows, which go one sequence deep: the sequence's own row, tag2 repeating
    tag1, opens each of its items, and the item's elements follow with the sequence in tag1. A
    sequence inside an item comes as one row without its items. A Siemens CSA header's fields
    carry the field name in tag2. Values and descriptions arrive HTML-escaped."""
    tags: list[dict] = []
    parents: dict[str, dict] = {}
    for x in rows:
        tag1, tag2 = str(x.get("tag1") or ""), str(x.get("tag2") or "")
        el = {
            "tag": tag2 or tag1,
            "vr": str(x.get("vr") or ""),
            "value": html.unescape(str(x.get("value") or "")),
            "name": html.unescape(str(x.get("desc") or "")),
        }
        if not tag2:
            tags.append({**el, "items": []} if el["vr"] == "SQ" else el)
            continue
        csa = not _DICOM_TAG.match(tag2)
        parent = parents.get(tag1)
        if parent is None:
            parent = (
                {"tag": tag1, "vr": "", "value": "", "name": el["name"], "fields": []}
                if csa
                else {**el, "items": []}
            )
            parents[tag1] = parent
            tags.append(parent)
        if csa:
            parent.setdefault("fields", []).append({**el, "tag": "", "name": tag2})
        elif tag2 == tag1:
            parent.setdefault("items", []).append([])
        else:
            items = parent.setdefault("items", [])
            if not items:
                items.append([])
            items[-1].append(el)
    return tags


async def dicom_header(
    settings: Settings, token: str, project: str, session: str, scan: str
) -> list[dict]:
    if not xnat.PROJECT_ID.fullmatch(project) or not xnat.XNAT_ID.fullmatch(scan):
        raise HTTPException(404, "Not found in XNAT.")
    src = f"/archive/projects/{project}/experiments/{_session(session)}/scans/{scan}"
    return dicom_tags(await xnat.rows(settings, token, xnat.DICOM_DUMP, {"src": src}))


def group_files(rows: list[dict]) -> list[dict]:
    """XNAT's all-files listing, grouped by the resource each file belongs to: scans', then
    the session's, reconstructions' and assessors'."""
    groups: dict[str, dict] = {}
    for f in rows:
        uri = str(f.get("URI") or "")
        m = _FILE_URI.search(uri)
        if not m:
            continue
        base = (
            "/data"
            + uri[
                uri.index("/experiments/") : uri.rindex(
                    "/files/", 0, len(uri) - len(m[4])
                )
            ]
        )
        group = groups.setdefault(
            base,
            {
                "key": base,
                "kind": m[1][:-1] if m[1] else "session",
                "owner": unquote(m[2]) if m[2] else "",
                "label": f.get("collection") or unquote(m[3]),
                "base": base,
                "size": 0,
                "files": [],
            },
        )
        size = _number(f.get("Size")) or 0
        group["files"].append(
            {"name": unquote(m[4]), "size": size, "path": f"{base}/files/{m[4]}"}
        )
        group["size"] += size
    return sorted(
        groups.values(),
        key=lambda g: (
            _KIND_RANK[g["kind"]],
            _leading(g["owner"]),
            g["owner"],
            g["label"],
        ),
    )


async def files(settings: Settings, token: str, session: str) -> list[dict]:
    path = f"/data/experiments/{_session(session)}/files"
    return group_files(await xnat.rows(settings, token, path, {"all": "true"}))


async def extras(settings: Settings, token: str, session: str) -> dict:
    """A session's assessors and its own resources; either is empty where XNAT refuses it."""
    base = f"/data/experiments/{_session(session)}"

    async def read(path: str) -> list[dict]:
        try:
            return await xnat.rows(settings, token, path, {})
        except HTTPException:
            return []

    assessors, resources = await asyncio.gather(
        read(base + "/assessors"), read(base + "/resources")
    )
    return {
        "assessors": [
            {
                "id": str(a.get("ID") or ""),
                "label": a.get("label") or "",
                "type": re.sub(
                    r"([a-z])([A-Z])",
                    r"\1 \2",
                    re.sub(r"Data$", "", re.sub(r"^\w+:", "", a.get("xsiType") or "")),
                ),
                "detail": a.get("xsiType") or "",
                "date": a.get("date") or a.get("insert_date") or "",
            }
            for a in assessors
        ],
        "resources": [_resource(x) for x in resources],
    }


async def people(settings: Settings, token: str, project: str) -> list[dict]:
    """A project's people with their role; someone in a group a site made is a viewer, shown
    under the group's name."""
    if not xnat.PROJECT_ID.fullmatch(project):
        raise HTTPException(404, "Not found in XNAT.")
    rows = await xnat.rows(settings, token, f"/data/projects/{project}/users", {})
    return [
        {
            "login": u.get("login") or "",
            "name": " ".join(x for x in (u.get("firstname"), u.get("lastname")) if x)
            or u.get("login")
            or "",
            "email": u.get("email") or "",
            "role": next(
                (r for r in ROLES if u.get("GROUP_ID") == f"{project}_{r}"), "viewer"
            ),
            "group": u.get("displayname") or "",
        }
        for u in rows
    ]


async def prearchive(settings: Settings, token: str) -> list[dict]:
    rows = await xnat.rows(settings, token, "/data/prearchive/projects", {})
    return [
        {
            "project": x.get("project") or "",
            "name": x.get("name") or "",
            "subject": x.get("subject") or "",
            "status": str(x.get("status") or "").removeprefix("_"),
            "uploaded": x.get("uploaded") or x.get("lastmod") or "",
            "scanDate": x.get("scan_date") or "",
            "timestamp": x.get("timestamp") or "",
            "folder": str(x.get("url") or "").split("/")[-1]
            or x.get("folderName")
            or x.get("name")
            or "",
        }
        for x in rows
    ]


async def waiting_reason(
    settings: Settings, token: str, project: str, timestamp: str, name: str
) -> str:
    """The last entry in a waiting session's prearchive log, which says why it waits."""
    path = f"/data/prearchive/projects/{project}/{timestamp}/{name}/logs"
    logs = await xnat.rows(settings, token, path, {})
    last = max(logs, key=lambda e: str(e.get("date") or ""), default={})
    return str(last.get("entry") or "").strip()
