import logging
import re
import secrets
from contextlib import asynccontextmanager
from urllib.parse import quote, urlsplit

from fastapi import (
    BackgroundTasks,
    Body,
    FastAPI,
    HTTPException,
    Query,
    Request,
    Response,
)
from fastapi.responses import JSONResponse, PlainTextResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from starlette.concurrency import run_in_threadpool
from starlette.exceptions import HTTPException as StarletteHTTPException
from starlette.middleware.gzip import DEFAULT_EXCLUDED_CONTENT_TYPES, GZipMiddleware

from . import downloads, index, llm, members, notices, process, report, worklists, xnat
from .auth import CurrentUser, TokenVerifier, session_cookie
from .oidc import (
    LOGIN_COOKIE,
    LOGIN_MAX_AGE,
    SESSION_COOKIE,
    SIGN_IN_AGAIN,
    SIGN_IN_STATUS,
    Cookies,
    OidcClient,
    SessionEnded,
    login_cookie_name,
    safe_return_path,
)
from .settings import Settings

PUBLIC_PREFIXES = ("/auth/", "/healthz", "/readyz", "/api/")
# Writes are same-origin JSON requests (or bodiless DELETEs), which a cross-site form or image
# cannot send, from a signed-in session, with a body of at most MAX_BODY_BYTES.
MAX_BODY_BYTES = 1024 * 1024
LAUNCH_PATH = "/api/process/launch"
LISTS_PATH = "/api/worklists"
PREPARE_PATH = "/api/archive/prepare"
DOWNLOADS_PATH = "/api/downloads"
SIZE_PATH = "/api/archive/size"
VIEWER_PATH = "/api/viewer"
SCANS_PATH = "/api/scans"
PROJECTS_PATH = "/api/projects"
INCOMING_PATH = "/api/incoming"
TIMESTAMP = re.compile(r"^[0-9_]{1,40}$")
FOLDER = re.compile(r"^[A-Za-z0-9_\-][A-Za-z0-9_.\-]{0,127}$")
SUBJECT = re.compile(r"^[A-Za-z0-9_\-]{1,64}$")
# What /auth/login issues as the state: secrets.token_urlsafe(32).
STATE = re.compile(r"^[A-Za-z0-9_\-]{43}$")
# Sign-ins a browser may have under way at once, one per tab or frame.
LOGIN_PENDING = 4
QUALITIES = ("usable", "questionable", "unusable")
SCAN_XSI = re.compile(r"^[a-z]+:[A-Za-z0-9]+ScanData$")
STRICT_TRANSPORT_SECURITY = "max-age=31536000"
INDEX_AGE = "X-Index-Age"

log = logging.getLogger(__name__)


def content_security_policy(settings: Settings) -> str:
    # XNAT's viewer frame signs in to XNAT through Keycloak, which sends it straight back while
    # the user's Keycloak session lasts, so the frame may load both.
    frames = dict.fromkeys(
        f"{u.scheme}://{u.netloc}"
        for u in map(urlsplit, (settings.xnat_url, settings.oidc_issuer))
    )
    return (
        "default-src 'self'; img-src 'self' data: blob:; "
        "style-src 'self' https://fonts.googleapis.com; font-src https://fonts.gstatic.com; "
        f"frame-src {' '.join(frames)}; "
        "object-src 'none'; base-uri 'none'; form-action 'self'; "
        f"frame-ancestors {settings.frame_ancestors}"
    )


class SpaFiles(StaticFiles):
    """The built frontend. Bundles under assets/ are named by content hash, so they never change;
    the page itself is checked on every load so a new release takes effect at once."""

    async def get_response(self, path: str, scope):
        try:
            response = await super().get_response(path, scope)
        except StarletteHTTPException as exc:
            accept = dict(scope.get("headers") or []).get(b"accept", b"")
            page = "." not in path.rsplit("/", 1)[-1] or b"text/html" in accept
            if exc.status_code == 404 and page and not path.startswith("assets/"):
                response = await super().get_response("index.html", scope)
            else:
                raise
        immutable = path.startswith("assets/") and response.status_code == 200
        response.headers["Cache-Control"] = (
            "public, max-age=31536000, immutable" if immutable else "no-cache"
        )
        return response


