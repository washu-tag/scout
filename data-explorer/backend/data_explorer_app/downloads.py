"""One zip for many sessions: XNAT builds a download catalog of the chosen scan types and
formats as the signed-in user, and the zip streams from it. Sessions are named to XNAT from
XNAT's own answer to a lookup as the user, never from the request."""

import re
from urllib.parse import quote

from fastapi import HTTPException

from . import xnat
from .settings import Settings

MAX_SESSIONS = 1000
_TEXT = re.compile(r"^[^\x00-\x1f]{1,128}$")
_FORMAT = re.compile(r"^[A-Za-z0-9_ .-]{1,64}$")
CATALOG = re.compile(r"^[A-Za-z0-9_@-][A-Za-z0-9_.@-]{0,199}$")


def _list(value, pattern: re.Pattern, limit: int, what: str) -> list[str]:
    if (
        not isinstance(value, list)
        or not 0 < len(value) <= limit
        or any(not isinstance(v, str) or not pattern.match(v) for v in value)
    ):
        raise HTTPException(400, f"Choose at least one {what}.")
    return list(dict.fromkeys(value))


def check(body: dict, index: dict[str, tuple]) -> dict:
    """The plan for any download: sessions the user can read (`index`, from a lookup), scan
    types, formats and the folder layout."""
    sessions = body.get("sessions")
    if not isinstance(sessions, list) or not 0 < len(sessions) <= MAX_SESSIONS:
        raise HTTPException(400, f"Download one to {MAX_SESSIONS} sessions at a time.")
    if any(not isinstance(s, str) or s not in index for s in sessions):
        raise HTTPException(404, "A session to download is not in your XNAT projects.")
    return {
        "sessions": list(dict.fromkeys(sessions)),
        "scanTypes": _list(body.get("scanTypes"), _TEXT, 500, "scan type"),
        "formats": _list(body.get("formats"), _FORMAT, 20, "format"),
        "layout": "project" if body.get("layout") == "project" else "session",
        "simplified": bool(body.get("simplified")),
    }


async def prepare(
    settings: Settings, token: str, plan: dict, index: dict[str, tuple]
) -> dict:
    options = []
    if plan["layout"] == "project":
        options += ["projectIncludedInPath", "subjectIncludedInPath"]
    if plan["simplified"]:
        options.append("simplified")
    # XNAT checks read access on the projects named in the body and fails (500) without them.
    request = {
        "projectIds": list(dict.fromkeys(index[s][0] for s in plan["sessions"])),
        "sessions": [":".join(index[s]) for s in plan["sessions"]],
        "scan_types": plan["scanTypes"],
        "scan_formats": plan["formats"],
        "options": options,
    }
    found = await xnat.post_json(
        settings, token, "/xapi/archive/downloadwithsize", request
    )
    if not isinstance(found, dict) or not CATALOG.match(str(found.get("id") or "")):
        raise HTTPException(502, "XNAT did not prepare the download.")
    try:
        size = int(found.get("size") or 0)
    except ValueError:
        size = 0
    return {"id": found["id"], "size": size}


async def archive(settings: Settings, token: str, catalog_id: str, name: str):
    if not CATALOG.match(catalog_id):
        raise HTTPException(404, "This download does not exist.")
    return await xnat.stream_zip(
        settings, token, f"/xapi/archive/download/{quote(catalog_id)}/zip", name
    )
