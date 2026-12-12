"""XNAT access as the signed-in user. Every request carries that user's own token for XNAT
(audience xnat) and nothing else, so XNAT's permissions decide what comes back and what may
change."""

import json
import re
import ssl
from urllib.parse import quote, urlencode

import httpx
from fastapi import HTTPException
from fastapi.responses import Response, StreamingResponse

from . import spool
from .settings import Settings

ID = r"[A-Za-z0-9_\-][A-Za-z0-9_.\-]{0,127}"
XNAT_ID = re.compile(rf"^{ID}$")
# XNAT's own rules, within what a search can carry: a project ID as XftStringUtils.isValidId
# allows, and a login as Users.isValidUsername allows plus @, which the openid plugin turns
# into _ when it names the XNAT account of a Keycloak username.
PROJECT_ID = re.compile(r"^[A-Za-z0-9_\-]{1,64}$")
USERNAME = re.compile(r"^[A-Za-z][A-Za-z0-9_.'@\-]{0,63}$")
XSI_TYPE = re.compile(r"^[A-Za-z0-9_]{1,32}:[A-Za-z0-9_]{1,64}$")
# Scan IDs and resource labels are free text in XNAT, so they may hold spaces and commas too.
_LABEL = r"[A-Za-z0-9_\-][A-Za-z0-9_.,\- ]{0,127}"
ALLOWED_PATHS = [
    re.compile(p)
    for p in (
        r"^/data/projects$",
        rf"^/data/projects/{ID}/(subjects|users)$",
        rf"^/data/projects/{ID}/subjects/{ID}/experiments$",
        r"^/data/experiments$",
        rf"^/data/experiments/{ID}/(scans|assessors|resources|files)$",
        rf"^/data/experiments/{ID}/scans/{_LABEL}/resources$",
        r"^/data/prearchive/projects$",
        rf"^/data/prearchive/projects/{ID}/{ID}/{ID}/logs$",
        r"^/data/services/dicomdump$",
        rf"^/xapi/experiments/{ID}/scan/{_LABEL}/(thumbnail|snapshot)(/[1-9]X[1-9])?$",
    )
]
ALLOWED_PARAMS = {
    "format",
    "columns",
    "xsiType",
    "owner",
    "member",
    "collaborator",
    "accessible",
    "limit",
    "all",
    "src",
    "permissions",
    "dataType",
}
DOWNLOAD_PATH = re.compile(
    rf"^/data/experiments/{ID}(/scans/[^/]{{1,512}}|/(assessors|reconstructions)/{ID}(/(in|out))?)?"
    rf"/resources/{_LABEL}/files(/.+)?$"
)
DICOM_DUMP = "/data/services/dicomdump"
DICOM_DUMP_SRC = re.compile(rf"^/archive/projects/{ID}/experiments/{ID}/scans/{ID}$")
_FILENAME = re.compile(r"[^A-Za-z0-9._-]+")
_PARAM_VALUE = re.compile(r"^[A-Za-z0-9_:,./\-]{0,1024}$")
IMAGE_TYPES = {"image/gif", "image/png", "image/jpeg"}
TEXT_BYTES = 1024 * 1024
# XNAT names a saved search after its owner's login and the time it was made.
SEARCH_ID = re.compile(r"^[A-Za-z0-9_@\-][A-Za-z0-9_.@\-]{0,199}$")
SEARCH_COLUMN = re.compile(r"^[a-z0-9_]{1,200}$")
# From the openid plugin's error page, which has no structured field for it.
NO_ACCOUNT = "no xnat account is mapped"
UNREACHABLE = "XNAT is not reachable right now."
CONFLICT = "XNAT refused this request."
NOT_JSON = "XNAT did not return JSON."


def _client(
    settings: Settings, token: str, timeout: httpx.Timeout | float
) -> httpx.AsyncClient:
    # A fresh client per request keeps a Set-Cookie from ever authenticating a later call.
    return httpx.AsyncClient(
        base_url=settings.xnat_api_url or settings.xnat_url,
        headers={"Authorization": f"Bearer {token}"},
        verify=ssl.create_default_context(),
        timeout=timeout,
        follow_redirects=False,
        trust_env=False,
    )


