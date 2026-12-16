import logging
import secrets
from contextlib import asynccontextmanager
from urllib.parse import quote

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import JSONResponse, PlainTextResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from starlette.exceptions import HTTPException as StarletteHTTPException
from starlette.middleware.gzip import DEFAULT_EXCLUDED_CONTENT_TYPES, GZipMiddleware

from . import db, projects, search
from .auth import TokenVerifier, read_session, session_cookie
from .db import Database
from .delivery import Launches, RunNotices
from .downloadlog import DownloadLog
from .oidc import SIGN_IN_AGAIN, SIGN_IN_STATUS, Cookies, OidcClient
from .people import AccessRequests, People
from .routes import auth, browse, downloads, incoming, members, process, worklists
from .settings import Settings
from .worklists import Worklists

PUBLIC_PREFIXES = ("/auth/", "/healthz", "/readyz", "/api/")
# Every write is a same-origin JSON request (or a bodiless DELETE), which a cross-site form or
# image cannot send, from a signed-in session, with a body of at most MAX_BODY_BYTES.
MAX_BODY_BYTES = 1024 * 1024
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


def same_origin_json(request: Request, app_origin: str) -> bool:
    return request.headers.get("origin") == app_origin and (
        request.method == "DELETE"
        or request.headers.get("content-type", "").startswith("application/json")
    )


def signed_in(request: Request) -> bool:
    session = read_session(request)
    return bool(session and session.get("rt"))


@asynccontextmanager
async def lifespan(app: FastAPI):
    await app.state.db.open()
    await app.state.launches.close_all()
    try:
        yield
    finally:
        await app.state.db.close()


async def storage_down(request: Request, exc: Exception) -> JSONResponse:
    return JSONResponse({"detail": db.UNAVAILABLE}, status_code=503)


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
    settings = settings or Settings()
    state = app.state
    state.settings = settings
    state.projects = search.Memo(PROJECTS_FRESH)
    state.types = search.Memo(TYPES_FRESH)
    state.searches = search.Searches()
    state.counts = projects.Counts()
    state.verifier = TokenVerifier(settings)
    secret = settings.session_secret
    state.cookies = Cookies(
        secret.get_secret_value().encode() if secret else secrets.token_bytes(32)
    )
    state.oidc = OidcClient(settings, state.verifier.jwks)
    state.db = Database(settings.database_url.get_secret_value())
    state.people = People(state.db)
    state.requests = AccessRequests(state.db)
    state.worklists = Worklists(state.db)
    state.download_log = DownloadLog(state.db)
    state.notices = RunNotices(state.db)
    state.launches = Launches(state.db)
    for outage in db.OUTAGES:
        app.add_exception_handler(outage, storage_down)
    csp = content_security_policy(settings)
    app_origin = settings.app_url.rstrip("/")

    @app.middleware("http")
    async def headers(request: Request, call_next):
        path = request.url.path
        if request.method not in ("GET", "HEAD") and path.startswith("/api/"):
            if not same_origin_json(request, app_origin):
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
            session_cookie(response, settings, renewed)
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

    for area in (auth, browse, downloads, worklists, process, members, incoming):
        app.include_router(area.router)

    @app.get("/api/{path:path}")
    def unknown_api(path: str):
        raise HTTPException(404, "API endpoint not found.")

    if settings.static_dir.is_dir():
        app.mount("/", SpaFiles(directory=settings.static_dir, html=True))
    return app
