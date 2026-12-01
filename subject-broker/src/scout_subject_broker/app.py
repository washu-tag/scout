import asyncio
import enum
import hmac
import logging
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Annotated, Any

import psycopg
from fastapi import Depends, FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.openapi.utils import get_openapi
from fastapi.responses import JSONResponse, Response
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from prometheus_client import CONTENT_TYPE_LATEST, generate_latest
from pydantic import AfterValidator, BaseModel, Field, StrictStr
from starlette.datastructures import Headers
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from . import db, logging_setup, metrics, patient_ids
from .config import settings
from .labels import Outcome, assign
from .logging_setup import log_failure
from .resolver import (
    AmbiguousPatient,
    FixtureResolver,
    LakeUnavailable,
    Resolver,
    TrinoResolver,
)
from .trino_client import TrinoClient

logging_setup.configure()
log = logging.getLogger("scout_subject_broker")


class SubjectLabelRequest(BaseModel):
    patient_id: Annotated[StrictStr, AfterValidator(patient_ids.parse)] = Field(
        alias="patientId",
        description="The study's DICOM PatientID (0010,0020). Leading and trailing "
        "whitespace is ignored; the rest must be 1 to 64 characters with no control "
        "characters.",
    )


class SubjectLabelResponse(BaseModel):
    subject_label: str = Field(
        alias="subjectLabel",
        description="Store as is; the same PatientID always gets it.",
    )


class ErrorBody(BaseModel):
    error: str
    message: str


class ApiError(Exception):
    def __init__(
        self,
        status: int,
        error: str,
        message: str,
        headers: dict[str, str] | None = None,
    ) -> None:
        super().__init__(message)
        self.status = status
        self.error = error
        self.message = message
        self.headers = headers


class Failure(enum.StrEnum):
    INVALID = "invalid"
    AMBIGUOUS = "ambiguous"
    LAKE_UNAVAILABLE = "lake_unavailable"
    DB_UNAVAILABLE = "db_unavailable"
    ERROR = "error"


for _outcome in (*Outcome, *Failure):
    metrics.REQUESTS.labels(outcome=_outcome)


_ERROR_RESPONSES: dict[int | str, dict[str, Any]] = {
    400: {
        "model": ErrorBody,
        "description": "`invalid_request`: patientId missing, blank, longer than 64 "
        "characters or holding control characters, or a malformed body. Fail the study.",
    },
    401: {
        "model": ErrorBody,
        "description": "`unauthorized`: missing or wrong token. A configuration error.",
    },
    409: {
        "model": ErrorBody,
        "description": "`ambiguous_patient`: the PatientID matches more than one patient. "
        "Fail the study.",
    },
    413: {
        "model": ErrorBody,
        "description": "`invalid_request`: the body is over 4 KiB. Fail the study.",
    },
    503: {
        "model": ErrorBody,
        "description": "`unavailable`: the provider can't reach the data it needs. "
        "Retry after `Retry-After` seconds, with backoff.",
    },
}

_RETRY_AFTER_SECONDS = 60
_MAX_BODY_BYTES = 4096

_bearer = HTTPBearer(auto_error=False)


def _require_token(
    credentials: Annotated[HTTPAuthorizationCredentials | None, Depends(_bearer)],
) -> None:
    if credentials is None or not hmac.compare_digest(
        credentials.credentials.encode(), settings.api_token.encode()
    ):
        raise ApiError(
            401,
            "unauthorized",
            "Missing or invalid bearer token",
            {"WWW-Authenticate": "Bearer"},
        )


def _unavailable() -> ApiError:
    return ApiError(
        503,
        "unavailable",
        "Temporarily unable to assign a label",
        {"Retry-After": str(_RETRY_AFTER_SECONDS)},
    )


class _BodyLimit:
    """Answers 413 to a request body over _MAX_BODY_BYTES, before the app parses it or
    checks the caller's token."""

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        length = Headers(scope=scope).get("content-length", "")
        if length.isdigit() and int(length) > _MAX_BODY_BYTES:
            await self._refuse(scope, receive, send)
            return
        body = b""
        more_body = True
        while more_body:
            message = await receive()
            if message["type"] != "http.request":
                return
            body += message.get("body", b"")
            if len(body) > _MAX_BODY_BYTES:
                await self._refuse(scope, receive, send)
                return
            more_body = message.get("more_body", False)

        replayed = False

        async def replay() -> Message:
            nonlocal replayed
            if replayed:
                return await receive()
            replayed = True
            return {"type": "http.request", "body": body, "more_body": False}

        await self.app(scope, replay, send)

    @staticmethod
    async def _refuse(scope: Scope, receive: Receive, send: Send) -> None:
        response = JSONResponse(
            status_code=413,
            content={"error": "invalid_request", "message": "Request body too large"},
        )
        await response(scope, receive, send)