def _slow(settings: Settings) -> httpx.Timeout:
    """For calls XNAT may take minutes to answer: as long as a download may wait."""
    return httpx.Timeout(settings.timeout_seconds, read=settings.download_read_timeout)


class TooLarge(HTTPException):
    def __init__(self):
        super().__init__(502, "The XNAT response is too large.")


class Expired(Exception):
    """XNAT no longer has this saved search: it drops one an hour after its last read."""


def _refused(status: int, body: bytes) -> HTTPException:
    if status in (401, 403):
        if NO_ACCOUNT in body[:2048].decode("utf-8", "replace").lower():
            return HTTPException(
                409, "Open XNAT once to create your account, then reload."
            )
        return HTTPException(403, "XNAT did not allow this request.")
    if status == 404:
        return HTTPException(404, "Not found in XNAT.")
    return HTTPException(502, f"XNAT answered {status}.")


def no_dot_segments(path: str) -> str:
    # httpx resolves . and .. segments, which would send the request to another resource.
    if any(s in (".", "..") for s in path.split("?", 1)[0].split("/")):
        raise HTTPException(404, "This XNAT path is not available here.")
    return path


def check_request(path: str, params: dict[str, str]) -> dict[str, str]:
    if not any(p.match(no_dot_segments(path)) for p in ALLOWED_PATHS):
        raise HTTPException(404, "This XNAT path is not available here.")
    clean = {}
    for key, value in params.items():
        if key not in ALLOWED_PARAMS or not _PARAM_VALUE.match(value):
            raise HTTPException(400, f"The query parameter {key} is not allowed.")
        clean[key] = value
    if path == DICOM_DUMP:
        if not DICOM_DUMP_SRC.match(clean.get("src", "")):
            raise HTTPException(
                400, "The DICOM header is read for one archived scan at a time."
            )
    elif "src" in clean:
        raise HTTPException(400, "The query parameter src is not allowed.")
    if path.startswith("/data/"):
        clean["format"] = "json"
    return clean


async def _read(
    settings: Settings,
    token: str,
    method: str,
    url: str,
    limit: int,
    timeout: httpx.Timeout | None = None,
    **request,
) -> tuple[int, bytes, str]:
    async with _client(settings, token, timeout or settings.timeout_seconds) as client:
        try:
            async with client.stream(
                method, no_dot_segments(url), **request
            ) as upstream:
                body = bytearray()
                async for chunk in upstream.aiter_bytes():
                    body.extend(chunk)
                    if len(body) > limit:
                        raise TooLarge()
                status = upstream.status_code
                content_type = (
                    upstream.headers.get("content-type", "").split(";")[0].strip()
                )
        except httpx.RequestError:
            raise HTTPException(503, UNREACHABLE) from None
    return status, bytes(body), content_type


async def _write(
    settings: Settings,
    token: str,
    method: str,
    path: str,
    ok: tuple[int, ...] = (200, 201),
    timeout: httpx.Timeout | None = None,
    **request,
) -> bytes:
    """Changes something in XNAT as the user and returns XNAT's answer. Callers build the path
    and values from checked input; nothing here takes a path from the browser."""
    status, body, _ = await _read(
        settings, token, method, path, settings.max_json_bytes, timeout, **request
    )
    if status in ok:
        return body
    if status == 409:
        raise HTTPException(409, CONFLICT)
    raise _refused(status, body)


async def fetch(
    settings: Settings, token: str, path: str, query: dict[str, str], limit: int
) -> tuple[bytes, str]:
    """GETs a checked path as the user. Returns the body and its content type, or raises the
    HTTP error the browser should see."""
    url = no_dot_segments(path) + ("?" + urlencode(query) if query else "")
    status, body, content_type = await _read(settings, token, "GET", url, limit)
    if status != 200:
        raise _refused(status, body)
    return body, content_type


