import asyncio
import logging
import re
import secrets
from contextlib import asynccontextmanager
from urllib.parse import quote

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

from . import (
    downloads,
    llm,
    members,
    notices,
    process,
    projects,
    search,
    views,
    worklists,
    xnat,
)
from .auth import CurrentUser, TokenVerifier, read_session, session_cookie
from .oidc import (
    LOGIN_COOKIE,
    LOGIN_MAX_AGE,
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
RUNS_PATH = "/api/process/runs"
NOTIFY_PATH = "/api/process/notify"
# Launches ended this many days ago still get their notice.
NOTICE_DAYS = 7
SETTINGS_PATH = "/api/process/settings"
LISTS_PATH = "/api/worklists"
PREPARE_PATH = "/api/archive/prepare"
DOWNLOADS_PATH = "/api/downloads"
SIZE_PATH = "/api/archive/size"
SCANS_PATH = "/api/scans"
PROJECTS_PATH = "/api/projects"
INCOMING_PATH = "/api/incoming"
FIND_PATH = "/api/find"
LOOKUP_PATH = "/api/sessions/lookup"
TIMESTAMP = re.compile(r"^[0-9_]{1,40}$")
SUBJECT = re.compile(r"^[A-Za-z0-9_\-]{1,64}$")
# What /auth/login issues as the state: secrets.token_urlsafe(32).
STATE = re.compile(r"^[A-Za-z0-9_\-]{43}$")
# Sign-ins a browser may have under way at once, one per tab or frame.
LOGIN_PENDING = 4
SCAN_XSI = re.compile(r"^[a-z]+:[A-Za-z0-9]+ScanData$")
STRICT_TRANSPORT_SECURITY = "max-age=31536000"
# How long a user's project list and session types are reused before XNAT is asked again.
PROJECTS_FRESH = 60
TYPES_FRESH = 60

log = logging.getLogger(__name__)


def content_security_policy(settings: Settings) -> str:
    # The image viewer decodes compressed DICOM with WebAssembly in workers it loads from here.
    return (
        "default-src 'self'; script-src 'self' 'wasm-unsafe-eval'; worker-src 'self'; "
        "img-src 'self' data: blob:; "
        "style-src 'self'; font-src 'self'; "
        "frame-src 'none'; object-src 'none'; base-uri 'none'; form-action 'self'; "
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


def writable(request: Request, app_origin: str) -> bool:
    path, method = request.url.path, request.method
    if path in (
        LAUNCH_PATH,
        PREPARE_PATH,
        DOWNLOADS_PATH,
        SIZE_PATH,
        FIND_PATH,
        LOOKUP_PATH,
        NOTIFY_PATH,
    ):
        allowed = method == "POST"
    elif path.startswith(DOWNLOADS_PATH + "/"):
        allowed = method == "PATCH"
    elif path.startswith(RUNS_PATH + "/") and path.endswith("/kill"):
        allowed = method == "POST"
    elif path.startswith(SETTINGS_PATH + "/"):
        allowed = method == "PUT"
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


async def storage_down(request: Request, exc: Exception) -> JSONResponse:
    return JSONResponse({"detail": worklists.UNAVAILABLE}, status_code=503)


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
    app.state.projects = search.Memo(PROJECTS_FRESH)
    app.state.types = search.Memo(TYPES_FRESH)
    app.state.searches = search.Searches()
    app.state.counts = projects.Counts()
    app.state.verifier = TokenVerifier(app.state.settings)
    secret = app.state.settings.session_secret
    app.state.cookies = Cookies(
        secret.get_secret_value().encode() if secret else secrets.token_bytes(32)
    )
    app.state.oidc = OidcClient(app.state.settings, app.state.verifier.jwks)
    database = app.state.settings.database_url
    app.state.lists = worklists.Store(database.get_secret_value()) if database else None
    for outage in worklists.OUTAGES:
        app.add_exception_handler(outage, storage_down)
    csp = content_security_policy(app.state.settings)
    app_origin = app.state.settings.app_url.rstrip("/")

    def signed_in(request: Request) -> bool:
        session = read_session(request)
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
        renewed = getattr(request.state, "renewed", None)
        if renewed and "set-cookie" not in response.headers:
            session_cookie(response, app.state.settings, renewed)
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
        return (read_session(request) or {}).get("name") or user.username

    @app.get("/api/me")
    async def me(request: Request, user: CurrentUser):
        settings = app.state.settings
        name = display_name(request, user)
        if app.state.lists:
            try:
                await app.state.lists.seen(user.username, name)
            except worklists.OUTAGES:
                log.warning(
                    "Could not record %s in the people directory.", user.username
                )
        return {
            "username": user.username,
            "xnatLogin": xnat.login(user.username),
            "name": name,
            "sharedWorklists": bool(app.state.lists),
            "xnatUrl": settings.xnat_url,
            "launchpadUrl": settings.launchpad_url,
            "canLaunch": settings.allow_launch,
            "showDownloads": settings.show_downloads,
            "notices": bool(settings.notifications_url),
            "mergeInactiveSubjects": settings.merge_inactive_subjects,
        }

    @app.get("/api/xnat/{path:path}")
    async def xnat_get(path: str, request: Request, user: CurrentUser):
        return await xnat.get(
            app.state.settings, user.token, "/" + path, dict(request.query_params)
        )

    async def user_projects(user, renew: bool = False) -> list[dict]:
        return await app.state.projects.get(
            user.username,
            lambda: projects.projects(app.state.settings, user.token),
            renew,
        )

    async def session_types(user) -> list[str]:
        return await app.state.types.get(
            user.username,
            lambda: search.session_types(app.state.settings, user.token),
        )

    async def viewer(user) -> search.Viewer:
        found, types = await asyncio.gather(user_projects(user), session_types(user))
        readable = [p for p in found if p["role"] != "none"]
        return search.Viewer(
            settings=app.state.settings,
            username=user.username,
            token=user.token,
            types=tuple(types),
            readable=tuple(p["id"] for p in readable),
            inactive=tuple(p["id"] for p in readable if p.get("inactive")),
        )

    async def archive_index(user, sessions) -> dict[str, tuple]:
        """The requested sessions the user can read, by XNAT project and labels there."""
        if not isinstance(sessions, list) or not 0 < len(sessions) <= search.MAX_LOOKUP:
            return {}
        found = await search.placed(
            await viewer(user), [s for s in sessions if isinstance(s, str)]
        )
        return {
            sid: (s["project"], s["subjectLabel"], s["label"], sid)
            for sid, s in found.items()
        }

    @app.post(PREPARE_PATH)
    async def prepare_archive(user: CurrentUser, body: dict = Body()):
        index = await archive_index(user, body.get("sessions"))
        plan = downloads.check(body, index)
        found = await downloads.prepare(app.state.settings, user.token, plan, index)
        if app.state.lists:
            try:
                await worklists.record_download(
                    app.state.lists,
                    user.username,
                    "part" if body.get("part") else "zip",
                    plan,
                    found["id"],
                    found["size"],
                )
            except worklists.OUTAGES:
                log.warning("Could not log a download for %s.", user.username)
        return found

    # The exact size of what a download would hold, from XNAT's catalog, for selections too large
    # to list file by file in the dialog. Not logged: nothing is downloaded.
    @app.post(SIZE_PATH)
    async def archive_size(user: CurrentUser, body: dict = Body()):
        index = await archive_index(user, body.get("sessions"))
        found = await downloads.prepare(
            app.state.settings, user.token, downloads.check(body, index), index
        )
        return {"size": found["size"]}

    @app.get(DOWNLOADS_PATH)
    async def list_downloads(user: CurrentUser):
        return {"downloads": await worklists.list_downloads(lists(), user.username)}

    @app.patch(DOWNLOADS_PATH + "/{download_id}")
    async def update_download(download_id: str, user: CurrentUser, body: dict = Body()):
        await worklists.update_download(lists(), user.username, download_id, body)
        return {"ok": True}

    @app.post(DOWNLOADS_PATH)
    async def create_download(user: CurrentUser, body: dict = Body()):
        store = lists()
        plan = downloads.check(body, await archive_index(user, body.get("sessions")))
        mode = "parts" if body.get("mode") == "parts" else "folder"
        did = await worklists.record_download(
            store, user.username, mode, plan, download_id=body.get("id")
        )
        return {"id": did}

    @app.get(DOWNLOADS_PATH + "/{download_id}")
    async def get_download(download_id: str, user: CurrentUser):
        return await worklists.get_download(lists(), user.username, download_id)

    async def one_session(user, session_id: str) -> dict:
        """A session the user can read, under its XNAT project, or 404."""
        if not xnat.XNAT_ID.fullmatch(session_id):
            raise HTTPException(404, "This session is not in your XNAT projects.")
        found = (await search.placed(await viewer(user), [session_id])).get(session_id)
        if not found:
            raise HTTPException(404, "This session is not in your XNAT projects.")
        return found

    # The one field the app writes on a scan, as the signed-in user: XNAT decides who may.
    @app.put(SCANS_PATH + "/{session_id}/{scan_id}/quality")
    async def set_scan_quality(
        session_id: str, scan_id: str, user: CurrentUser, body: dict = Body()
    ):
        quality = body.get("quality")
        if quality not in worklists.QUALITY:
            raise HTTPException(400, "Quality is usable, questionable or unusable.")
        await one_session(user, session_id)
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

    @app.get(PROJECTS_PATH)
    async def list_projects(user: CurrentUser, fresh: bool = False):
        found = await user_projects(user, renew=fresh)
        if app.state.lists:
            try:
                await app.state.lists.xnat_seen(user.username)
            except worklists.OUTAGES:
                log.warning(
                    "Could not record that %s has an XNAT account.", user.username
                )
        return {"projects": projects.fold(found)}

    @app.get(PROJECTS_PATH + "/counts")
    async def project_counts(user: CurrentUser):
        shown = projects.fold(await user_projects(user))
        wanted = [x["id"] for p in shown for x in (p.get("parts") or [p]) if x["id"]]
        counts, built = await app.state.counts.get(
            app.state.settings, user.username, user.token, wanted
        )
        return {
            "counts": views.counts_for(shown, counts),
            "built": built.isoformat() if built else None,
        }

    @app.get(PROJECTS_PATH + "/{project}/sessions")
    async def project_sessions(
        project: str,
        user: CurrentUser,
        q: str | None = Query(None, max_length=200),
        modality: list[str] | None = Query(None, max_length=50),
        start: str | None = Query(None, alias="from", max_length=10),
        end: str | None = Query(None, alias="to", max_length=10),
        sort: str | None = Query(None, max_length=20),
        dir: str | None = Query(None, max_length=4),  # noqa: A002
        page: int = 1,
        size: int = 50,
    ):
        return await views.project_sessions(
            await viewer(user),
            app.state.searches,
            project,
            q,
            modality,
            start,
            end,
            sort,
            dir,
            page,
            size,
        )

    @app.get(PROJECTS_PATH + "/{project}/sessions/ids")
    async def project_session_ids(
        project: str,
        user: CurrentUser,
        q: str | None = Query(None, max_length=200),
        modality: list[str] | None = Query(None, max_length=50),
        start: str | None = Query(None, alias="from", max_length=10),
        end: str | None = Query(None, alias="to", max_length=10),
        sort: str | None = Query(None, max_length=20),
        dir: str | None = Query(None, max_length=4),  # noqa: A002
        limit: int = 1000,
    ):
        return await views.project_session_ids(
            await viewer(user),
            app.state.searches,
            project,
            q,
            modality,
            start,
            end,
            sort,
            dir,
            limit,
        )

    @app.get(PROJECTS_PATH + "/{project}/subjects")
    async def project_subjects(
        project: str,
        user: CurrentUser,
        q: str | None = Query(None, max_length=200),
        sort: str | None = Query(None, max_length=20),
        dir: str | None = Query(None, max_length=4),  # noqa: A002
        page: int = 1,
        size: int = 50,
    ):
        return await views.project_subjects(
            await viewer(user), app.state.searches, project, q, sort, dir, page, size
        )

    @app.get(PROJECTS_PATH + "/{project}/subjects/{subject}/sessions")
    async def subject_sessions(project: str, subject: str, user: CurrentUser):
        return await views.subject_sessions(await viewer(user), project, subject)

    async def role_in(user, project: str) -> str:
        found = next((p for p in await user_projects(user) if p["id"] == project), None)
        if not found:
            raise HTTPException(404, "Not found in XNAT.")
        return found["role"]

    async def set_role(user, project: str, login: str, role: str) -> None:
        """`login` is a Scout username or the XNAT login of a project member."""
        settings = app.state.settings
        account = xnat.login(login)
        current = await members.roles(settings, user.token, project)
        if account not in current and not (
            app.state.lists and await app.state.lists.knows_xnat(login)
        ):
            raise HTTPException(
                409,
                "This person has no XNAT account yet. Ask them to open Data Explorer once.",
            )
        await members.set_role(settings, user.token, project, account, role, current)
        access_changed(user.username, login)

    def access_changed(owner: str, login: str) -> None:
        app.state.projects.drop(owner)
        account = xnat.login(login)
        cached = app.state.projects.keys()
        for name in {login, *(k for k in cached if xnat.login(k) == account)}:
            app.state.projects.drop(name)
            app.state.types.drop(name)
            app.state.searches.drop_user(name)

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
        await members.remove(settings, user.token, project, xnat.login(login), current)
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
        return {"requests": await app.state.lists.access_requests(project, mine)}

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
        await requests_store().ask_access(
            project, user.username, role, body.get("note") or ""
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
            app.state.lists,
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
        asked = await store.access_requests(project, login)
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
        await store.drop_request(project, login)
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
        if not TIMESTAMP.match(timestamp) or not xnat.XNAT_ID.match(name):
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
        app.state.searches.drop_user(user.username)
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

    @app.post(LOOKUP_PATH)
    async def lookup_sessions(user: CurrentUser, body: dict = Body()):
        ids = search.session_ids(body.get("ids"))
        return {"sessions": await search.lookup(await viewer(user), ids)}

    @app.get("/api/sessions/{session_id}")
    async def get_session(session_id: str, user: CurrentUser):
        return await one_session(user, session_id)

    @app.get(FIND_PATH + "/interpret")
    async def interpret(
        user: CurrentUser, q: str = Query(min_length=2, max_length=500)
    ):
        found, types = await asyncio.gather(user_projects(user), session_types(user))
        found = [p for p in found if p["role"] != "none"]
        counts, _ = await app.state.counts.get(
            app.state.settings, user.username, user.token, [p["id"] for p in found]
        )
        held = {
            k for c in counts.values() for k in ("MR", "CT", "PET", "other") if c[k]
        }
        named = {"MR": "MR", "CT": "CT", "PET": "PT"}
        modalities = {named[k] for k in held if k in named}
        if "other" in held:
            modalities |= {
                search.MODALITY_OF.get(t.lower(), "")
                for t in types
                if search.MODALITY_OF.get(t.lower()) not in ("MR", "CT", "PT")
            }
        return await llm.interpret(
            app.state.settings, q, llm.vocabulary(found, modalities)
        )

    @app.post(FIND_PATH)
    async def find(user: CurrentUser, body: dict = Body()):
        return await views.find(await viewer(user), app.state.searches, body)

    @app.get(FIND_PATH + "/{token}")
    async def find_page(
        token: str,
        user: CurrentUser,
        page: int = 1,
        sort: str | None = Query(None, max_length=20),
        dir: str | None = Query(None, max_length=4),  # noqa: A002
    ):
        return await views.find_page(
            await viewer(user), app.state.searches, token, page, sort, dir
        )

    @app.get(FIND_PATH + "/{token}/ids")
    async def find_ids(token: str, user: CurrentUser, limit: int = 1000):
        return await views.find_ids(
            await viewer(user), app.state.searches, token, limit
        )

    @app.get("/api/quick")
    async def quick(user: CurrentUser, q: str = Query(min_length=2, max_length=64)):
        found = await user_projects(user)
        return await views.quick(await viewer(user), projects.fold(found), q)

    @app.get("/api/process/commands")
    async def process_commands(
        user: CurrentUser, project: str, xsiType: str
    ):  # noqa: N803
        found = await process.commands(app.state.settings, user.token, project, xsiType)
        return {"commands": found}

    @app.get("/api/process/commands/{command_id}")
    async def process_wrappers(command_id: int, user: CurrentUser):
        return {
            "wrappers": await process.wrappers(
                app.state.settings, user.token, command_id
            )
        }

    @app.get("/api/process/inputs")
    async def process_inputs(
        user: CurrentUser,
        project: str,
        root: str,
        session: str,
        wrapper_id: int = Query(alias="wrapperId"),
        scan: str | None = None,
    ):
        return {
            "inputs": await process.inputs(
                app.state.settings, user.token, project, wrapper_id, root, session, scan
            )
        }

    @app.get(RUNS_PATH)
    async def process_runs(
        user: CurrentUser, project: str | None = None, mine: bool = True
    ):
        if project is None:
            return await process.all_runs(
                app.state.settings,
                user.token,
                xnat.login(user.username),
                mine,
                app.state.lists,
            )
        return {
            "runs": await process.runs(
                app.state.settings, user.token, project, app.state.lists
            )
        }

    @app.post(NOTIFY_PATH)
    async def process_notify(user: CurrentUser):
        settings = app.state.settings
        store = app.state.lists
        if not settings.notifications_url or not store:
            return {"pending": 0, "sent": 0}
        done, pending = await process.finished_launches(
            settings, user.token, xnat.login(user.username), NOTICE_DAYS, store
        )
        told = await store.run_notices(user.username, [d["launch"] for d in done])
        sent = 0
        for launch in done:
            if launch["launch"] in told:
                continue
            if not await store.claim_run_notice(user.username, launch["launch"]):
                continue
            if await notices.runs_finished(
                settings, app.state.oidc, user.username, launch
            ):
                await store.sent_run_notice(user.username, launch["launch"])
                sent += 1
            else:
                await store.release_run_notice(user.username, launch["launch"])
        return {"pending": pending, "sent": sent}

    @app.get(RUNS_PATH + "/{container}")
    async def process_run(container: str, user: CurrentUser):
        return await process.detail(app.state.settings, user.token, container)

    @app.get(RUNS_PATH + "/{container}/log/{file}")
    async def process_log(
        container: str,
        file: str,
        user: CurrentUser,
        since: str | None = Query(None, max_length=40),
    ):
        return await process.log(app.state.settings, user.token, container, file, since)

    @app.put(SETTINGS_PATH + "/{project}/{wrapper_id}/defaults")
    async def process_defaults(
        project: str,
        wrapper_id: int,
        user: CurrentUser,
        inputs: dict[str, str] = Body(embed=True),
    ):
        await process.save_defaults(
            app.state.settings, user.token, project, wrapper_id, inputs
        )
        return {"ok": True}

    @app.post(RUNS_PATH + "/{container}/kill")
    async def process_kill(
        container: str, user: CurrentUser, project: str = Body(embed=True)
    ):
        await process.kill(app.state.settings, user.token, project, container)
        return {"ok": True}

    @app.post(LAUNCH_PATH)
    async def process_launch(
        user: CurrentUser,
        wrapper_id: int = Body(alias="wrapperId"),
        root: str = Body(),
        sessions: list[str] = Body([], max_length=process.MAX_LAUNCH),
        scans: list[dict[str, str]] = Body([], max_length=process.MAX_LAUNCH),
        inputs: dict[str, str] | None = Body(None),
    ):
        targets = [(s, None) for s in sessions] + [
            (t.get("session"), t.get("scan")) for t in scans
        ]
        return await process.launch(
            app.state.settings,
            user.token,
            wrapper_id,
            root,
            targets,
            await project_of(user, [s for s, _ in targets]),
            inputs,
        )

    def lists() -> worklists.Store:
        if not app.state.lists:
            raise HTTPException(404, "Shared worklists are not set up here.")
        return app.state.lists

    async def project_of(user, sessions) -> dict[str, str]:
        """The XNAT project of each of these sessions the user can read."""
        if not isinstance(sessions, list) or not all(
            isinstance(s, str) for s in sessions
        ):
            return {}
        found = await search.placed(await viewer(user), sessions)
        return {sid: s["project"] for sid, s in found.items()}

    def visible(user) -> worklists.Visible:
        async def check(ids: list[str]) -> set[str]:
            return await search.visible(await viewer(user), ids)

        return check

    @app.get("/api/people")
    async def people(user: CurrentUser, q: str = Query(min_length=1, max_length=100)):
        return {"people": await lists().people(q)}

    @app.get(LISTS_PATH)
    async def list_worklists(user: CurrentUser):
        return {"worklists": await lists().summaries(user.username)}

    @app.post(LISTS_PATH)
    async def create_worklist(user: CurrentUser, body: dict = Body()):
        store = lists()
        items = body.get("items")
        asked = (
            [i.get("session") for i in items if isinstance(i, dict)]
            if isinstance(items, list) and len(items) <= worklists.MAX_ITEMS
            else []
        )
        wid = await store.create(user.username, body, await project_of(user, asked))
        return {"id": wid}

    @app.post(LISTS_PATH + "/{wid}/items")
    async def add_items(
        wid: str, user: CurrentUser, sessions: list[str] = Body(embed=True)
    ):
        store = lists()
        asked = sessions if len(sessions) <= worklists.MAX_ITEMS else []
        n = await store.add_items(
            user.username, wid, sessions, await project_of(user, asked)
        )
        return {"added": n}

    @app.get(LISTS_PATH + "/{wid}")
    async def get_worklist(wid: str, user: CurrentUser):
        return await lists().detail(user.username, wid, visible(user))

    @app.patch(LISTS_PATH + "/{wid}")
    async def update_worklist(wid: str, user: CurrentUser, body: dict = Body()):
        await lists().update(user.username, wid, body)
        return {"ok": True}

    @app.post(LISTS_PATH + "/{wid}/launch")
    async def launch_worklist(
        wid: str,
        user: CurrentUser,
        sessions: list[str] = Body([], max_length=process.MAX_LAUNCH),
        scans: list[dict[str, str]] = Body([], max_length=process.MAX_LAUNCH),
        inputs: dict[str, str] | None = Body(None),
    ):
        process.require_launch(app.state.settings)
        store = lists()
        command, held = await store.launching(user.username, wid)
        targets = [(s, None) for s in sessions] + [
            (t.get("session"), t.get("scan")) for t in scans
        ]
        if any(s not in held for s, _ in targets):
            raise HTTPException(404, "That session is not in this worklist.")
        found = await process.launch(
            app.state.settings,
            user.token,
            command["wrapperId"],
            command["root"],
            targets,
            await project_of(user, [s for s, _ in targets]),
            inputs,
        )
        at = None
        if found["launched"]:
            at = await store.launched(
                user.username, wid, found["sessions"], found["launched"]
            )
        return {**found, "launchedAt": at, "launchedBy": user.username}

    @app.delete(LISTS_PATH + "/{wid}")
    async def delete_worklist(wid: str, user: CurrentUser):
        await lists().delete(user.username, wid)
        return {"ok": True}

    @app.put(LISTS_PATH + "/{wid}/members/{who}")
    async def share_worklist(
        wid: str, who: str, user: CurrentUser, role: str = Body(embed=True)
    ):
        await lists().share(user.username, wid, who, role)
        return {"ok": True}

    @app.delete(LISTS_PATH + "/{wid}/members/{who}")
    async def unshare_worklist(wid: str, who: str, user: CurrentUser):
        await lists().unshare(user.username, wid, who)
        return {"ok": True}

    @app.post(LISTS_PATH + "/{wid}/assign")
    async def assign_items(wid: str, user: CurrentUser, body: dict = Body()):
        n = await lists().assign(user.username, wid, body, visible(user))
        return {"assigned": n}

    @app.put(LISTS_PATH + "/{wid}/items/{session}")
    async def set_item(wid: str, session: str, user: CurrentUser, body: dict = Body()):
        return await lists().set_item(user.username, wid, session, body, visible(user))

    @app.post(LISTS_PATH + "/{wid}/next")
    async def take_next(
        wid: str, user: CurrentUser, after: str | None = Body(None, embed=True)
    ):
        found = await lists().take_next(user.username, wid, visible(user), after)
        return {"session": found}

    @app.get("/api/{path:path}")
    def unknown_api(path: str):
        raise HTTPException(404, "API endpoint not found.")

    if app.state.settings.static_dir.is_dir():
        app.mount("/", SpaFiles(directory=app.state.settings.static_dir, html=True))
    return app