def index_response(request: Request, copy: index.Copy, age: float) -> Response:
    """The copy's JSON, gzipped when the browser takes gzip, with its age in seconds."""
    headers = {INDEX_AGE: str(round(age)), "Vary": "Accept-Encoding"}
    if "gzip" in request.headers.get("accept-encoding", ""):
        headers["Content-Encoding"] = "gzip"
        return Response(copy.gzipped, media_type="application/json", headers=headers)
    return Response(copy.body, media_type="application/json", headers=headers)


def writable(request: Request, app_origin: str) -> bool:
    path, method = request.url.path, request.method
    if path in (LAUNCH_PATH, PREPARE_PATH, DOWNLOADS_PATH, SIZE_PATH):
        allowed = method == "POST"
    elif path.startswith(DOWNLOADS_PATH + "/"):
        allowed = method == "PATCH"
    elif path.startswith(VIEWER_PATH + "/"):
        allowed = method == "POST"
    elif path.startswith(SCANS_PATH + "/") and path.endswith("/quality"):
        allowed = method == "PUT"
    elif path == LISTS_PATH or path.startswith(LISTS_PATH + "/"):
        allowed = method in ("POST", "PUT", "PATCH", "DELETE")
    elif path.startswith(PROJECTS_PATH + "/"):
        allowed = method in ("POST", "PUT", "DELETE")
    elif path.startswith(INCOMING_PATH + "/"):
        allowed = method in ("POST", "DELETE")
    else:
        return False
    return (
        allowed
        and request.headers.get("origin") == app_origin
        and (
            method == "DELETE"
            or request.headers.get("content-type", "").startswith("application/json")
        )
    )


@asynccontextmanager
async def lifespan(app: FastAPI):
    if app.state.lists:
        await app.state.lists.open()
    try:
        yield
    finally:
        if app.state.lists:
            await app.state.lists.close()