async def json_get(
    settings: Settings,
    token: str,
    path: str,
    query: dict[str, str],
    limit: int | None = None,
) -> object:
    """XNAT's JSON answer to a GET the backend builds from checked values, of at most `limit`
    bytes or else max_json_bytes."""
    body, content_type = await fetch(
        settings, token, path, query, limit or settings.max_json_bytes
    )
    if content_type != "application/json":
        raise HTTPException(502, NOT_JSON)
    return _loads(body)


def _loads(body: bytes):
    try:
        return json.loads(body)
    except ValueError:
        raise HTTPException(502, NOT_JSON) from None


def result_rows(data) -> list[dict]:
    """The rows of a REST listing: its ResultSet's results."""
    found = data.get("ResultSet") if isinstance(data, dict) else None
    return results(found) if isinstance(found, dict) else []


def results(found: dict) -> list[dict]:
    """A ResultSet's rows."""
    return [r for r in found.get("Result") or [] if isinstance(r, dict)]


def columns(found: dict) -> dict[str, str]:
    """The key of each column of a search's ResultSet, by the header the search gave it."""
    return {
        str(c["header"]): str(c["key"])
        for c in found.get("Columns") or []
        if isinstance(c, dict) and c.get("header") and c.get("key")
    }


def count(value) -> int:
    """A count or size from XNAT, which may come as text; 0 when it isn't one."""
    try:
        return max(0, int(str(value or "0").strip() or 0))
    except ValueError:
        return 0


def _result_set(body: bytes) -> dict:
    try:
        found = json.loads(body).get("ResultSet")
    except (ValueError, AttributeError):
        found = None
    if not isinstance(found, dict):
        raise HTTPException(502, "XNAT did not return a search result.")
    return found


async def search(
    settings: Settings, token: str, xml: str, params: dict[str, str]
) -> dict:
    """Runs an XML search (xdat:bundle) as the user and returns XNAT's ResultSet. With
    cache=true XNAT keeps the result as a saved search and answers with its ID."""
    url = "/data/search?" + urlencode({"format": "json", **params})
    status, body, _ = await _read(
        settings,
        token,
        "POST",
        url,
        settings.max_json_bytes,
        content=xml.encode(),
        headers={"content-type": "text/xml"},
    )
    if status != 200:
        raise _refused(status, body)
    return _result_set(body)


async def saved_search(
    settings: Settings,
    token: str,
    search_id: str,
    column: str | None = None,
    params: dict[str, str] | None = None,
) -> dict:
    """A page of a saved search, or with a column, its values and their counts. XNAT answers
    500 for a search it no longer has, and an empty 200 for another user's."""
    if not SEARCH_ID.fullmatch(search_id) or (
        column is not None and not SEARCH_COLUMN.fullmatch(column)
    ):
        raise HTTPException(502, "XNAT named a search Data Explorer can't read.")
    path = f"/data/search/{search_id}" + (f"/{column}" if column else "")
    url = path + "?" + urlencode({"format": "json", **(params or {})})
    status, body, _ = await _read(settings, token, "GET", url, settings.max_json_bytes)
    if status == 500 or (status == 200 and not body.strip()):
        raise Expired()
    if status != 200:
        raise _refused(status, body)
    return _result_set(body)


async def post_json(settings: Settings, token: str, path: str, body: dict):
    """POSTs JSON as the user and returns XNAT's JSON answer."""
    return _loads(await _write(settings, token, "POST", path, json=body))


async def put_fields(
    settings: Settings, token: str, path: str, fields: dict[str, str]
) -> None:
    """Sets fields on an existing XNAT item as the user, leaving its other fields as they are."""
    await _write(settings, token, "PUT", path, params=fields)


async def post(
    settings: Settings,
    token: str,
    path: str,
    body: dict | None = None,
    params: dict[str, str] | None = None,
) -> None:
    """POSTs as the user, with a JSON body or none, for an action XNAT answers with nothing to
    read. Callers build the path, body and params from checked values."""
    no_dot_segments(path)
    async with _client(settings, token, settings.timeout_seconds) as client:
        try:
            response = await client.post(path, json=body, params=params)
        except httpx.RequestError:
            raise HTTPException(503, "XNAT is not reachable right now.") from None
    if response.status_code not in (200, 201, 204):
        raise _refused(response.status_code, response.content)


