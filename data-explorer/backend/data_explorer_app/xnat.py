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

_SEG = r"[A-Za-z0-9_\-][A-Za-z0-9_.\-]{0,127}"
# Scan IDs and resource labels are free text in XNAT, so they may hold spaces and commas too.
_LABEL = r"[A-Za-z0-9_\-][A-Za-z0-9_.,\- ]{0,127}"
ALLOWED_PATHS = [
    re.compile(p)
    for p in (
        r"^/data/projects$",
        rf"^/data/projects/{_SEG}/(subjects|users)$",
        r"^/data/experiments$",
        rf"^/data/experiments/{_SEG}/(scans|assessors|resources|files)$",
        rf"^/data/experiments/{_SEG}/scans/{_LABEL}/resources$",
        r"^/data/prearchive/projects$",
        rf"^/data/prearchive/projects/{_SEG}/{_SEG}/{_SEG}/logs$",
        r"^/data/services/dicomdump$",
        rf"^/xapi/experiments/{_SEG}/scan/{_LABEL}/(thumbnail|snapshot)(/[1-9]X[1-9])?$",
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
# Find's scan-type words, as a wildcard match XNAT runs on its experiment listing.
SCAN_TYPE_FILTER = "xnat:imageSessionData/scans/scan/type"
_SCAN_TYPE_VALUE = re.compile(r"^\*[a-z0-9][a-z0-9 ._/+-]{0,39}\*$")
DOWNLOAD_PATH = re.compile(
    rf"^/data/experiments/{_SEG}(/scans/[^/]{{1,512}}|/(assessors|reconstructions)/{_SEG}(/(in|out))?)?"
    rf"/resources/{_LABEL}/files(/.+)?$"
)
DICOM_DUMP = "/data/services/dicomdump"
_ID = r"[A-Za-z0-9_\-][A-Za-z0-9_.\-]{0,127}"
DICOM_DUMP_SRC = re.compile(rf"^/archive/projects/{_ID}/experiments/{_ID}/scans/{_ID}$")
_FILENAME = re.compile(r"[^A-Za-z0-9._-]+")
_PARAM_VALUE = re.compile(r"^[A-Za-z0-9_:,./\-]{0,1024}$")
IMAGE_TYPES = {"image/gif", "image/png", "image/jpeg"}
TEXT_BYTES = 1024 * 1024
# From the openid plugin's error page, which has no structured field for it.
NO_ACCOUNT = "no xnat account is mapped"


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


class TooLarge(HTTPException):
    def __init__(self):
        super().__init__(502, "The XNAT response is too large.")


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
        pattern = _SCAN_TYPE_VALUE if key == SCAN_TYPE_FILTER else _PARAM_VALUE
        if (key not in ALLOWED_PARAMS and key != SCAN_TYPE_FILTER) or not pattern.match(
            value
        ):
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


async def fetch(
    settings: Settings, token: str, path: str, query: dict[str, str], limit: int
) -> tuple[bytes, str]:
    """GETs a checked path as the user. Returns the body and its content type, or raises the
    HTTP error the browser should see."""
    url = no_dot_segments(path) + ("?" + urlencode(query) if query else "")
    async with _client(settings, token, settings.timeout_seconds) as client:
        try:
            async with client.stream("GET", url) as upstream:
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
            raise HTTPException(503, "XNAT is not reachable right now.") from None
    if status != 200:
        raise _refused(status, bytes(body))
    return bytes(body), content_type


async def post_json(settings: Settings, token: str, path: str, body: dict):
    """POSTs JSON as the user and returns XNAT's JSON answer. Callers build the path from
    checked values; nothing here takes a path from the browser."""
    no_dot_segments(path)
    async with _client(settings, token, settings.timeout_seconds) as client:
        try:
            response = await client.post(path, json=body)
        except httpx.RequestError:
            raise HTTPException(503, "XNAT is not reachable right now.") from None
    if response.status_code not in (200, 201):
        raise _refused(response.status_code, response.content)
    try:
        return response.json()
    except ValueError:
        raise HTTPException(502, "XNAT did not return JSON.") from None


async def put_fields(
    settings: Settings, token: str, path: str, fields: dict[str, str]
) -> None:
    """Sets fields on an existing XNAT item as the user, leaving its other fields as they are.
    Callers build the path and fields from checked values."""
    no_dot_segments(path)
    async with _client(settings, token, settings.timeout_seconds) as client:
        try:
            response = await client.put(path, params=fields)
        except httpx.RequestError:
            raise HTTPException(503, "XNAT is not reachable right now.") from None
    if response.status_code not in (200, 201):
        raise _refused(response.status_code, response.content)


async def change_member(
    settings: Settings, token: str, method: str, project: str, group: str, login: str
) -> None:
    """Puts a user in, or takes them out of, one of a project's groups as the signed-in user;
    XNAT allows it only to the project's owners. Callers pass checked values."""
    path = "/data/projects/{}/users/{}/{}".format(
        *(quote(part, safe="") for part in (project, group, login))
    )
    await _send(settings, token, method, path)


async def _send(
    settings: Settings,
    token: str,
    method: str,
    path: str,
    params: dict[str, str] | None = None,
    timeout: httpx.Timeout | float | None = None,
) -> None:
    no_dot_segments(path)
    async with _client(settings, token, timeout or settings.timeout_seconds) as client:
        try:
            response = await client.request(method, path, params=params)
        except httpx.RequestError:
            raise HTTPException(503, "XNAT is not reachable right now.") from None
    # XNAT answers an archive into an auto-archiving project with a redirect to the session.
    if response.status_code not in (200, 201, 303):
        if response.status_code == 409:
            raise HTTPException(
                409, "XNAT would not do this as the session is. Its log says why."
            )
        raise _refused(response.status_code, response.content)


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
    timeout = httpx.Timeout(
        settings.timeout_seconds, read=settings.download_read_timeout
    )
    await _send(settings, token, "POST", "/data/services/archive", params, timeout)


async def delete_incoming(
    settings: Settings, token: str, project: str, timestamp: str, name: str
) -> None:
    await _send(
        settings, token, "DELETE", "/data" + _incoming(project, timestamp, name)
    )


async def prepare_viewer(
    settings: Settings, token: str, project: str, session: str
) -> dict:
    """Readies XNAT's viewer for a session as XNAT's own session page does: the viewer reads a
    description of the session that XNAT writes on first use, as JSON or, for sessions XNAT
    serves over DICOMweb, as DICOMweb metadata."""
    timeout = httpx.Timeout(
        settings.timeout_seconds, read=settings.download_read_timeout
    )
    ids = no_dot_segments(
        f"/projects/{quote(project, safe='')}/experiments/{quote(session, safe='')}"
    )
    async with _client(settings, token, timeout) as client:

        async def ensure(path: str) -> None:
            exists = await client.get(path + "/exists")
            if exists.status_code == 404:
                exists = await client.post(path)
            if exists.status_code not in (200, 201):
                raise _refused(exists.status_code, exists.content)

        try:
            await ensure("/xapi/viewer" + ids)
            described = await client.get(
                "/xapi/viewer" + ids, headers={"accept": "application/json"}
            )
            if described.status_code != 200:
                raise _refused(described.status_code, described.content)
            if len(described.content) > settings.max_json_bytes:
                raise HTTPException(502, "The XNAT response is too large.")
            body = described.json() if described.content else {}
            if not isinstance(body, dict):
                raise HTTPException(502, "XNAT did not describe the session.")
            if body.get("isDicomWeb"):
                await ensure("/xapi/viewerDicomweb" + ids)
                return {"viewable": True}
        except httpx.RequestError:
            raise HTTPException(503, "XNAT is not reachable right now.") from None
        except ValueError:
            raise HTTPException(502, "XNAT did not return JSON.") from None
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
        raise HTTPException(502, "XNAT did not return JSON.")
    return Response(body, media_type="application/json")


async def rows(
    settings: Settings, token: str, path: str, params: dict[str, str]
) -> list[dict]:
    """The ResultSet rows of an XNAT listing."""
    body, content_type = await fetch(
        settings, token, path, check_request(path, params), settings.max_json_bytes
    )
    if content_type != "application/json":
        raise HTTPException(502, "XNAT did not return JSON.")
    data = json.loads(body)
    result = (
        data.get("ResultSet", {}).get("Result", []) if isinstance(data, dict) else []
    )
    return [r for r in result if isinstance(r, dict)]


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
            raise HTTPException(503, "XNAT is not reachable right now.") from None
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
    client = _client(
        settings,
        token,
        httpx.Timeout(settings.timeout_seconds, read=settings.download_read_timeout),
    )
    try:
        upstream = await client.send(client.build_request("GET", url), stream=True)
    except httpx.RequestError:
        await client.aclose()
        raise HTTPException(503, "XNAT is not reachable right now.") from None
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
