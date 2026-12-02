"""Superset DB_CONNECTION_MUTATOR for Trino: Superset authenticates as its
service account and impersonates the querying user (ADR 0022).
"""

import os
import time
import threading
import requests
from flask import has_request_context
from trino.auth import JWTAuthentication

_TOKEN_CACHE: dict = {"access_token": None, "expires_at": 0.0}
_TOKEN_LOCK = threading.Lock()
_REFRESH_BEFORE_EXPIRY_SECONDS = 60


def _mint_token() -> str:
    """Fetch a fresh client_credentials token from Keycloak."""
    response = requests.post(
        os.environ["KEYCLOAK_TOKEN_URL"],
        data={
            "grant_type": "client_credentials",
            "client_id": os.environ["KEYCLOAK_SUPERSET_SVC_CLIENT_ID"],
            "client_secret": os.environ["KEYCLOAK_SUPERSET_SVC_CLIENT_SECRET"],
        },
        timeout=10,
    )
    response.raise_for_status()
    payload = response.json()
    _TOKEN_CACHE["access_token"] = payload["access_token"]
    _TOKEN_CACHE["expires_at"] = (
        time.time() + payload["expires_in"] - _REFRESH_BEFORE_EXPIRY_SECONDS
    )
    return _TOKEN_CACHE["access_token"]


def _get_token() -> str:
    """Return a cached token if still valid, else refresh."""
    with _TOKEN_LOCK:
        if _TOKEN_CACHE["access_token"] and time.time() < _TOKEN_CACHE["expires_at"]:
            return _TOKEN_CACHE["access_token"]
        return _mint_token()


def _in_celery_task() -> bool:
    """True inside a Celery task, where Superset runs a user's queries with no
    request context.

    `current_task` is a Proxy that is never None; outside a task, reading
    `.request` raises.
    """
    try:
        from celery import current_task

        return current_task.request.id is not None
    except Exception:
        return False


def DB_CONNECTION_MUTATOR(
    uri, params, username, security_manager, source
):  # noqa: N802
    """Authenticate Trino connections as Superset's service account and
    impersonate the querying user. Other backends pass through unchanged."""
    if uri.get_backend_name() != "trino":
        return uri, params
    connect_args = params.setdefault("connect_args", {})
    connect_args["auth"] = JWTAuthentication(_get_token())
    connect_args.setdefault("http_scheme", "https")
    connect_args.setdefault("verify", os.environ.get("TRINO_CA_CERT", True))
    # Only a request or a Celery task has a real user. The dashboard import CLI
    # has neither, and its bootstrap admin is not a Scout user, so it queries as
    # the service account.
    if username and (has_request_context() or _in_celery_task()):
        connect_args["user"] = username
    return uri, params