async def change_member(
    settings: Settings, token: str, method: str, project: str, group: str, login: str
) -> None:
    """Puts a user in, or takes them out of, one of a project's groups as the signed-in user;
    XNAT allows it only to the project's owners. Callers pass checked values."""
    path = "/data/projects/{}/users/{}/{}".format(
        *(quote(part, safe="") for part in (project, group, login))
    )
    await _write(settings, token, method, path)


def _incoming(project: str, timestamp: str, name: str) -> str:
    return "/prearchive/projects/{}/{}/{}".format(
        *(quote(part, safe="") for part in (project, timestamp, name))
    )


async def archive(
    settings: Settings,
    token: str,
    project: str,
    timestamp: str,
    name: str,
    merge: bool,
    subject: str | None,
) -> None:
    """Archives a session waiting in XNAT's prearchive, as the signed-in user. Merging appends it
    to the archived session it conflicts with; a subject files it under that subject's label.
    XNAT archives before it answers, so this waits as long as a download may."""
    params = {"src": _incoming(project, timestamp, name)}
    if merge:
        params["overwrite"] = "append"
    if subject:
        params["dest"] = (
            f"/archive/projects/{quote(project, safe='')}/subjects/{subject}"
        )
    await _write(
        settings,
        token,
        "POST",
        "/data/services/archive",
        # XNAT answers an archive into an auto-archiving project with a redirect to the session.
        ok=(200, 201, 303),
        timeout=_slow(settings),
        params=params,
    )


async def delete_incoming(
    settings: Settings, token: str, project: str, timestamp: str, name: str
) -> None:
    await _write(
        settings, token, "DELETE", "/data" + _incoming(project, timestamp, name)
    )


async def prepare_viewer(
    settings: Settings, token: str, project: str, session: str
) -> dict:
    """Readies XNAT's viewer for a session as XNAT's own session page does: the viewer reads a
    description of the session that XNAT writes on first use, as JSON or, for sessions XNAT
    serves over DICOMweb, as DICOMweb metadata."""
    slow = _slow(settings)
    ids = f"/projects/{quote(project, safe='')}/experiments/{quote(session, safe='')}"

    async def read(path: str, **request) -> tuple[int, bytes]:
        status, body, _ = await _read(
            settings, token, "GET", path, settings.max_json_bytes, slow, **request
        )
        return status, body

    async def ensure(path: str) -> None:
        status, body = await read(path + "/exists")
        if status == 404:
            await _write(settings, token, "POST", path, timeout=slow)
        elif status not in (200, 201):
            raise _refused(status, body)

    await ensure("/xapi/viewer" + ids)
    status, described = await read(
        "/xapi/viewer" + ids, headers={"accept": "application/json"}
    )
    if status != 200:
        raise _refused(status, described)
    body = _loads(described) if described else {}
    if not isinstance(body, dict):
        raise HTTPException(502, "XNAT did not describe the session.")
    if body.get("isDicomWeb"):
        await ensure("/xapi/viewerDicomweb" + ids)
        return {"viewable": True}
    studies = body.get("studies") or []
    viewable = any(
        series.get("instances")
        for study in studies
        if isinstance(study, dict)
        for series in study.get("series") or []
        if isinstance(series, dict)
    )
    return {"viewable": viewable}


async def get(
    settings: Settings, token: str, path: str, params: dict[str, str]
) -> Response:
    query = check_request(path, params)
    image = path.startswith("/xapi/")
    limit = settings.max_image_bytes if image else settings.max_json_bytes
    body, content_type = await fetch(settings, token, path, query, limit)
    if image:
        if content_type not in IMAGE_TYPES:
            raise HTTPException(502, "XNAT did not return an image.")
        return Response(body, media_type=content_type)
    if content_type != "application/json":
        raise HTTPException(502, NOT_JSON)
    return Response(body, media_type="application/json")