def create_app(settings: Settings | None = None) -> FastAPI:
    app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None, lifespan=lifespan)
    logging.basicConfig(
        level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s"
    )
    app.add_middleware(
        GZipMiddleware,
        minimum_size=1024,
        compresslevel=6,
        exclude_content_types=(
            *DEFAULT_EXCLUDED_CONTENT_TYPES,
            "application/octet-stream",
            "application/zip",
        ),
    )
    app.state.settings = settings or Settings()
    app.state.index_cache = index.Cache(max_bytes=app.state.settings.max_json_bytes)
    app.state.verifier = TokenVerifier(app.state.settings)
    secret = app.state.settings.session_secret
    app.state.cookies = Cookies(
        secret.get_secret_value().encode() if secret else secrets.token_bytes(32)
    )
    app.state.oidc = OidcClient(app.state.settings, app.state.verifier.jwks)
    database = app.state.settings.database_url
    app.state.lists = worklists.Store(database.get_secret_value()) if database else None
    csp = content_security_policy(app.state.settings)
    app_origin = app.state.settings.app_url.rstrip("/")

    def signed_in(request: Request) -> bool:
        session = app.state.cookies.open(
            request.cookies.get(SESSION_COOKIE), app.state.settings.session_max_age
        )
        return bool(session and session.get("rt"))

    @app.middleware("http")
    async def headers(request: Request, call_next):
        path = request.url.path
        if request.method not in ("GET", "HEAD") and path.startswith("/api/"):
            if not writable(request, app_origin):
                return PlainTextResponse("Read-only.", status_code=405)
            if not signed_in(request):
                return JSONResponse(
                    {"detail": SIGN_IN_AGAIN}, status_code=SIGN_IN_STATUS
                )
            length = request.headers.get("content-length", "")
            if request.method != "DELETE" and not (
                length.isdigit() and int(length) <= MAX_BODY_BYTES
            ):
                return PlainTextResponse("Request too large.", status_code=413)
        if (
            request.method == "GET"
            and not path.startswith(PUBLIC_PREFIXES)
            and "." not in path.rsplit("/", 1)[-1]
            and "text/html" in request.headers.get("accept", "")
            and not signed_in(request)
        ):
            target = path + (f"?{request.url.query}" if request.url.query else "")
            response = RedirectResponse(
                f"/auth/login?rd={quote(target, safe='/')}", 302
            )
        else:
            response = await call_next(request)
        if path.startswith("/api/"):
            response.headers["Cache-Control"] = "no-store"
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["Referrer-Policy"] = "no-referrer"
        response.headers.setdefault("Content-Security-Policy", csp)
        response.headers["Strict-Transport-Security"] = STRICT_TRANSPORT_SECURITY
        return response

    @app.get("/healthz")
    @app.get("/readyz")
    def health():
        return {"status": "ok"}

    def login_cookie(response: Response, state: str, value: str | None) -> None:
        secure = app.state.settings.cookies_secure
        name = login_cookie_name(state)
        if value is None:
            response.delete_cookie(name, path="/auth/", secure=secure, httponly=True)
        else:
            response.set_cookie(
                name,
                value,
                max_age=LOGIN_MAX_AGE,
                path="/auth/",
                secure=secure,
                httponly=True,
                samesite="lax",
            )

    @app.get("/auth/login", include_in_schema=False)
    def login(request: Request, rd: str | None = None):
        if not app.state.settings.client_secret:
            raise HTTPException(503, "Sign-in is not configured.")
        state, nonce, verifier = (secrets.token_urlsafe(32) for _ in range(3))
        response = RedirectResponse(
            app.state.oidc.login_url(state=state, nonce=nonce, verifier=verifier), 302
        )
        pending = {
            "state": state,
            "nonce": nonce,
            "verifier": verifier,
            "rd": safe_return_path(rd),
        }
        login_cookie(response, state, app.state.cookies.seal(pending))
        under_way = sorted(
            (n for n in request.cookies if n.startswith(LOGIN_COOKIE + "_")),
            key=lambda n: app.state.cookies.sealed_at(request.cookies[n]),
        )
        for name in under_way[: max(0, len(under_way) - (LOGIN_PENDING - 1))]:
            response.delete_cookie(
                name,
                path="/auth/",
                secure=app.state.settings.cookies_secure,
                httponly=True,
            )
        return response

    @app.get("/auth/callback", include_in_schema=False)
    async def callback(
        request: Request,
        code: str | None = None,
        state: str | None = None,
        error: str | None = None,
    ):
        state = state if state and STATE.fullmatch(state) else ""
        pending = app.state.cookies.open(
            request.cookies.get(login_cookie_name(state)) if state else None,
            LOGIN_MAX_AGE,
        )

        def failed() -> Response:
            response = PlainTextResponse(
                "Sign-in could not be completed. Reload Data Explorer and try again.",
                400,
            )
            if state:
                login_cookie(response, state, None)
            return response

        if (
            error
            or not pending
            or not code
            or not secrets.compare_digest(
                state.encode(), str(pending.get("state", "")).encode()
            )
        ):
            return failed()
        try:
            tokens = await app.state.oidc.exchange(code, str(pending["verifier"]))
        except SessionEnded:
            return failed()
        refresh_token, id_token = tokens.get("refresh_token"), tokens.get("id_token")
        if (
            not isinstance(refresh_token, str)
            or not refresh_token
            or not isinstance(id_token, str)
        ):
            raise HTTPException(502, "Sign-in is temporarily unavailable.")
        claims = await run_in_threadpool(
            app.state.oidc.validate_id_token, id_token, str(pending["nonce"])
        )
        app.state.oidc.remember(refresh_token, tokens)
        response = RedirectResponse(safe_return_path(str(pending.get("rd"))), 303)
        session = {"rt": refresh_token, "name": str(claims.get("name") or "")[:200]}
        session_cookie(response, app.state.settings, app.state.cookies.seal(session))
        login_cookie(response, state, None)
        return response

    def display_name(request: Request, user) -> str:
        session = app.state.cookies.open(
            request.cookies.get(SESSION_COOKIE), app.state.settings.session_max_age
        )
        return (session or {}).get("name") or user.username

    @app.get("/api/me")
    async def me(request: Request, user: CurrentUser):
        settings = app.state.settings
        name = display_name(request, user)
        if app.state.lists:
            try:
                await worklists.guarded(app.state.lists.seen(user.username, name))
            except HTTPException:
                log.warning(
                    "Could not record %s in the people directory.", user.username
                )
        return {
            "username": user.username,
            "name": name,
            "sharedWorklists": bool(app.state.lists),
            "site": settings.site_name,
            "xnatUrl": settings.xnat_url,
            "launchpadUrl": settings.launchpad_url,
            "canLaunch": settings.allow_launch,
            "showDownloads": settings.show_downloads,
            "reports": bool(settings.trino_host),
            "mergeInactiveSubjects": settings.merge_inactive_subjects,
        }

    @app.get("/api/xnat/{path:path}")
    async def xnat_get(path: str, request: Request, user: CurrentUser):
        return await xnat.get(
            app.state.settings, user.token, "/" + path, dict(request.query_params)
        )

    async def archive_index(user) -> dict[str, tuple]:
        found = await cached(user, "sessions")
        f = found["fields"]
        at = [f.index(k) for k in ("project", "subjectLabel", "label", "id")]
        return {r[at[3]]: tuple(str(r[i] or "") for i in at) for r in found["rows"]}

    @app.post(PREPARE_PATH)
    async def prepare_archive(user: CurrentUser, body: dict = Body()):
        index = await archive_index(user)
        plan = downloads.check(body, index)
        found = await downloads.prepare(app.state.settings, user.token, plan, index)
        if app.state.lists:
            try:
                await worklists.guarded(
                    worklists.record_download(
                        app.state.lists,
                        user.username,
                        "part" if body.get("part") else "zip",
                        plan,
                        found["id"],
                        found["size"],
                    )
                )
            except HTTPException:
                log.warning("Could not log a download for %s.", user.username)
        return found

    # The exact size of what a download would hold, from XNAT's catalog, for selections too large
    # to list file by file in the dialog. Not logged: nothing is downloaded.
    @app.post(SIZE_PATH)
    async def archive_size(user: CurrentUser, body: dict = Body()):
        index = await archive_index(user)
        found = await downloads.prepare(
            app.state.settings, user.token, downloads.check(body, index), index
        )
        return {"size": found["size"]}

    @app.get(DOWNLOADS_PATH)
    async def list_downloads(user: CurrentUser):
        return {
            "downloads": await worklists.guarded(
                worklists.list_downloads(lists(), user.username)
            )
        }

    @app.patch(DOWNLOADS_PATH + "/{download_id}")
    async def update_download(download_id: str, user: CurrentUser, body: dict = Body()):
        await worklists.guarded(
            worklists.update_download(lists(), user.username, download_id, body)
        )
        return {"ok": True}

    @app.post(DOWNLOADS_PATH)
    async def create_download(user: CurrentUser, body: dict = Body()):
        store = lists()
        plan = downloads.check(body, await archive_index(user))
        mode = "parts" if body.get("mode") == "parts" else "folder"
        did = await worklists.guarded(
            worklists.record_download(
                store, user.username, mode, plan, download_id=body.get("id")
            )
        )
        return {"id": did}

    @app.get(DOWNLOADS_PATH + "/{download_id}")
    async def get_download(download_id: str, user: CurrentUser):
        return await worklists.guarded(
            worklists.get_download(lists(), user.username, download_id)
        )

    @app.post(VIEWER_PATH + "/{session_id}")
    async def prepare_viewer(session_id: str, user: CurrentUser):
        found = (await archive_index(user)).get(session_id)
        if not found:
            raise HTTPException(404, "This session is not in your XNAT projects.")
        return await xnat.prepare_viewer(
            app.state.settings, user.token, found[0], session_id
        )

    # The one field the app writes on a scan, as the signed-in user: XNAT decides who may.
    @app.put(SCANS_PATH + "/{session_id}/{scan_id}/quality")
    async def set_scan_quality(
        session_id: str, scan_id: str, user: CurrentUser, body: dict = Body()
    ):
        quality = body.get("quality")
        if quality not in QUALITIES:
            raise HTTPException(400, "Quality is usable, questionable or unusable.")
        if session_id not in await archive_index(user):
            raise HTTPException(404, "This session is not in your XNAT projects.")
        settings = app.state.settings
        scans = await xnat.rows(
            settings, user.token, f"/data/experiments/{session_id}/scans", {}
        )
        xsi = next(
            (str(s.get("xsiType") or "") for s in scans if s.get("ID") == scan_id), None
        )
        if xsi is None:
            raise HTTPException(404, "This scan is not in the session.")
        if not SCAN_XSI.match(xsi):
            raise HTTPException(502, "XNAT did not say what kind of scan this is.")
        await xnat.put_fields(
            settings,
            user.token,
            f"/data/experiments/{session_id}/scans/{quote(scan_id, safe='')}",
            {"xsiType": xsi, f"{xsi}/quality": quality},
        )
        return {"quality": quality}

    @app.get("/api/archive/{catalog_id}")
    async def download_archive(
        catalog_id: str,
        user: CurrentUser,
        name: str = Query("data-explorer.zip", max_length=120),
    ):
        return await downloads.archive(app.state.settings, user.token, catalog_id, name)

    @app.get("/api/download/{path:path}")
    async def download(path: str, request: Request, user: CurrentUser):
        return await xnat.download(
            app.state.settings, user.token, "/" + path, dict(request.query_params)
        )

    @app.get("/api/text/{path:path}")
    async def text(path: str, user: CurrentUser):
        return await xnat.text(app.state.settings, user.token, "/" + path)

    def built(user, kind: str):
        return (user.username, kind), lambda: index.built(
            app.state.settings, user.token, kind
        )

    async def cached(user, kind: str):
        return (await app.state.index_cache.get(*built(user, kind))).data

    def aged(user, kind: str, fresh: bool = False):
        key, build = built(user, kind)
        if fresh:
            app.state.index_cache.renew(key)
        return app.state.index_cache.aged(key, build)

    @app.get(PROJECTS_PATH)
    async def projects(request: Request, user: CurrentUser, fresh: bool = False):
        copy, age = await aged(user, "projects", fresh)
        if app.state.lists:
            try:
                await worklists.guarded(app.state.lists.xnat_seen(user.username))
            except HTTPException:
                log.warning(
                    "Could not record that %s has an XNAT account.", user.username
                )
        return index_response(request, copy, age)

    async def role_in(user, project: str) -> str:
        found = next(
            (p for p in await cached(user, "projects") if p["id"] == project), None
        )
        if not found:
            raise HTTPException(404, "Not found in XNAT.")
        return found["role"]

    async def set_role(user, project: str, login: str, role: str) -> None:
        settings = app.state.settings
        current = await members.roles(settings, user.token, project)
        if login not in current and not (
            app.state.lists
            and await worklists.guarded(app.state.lists.knows_xnat(login))
        ):
            raise HTTPException(
                409,
                "This person has no XNAT account yet. Ask them to open Data Explorer once.",
            )
        await members.set_role(settings, user.token, project, login, role, current)
        access_changed(user.username, login)

    def access_changed(owner: str, login: str) -> None:
        app.state.index_cache.drop((owner, "projects"))
        app.state.index_cache.drop((login, "projects"))
        app.state.index_cache.drop((login, "sessions"))

    @app.put(PROJECTS_PATH + "/{project}/members/{login}")
    async def set_member(
        project: str, login: str, user: CurrentUser, body: dict = Body()
    ):
        members.check(project, login, body.get("role"))
        await set_role(user, project, login, body["role"])
        return {"role": body["role"]}

    @app.delete(PROJECTS_PATH + "/{project}/members/{login}")
    async def remove_member(project: str, login: str, user: CurrentUser):
        members.check(project, login)
        settings = app.state.settings
        current = await members.roles(settings, user.token, project)
        await members.remove(settings, user.token, project, login, current)
        access_changed(user.username, login)
        return {"removed": login}

    # Requests to join a protected project wait here: XNAT has no API for asking. Owners see
    # them all; anyone else sees only their own.
    @app.get(PROJECTS_PATH + "/{project}/access")
    async def access_requests(project: str, user: CurrentUser):
        members.check(project)
        if not app.state.lists:
            return {"requests": []}
        mine = None if await role_in(user, project) == "owner" else user.username
        found = await worklists.guarded(app.state.lists.access_requests(project, mine))
        return {"requests": found}

    @app.post(PROJECTS_PATH + "/{project}/access")
    async def ask_access(
        project: str,
        request: Request,
        user: CurrentUser,
        background: BackgroundTasks,
        body: dict = Body(),
    ):
        members.check(project)
        if await role_in(user, project) != "none":
            raise HTTPException(409, "You can already open this project.")
        role = body.get("role") or "collaborator"
        await worklists.guarded(
            requests_store().ask_access(
                project, user.username, role, body.get("note") or ""
            )
        )
        background.add_task(
            notices.access_requested,
            app.state.settings,
            app.state.oidc,
            user.token,
            project,
            user.username,
            display_name(request, user),
            role,
        )
        return {"asked": role}

    def requests_store() -> worklists.Store:
        if not app.state.lists:
            raise HTTPException(
                404, "Access requests are not set up here. Ask an owner directly."
            )
        return app.state.lists

    @app.post(PROJECTS_PATH + "/{project}/access/{login}")
    async def answer_access(
        project: str,
        login: str,
        user: CurrentUser,
        background: BackgroundTasks,
        body: dict = Body(),
    ):
        members.check(project, login)
        if await role_in(user, project) != "owner":
            raise HTTPException(
                403, "Only an owner of this project can answer requests."
            )
        store = requests_store()
        asked = await worklists.guarded(store.access_requests(project, login))
        if not asked:
            raise HTTPException(404, "This request was already answered.")
        approve = body.get("approve")
        role = None
        if approve is True:
            role = body.get("role") or asked[0]["role"]
            members.check(project, login, role)
            await set_role(user, project, login, role)
        elif approve is not False:
            raise HTTPException(400, "Approve or decline the request.")
        await worklists.guarded(store.drop_request(project, login))
        background.add_task(
            notices.access_answered,
            app.state.settings,
            app.state.oidc,
            project,
            login,
            role,
        )
        return {"approved": approve}

    # A session waiting in XNAT's prearchive, archived or deleted as the signed-in user: XNAT
    # decides who may.
    def incoming(project: str, timestamp: str, name: str) -> None:
        members.check(project)
        if not TIMESTAMP.match(timestamp) or not FOLDER.match(name):
            raise HTTPException(404, "This session is not waiting in XNAT.")

    @app.post(INCOMING_PATH + "/{project}/{timestamp}/{name}/archive")
    async def archive_incoming(
        project: str, timestamp: str, name: str, user: CurrentUser, body: dict = Body()
    ):
        incoming(project, timestamp, name)
        subject = body.get("subject") or None
        if subject is not None and (
            not isinstance(subject, str) or not SUBJECT.match(subject)
        ):
            raise HTTPException(400, "A subject label is letters, digits, - and _.")
        merge = body.get("merge") is True
        await xnat.archive(
            app.state.settings, user.token, project, timestamp, name, merge, subject
        )
        app.state.index_cache.drop((user.username, "sessions"))
        return {"archived": name}

    @app.delete(INCOMING_PATH + "/{project}/{timestamp}/{name}")
    async def delete_incoming(
        project: str, timestamp: str, name: str, user: CurrentUser
    ):
        incoming(project, timestamp, name)
        await xnat.delete_incoming(
            app.state.settings, user.token, project, timestamp, name
        )
        return {"deleted": name}

    @app.get("/api/sessions")
    async def sessions(request: Request, user: CurrentUser, fresh: bool = False):
        return index_response(request, *await aged(user, "sessions", fresh))

    @app.get("/api/find/interpret")
    async def interpret(
        user: CurrentUser, q: str = Query(min_length=2, max_length=500)
    ):
        vocab = llm.vocabulary(
            await cached(user, "projects"), await cached(user, "sessions")
        )
        return await llm.interpret(app.state.settings, q, vocab)

    @app.get("/api/find/scans")
    async def find_scans(user: CurrentUser, term: list[str] = Query()):
        found = await index.scan_matches(app.state.settings, user.token, term)
        return {"sessions": sorted(found)}

    # The report of one of the user's own sessions, by its accession number in their index.
    @app.get("/api/report")
    async def session_report(user: CurrentUser, session: str = Query(max_length=128)):
        found = await cached(user, "sessions")
        at = {k: found["fields"].index(k) for k in ("id", "accession", "date")}
        row = next((r for r in found["rows"] if r[at["id"]] == session), None)
        if row is None:
            raise HTTPException(404, "This session is not in your XNAT projects.")
        accession = str(row[at["accession"]] or "")
        if not accession:
            return {"report": None}
        date = str(row[at["date"]] or "")
        year = int(date[:4]) if date[:4].isdigit() else None
        token = await trino_token(user)
        return {
            "report": await run_in_threadpool(
                report.lookup, app.state.settings, token, accession, year
            )
        }

    async def trino_token(user) -> str:
        if not app.state.settings.trino_host:
            raise HTTPException(404, report.NOT_SET_UP)
        return await app.state.oidc.exchange_for(
            user.app_token, report.SCOPE, report.REFUSED
        )

    @app.get("/api/process/commands")
    async def process_commands(
        user: CurrentUser, project: str, xsiType: str
    ):  # noqa: N803
        found = await process.commands(app.state.settings, user.token, project, xsiType)
        return {"commands": found}

    @app.get("/api/process/runs")
    async def process_runs(user: CurrentUser, project: str):
        return {
            "runs": await process.runs(
                app.state.settings, user.token, project, user.username
            )
        }

    @app.post(LAUNCH_PATH)
    async def process_launch(
        user: CurrentUser,
        wrapper_id: int = Body(alias="wrapperId"),
        root: str = Body(),
        sessions: list[str] = Body(max_length=process.MAX_LAUNCH),
    ):
        return await process.launch(
            app.state.settings,
            user.token,
            wrapper_id,
            root,
            sessions,
            await project_of(user),
        )

    def lists() -> worklists.Store:
        if not app.state.lists:
            raise HTTPException(404, "Shared worklists are not set up here.")
        return app.state.lists

    async def project_of(user) -> dict[str, str]:
        found = await cached(user, "sessions")
        fields = found["fields"]
        at_id, at_project = fields.index("id"), fields.index("project")
        return {r[at_id]: r[at_project] for r in found["rows"]}

    async def visible(user) -> set[str]:
        return set(await project_of(user))

    @app.get("/api/people")
    async def people(user: CurrentUser, q: str = Query(min_length=1, max_length=100)):
        return {"people": await worklists.guarded(lists().people(q))}

    @app.get(LISTS_PATH)
    async def list_worklists(user: CurrentUser):
        return {"worklists": await worklists.guarded(lists().summaries(user.username))}

    @app.post(LISTS_PATH)
    async def create_worklist(user: CurrentUser, body: dict = Body()):
        store = lists()
        wid = await worklists.guarded(
            store.create(user.username, body, await project_of(user))
        )
        return {"id": wid}

    @app.post(LISTS_PATH + "/{wid}/items")
    async def add_items(
        wid: str, user: CurrentUser, sessions: list[str] = Body(embed=True)
    ):
        store = lists()
        n = await worklists.guarded(
            store.add_items(user.username, wid, sessions, await project_of(user))
        )
        return {"added": n}

    @app.get(LISTS_PATH + "/{wid}")
    async def get_worklist(wid: str, user: CurrentUser):
        store = lists()
        return await worklists.guarded(
            store.detail(user.username, wid, await visible(user))
        )

    @app.patch(LISTS_PATH + "/{wid}")
    async def update_worklist(wid: str, user: CurrentUser, body: dict = Body()):
        if "launched" in body and not app.state.settings.allow_launch:
            raise HTTPException(403, "Launching is off on this site.")
        await worklists.guarded(lists().update(user.username, wid, body))
        return {"ok": True}

    @app.delete(LISTS_PATH + "/{wid}")
    async def delete_worklist(wid: str, user: CurrentUser):
        await worklists.guarded(lists().delete(user.username, wid))
        return {"ok": True}

    @app.put(LISTS_PATH + "/{wid}/members/{who}")
    async def share_worklist(
        wid: str, who: str, user: CurrentUser, role: str = Body(embed=True)
    ):
        await worklists.guarded(lists().share(user.username, wid, who, role))
        return {"ok": True}

    @app.delete(LISTS_PATH + "/{wid}/members/{who}")
    async def unshare_worklist(wid: str, who: str, user: CurrentUser):
        await worklists.guarded(lists().unshare(user.username, wid, who))
        return {"ok": True}

    @app.post(LISTS_PATH + "/{wid}/assign")
    async def assign_items(wid: str, user: CurrentUser, body: dict = Body()):
        store = lists()
        n = await worklists.guarded(
            store.assign(user.username, wid, body, await visible(user))
        )
        return {"assigned": n}

    @app.put(LISTS_PATH + "/{wid}/items/{session}")
    async def set_item(wid: str, session: str, user: CurrentUser, body: dict = Body()):
        store = lists()
        return await worklists.guarded(
            store.set_item(user.username, wid, session, body, await visible(user))
        )

    @app.post(LISTS_PATH + "/{wid}/next")
    async def take_next(
        wid: str, user: CurrentUser, after: str | None = Body(None, embed=True)
    ):
        store = lists()
        found = await worklists.guarded(
            store.take_next(user.username, wid, await visible(user), after)
        )
        return {"session": found}

    @app.get("/api/{path:path}")
    def unknown_api(path: str):
        raise HTTPException(404, "API endpoint not found.")

    if app.state.settings.static_dir.is_dir():
        app.mount("/", SpaFiles(directory=app.state.settings.static_dir, html=True))
    return app


app = create_app()