def build_resolver() -> Resolver:
    if settings.resolver == "fixture":
        log.warning(
            "resolving patient links from a fixture file, not the lake",
            extra={"fixture_path": settings.fixture_path},
        )
        return FixtureResolver(Path(settings.fixture_path))
    return TrinoResolver(TrinoClient(settings).query)


def create_app(resolver: Resolver | None = None) -> FastAPI:
    @asynccontextmanager
    async def lifespan(app: FastAPI):
        await asyncio.to_thread(db.apply_migrations, settings.database_url)
        app.state.resolver = resolver or build_resolver()
        app.state.pool = await db.create_pool()
        try:
            yield
        finally:
            await app.state.pool.close()

    app = FastAPI(
        title="Subject-label provider",
        version="1",
        description="Assigns XNAT subject labels so that a patient's PatientIDs share one "
        "subject.",
        lifespan=lifespan,
    )
    app.add_middleware(_BodyLimit)

    @app.exception_handler(ApiError)
    async def _api_error(_request: Request, exc: ApiError) -> JSONResponse:
        return JSONResponse(
            status_code=exc.status,
            content={"error": exc.error, "message": exc.message},
            headers=exc.headers,
        )

    @app.exception_handler(RequestValidationError)
    async def _invalid_request(_request: Request, _exc: Exception) -> JSONResponse:
        metrics.REQUESTS.labels(outcome=Failure.INVALID).inc()
        return JSONResponse(
            status_code=400,
            content={
                "error": "invalid_request",
                "message": "Body must be a JSON object whose patientId is 1 to 64 "
                "characters with no control characters",
            },
        )

    @app.post(
        "/v1/subject-label",
        response_model=SubjectLabelResponse,
        responses=_ERROR_RESPONSES,
        dependencies=[Depends(_require_token)],
        summary="Get the subject label for a PatientID",
    )
    async def subject_label(
        body: SubjectLabelRequest, request: Request
    ) -> SubjectLabelResponse:
        state = request.app.state
        try:
            assignment = await assign(
                state.pool, state.resolver, body.patient_id, settings.label_prefix
            )
        except AmbiguousPatient:
            metrics.REQUESTS.labels(outcome=Failure.AMBIGUOUS).inc()
            log.warning("PatientID matches more than one lake patient")
            raise ApiError(
                409, "ambiguous_patient", "PatientID matches more than one patient"
            )
        except LakeUnavailable as exc:
            metrics.REQUESTS.labels(outcome=Failure.LAKE_UNAVAILABLE).inc()
            log_failure(log, "lake unavailable", exc)
            raise _unavailable()
        except psycopg.OperationalError as exc:
            metrics.REQUESTS.labels(outcome=Failure.DB_UNAVAILABLE).inc()
            log_failure(log, "database unavailable", exc)
            raise _unavailable()
        except Exception as exc:
            metrics.REQUESTS.labels(outcome=Failure.ERROR).inc()
            log_failure(log, "unexpected failure", exc)
            raise ApiError(500, "internal_error", "Unexpected failure")
        metrics.REQUESTS.labels(outcome=assignment.outcome).inc()
        log.info(
            "subject label assigned",
            extra={
                "outcome": assignment.outcome.value,
                "subject_label": assignment.label,
            },
        )
        return SubjectLabelResponse(subjectLabel=assignment.label)

    @app.get("/healthz", include_in_schema=False)
    def healthz() -> dict[str, str]:
        return {"status": "ok"}

    @app.get("/readyz", include_in_schema=False)
    async def readyz(request: Request) -> dict[str, str]:
        try:
            await db.check_ready(request.app.state.pool)
        except Exception:
            raise ApiError(503, "unavailable", "Database not ready")
        return {"status": "ok"}

    @app.get("/metrics", include_in_schema=False)
    def prometheus_metrics() -> Response:
        return Response(generate_latest(), media_type=CONTENT_TYPE_LATEST)

    def openapi() -> dict[str, Any]:
        if app.openapi_schema is None:
            schema = get_openapi(
                title=app.title,
                version=app.version,
                description=app.description,
                routes=app.routes,
            )
            # Invalid bodies get the 400 above, not FastAPI's default 422.
            for path in schema["paths"].values():
                for operation in path.values():
                    operation.get("responses", {}).pop("422", None)
            for name in ("HTTPValidationError", "ValidationError"):
                schema.get("components", {}).get("schemas", {}).pop(name, None)
            app.openapi_schema = schema
        return app.openapi_schema

    app.openapi = openapi  # type: ignore[method-assign]
    return app


app = create_app()