async def rows(
    settings: Settings, token: str, path: str, params: dict[str, str]
) -> list[dict]:
    """The ResultSet rows of an XNAT listing."""
    data = await json_get(settings, token, path, check_request(path, params))
    return result_rows(data)


def _file_segments(path: str) -> list[str]:
    segments = path.split("/")[1:]
    if not DOWNLOAD_PATH.match(path) or any(s in ("", ".", "..") for s in segments):
        raise HTTPException(404, "This XNAT path is not available for download.")
    return segments


def _file_url(segments: list[str]) -> str:
    return "/" + "/".join(quote(s, safe=",") for s in segments)


async def download(
    settings: Settings, token: str, path: str, params: dict[str, str]
) -> StreamingResponse:
    """Streams one file, or a resource as a zip, from XNAT to the browser as an attachment."""
    segments = _file_segments(path)
    if any(k != "format" or v != "zip" for k, v in params.items()):
        raise HTTPException(400, "Only format=zip is allowed.")
    zipped = bool(params)
    url = _file_url(segments) + ("?format=zip" if zipped else "")
    if zipped:
        skip = ("scans", "resources", "files")
        parts = segments[2:3] + [s for s in segments[3:-1] if s not in skip]
        return await stream_zip(settings, token, url, "_".join(parts) + ".zip")
    return await _stream(settings, token, url, segments[-1], "application/octet-stream")


async def text(settings: Settings, token: str, path: str) -> dict:
    """One file a download could fetch, as UTF-8 text to show in the page, or a flag that it
    is over TEXT_BYTES. Reads no more of it than that."""
    url = no_dot_segments(_file_url(_file_segments(path)))
    async with _client(settings, token, settings.timeout_seconds) as client:
        try:
            async with client.stream("GET", url) as upstream:
                body = bytearray()
                async for chunk in upstream.aiter_bytes():
                    body.extend(chunk[: TEXT_BYTES + 1 - len(body)])
                    if len(body) > TEXT_BYTES:
                        break
                status = upstream.status_code
        except httpx.RequestError:
            raise HTTPException(503, UNREACHABLE) from None
    if status != 200:
        raise _refused(status, bytes(body))
    if len(body) > TEXT_BYTES:
        return {"text": "", "tooLarge": True}
    return {"text": body.decode("utf-8", "replace"), "tooLarge": False}


async def stream_zip(
    settings: Settings, token: str, url: str, name: str
) -> StreamingResponse:
    return await _stream(settings, token, url, name, "application/zip")


async def _stream(
    settings: Settings, token: str, url: str, name: str, media_type: str
) -> StreamingResponse:
    no_dot_segments(url)
    client = _client(settings, token, _slow(settings))
    try:
        upstream = await client.send(client.build_request("GET", url), stream=True)
    except httpx.RequestError:
        await client.aclose()
        raise HTTPException(503, UNREACHABLE) from None
    if upstream.status_code != 200:
        body = bytearray()
        async for chunk in upstream.aiter_bytes():
            body.extend(chunk)
            if len(body) > 4096:
                break
        await upstream.aclose()
        await client.aclose()
        raise _refused(upstream.status_code, bytes(body))

    headers = {
        "Content-Disposition": f"attachment; filename*=UTF-8''{quote(_FILENAME.sub('_', name))}",
        "Content-Security-Policy": "sandbox",
    }
    if (
        "content-length" in upstream.headers
        and "content-encoding" not in upstream.headers
    ):
        headers["Content-Length"] = upstream.headers["content-length"]

    async def stream():
        try:
            async for chunk in spool.relay(
                upstream.aiter_bytes(),
                settings.download_buffer_bytes,
                budget=spool.shared(settings.download_spool_bytes),
            ):
                yield chunk
        finally:
            await upstream.aclose()
            await client.aclose()

    return StreamingResponse(stream(), media_type=media_type, headers=headers)
