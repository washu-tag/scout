"""Trino queries as the broker's own principal, with no impersonation."""

import asyncio
import contextlib
import threading
import time
from collections.abc import Sequence
from typing import Any

import httpx2
from trino.auth import JWTAuthentication
from trino.dbapi import connect as trino_connect

from .config import Settings

# Trino authenticates only a query's first request, so a token is good for as long
# as it lasts when the query starts.
_REFRESH_AFTER = 0.8  # of the token's lifetime


class TrinoClient:
    def __init__(self, settings: Settings) -> None:
        self._settings = settings
        self._token_lock = threading.Lock()
        self._token: str | None = None
        self._refresh_at = 0.0

    def _get_token(self) -> str:
        with self._token_lock:
            if self._token is None or time.monotonic() >= self._refresh_at:
                self._fetch_token()
            assert self._token is not None
            return self._token

    def _fetch_token(self) -> None:
        s = self._settings
        if not (
            s.trino_auth_token_url
            and s.trino_auth_client_id
            and s.trino_auth_client_secret
        ):
            raise RuntimeError("Trino client credentials are not configured")
        requested = time.monotonic()
        resp = httpx2.post(
            s.trino_auth_token_url,
            data={
                "grant_type": "client_credentials",
                "client_id": s.trino_auth_client_id,
                "client_secret": s.trino_auth_client_secret,
                "scope": "trino-audience",
            },
            timeout=15.0,
        )
        resp.raise_for_status()
        payload = resp.json()
        token, lifetime = payload["access_token"], payload["expires_in"]
        self._token = token
        self._refresh_at = requested + lifetime * _REFRESH_AFTER

    def _run(self, sql: str, params: Sequence[Any], cursors: list) -> list[tuple]:
        s = self._settings
        conn = trino_connect(
            host=s.trino_host,
            port=s.trino_port,
            http_scheme="https",
            verify=s.trino_ca_cert or True,
            auth=JWTAuthentication(self._get_token()),
        )
        try:
            cur = conn.cursor()
            cursors.append(cur)
            if params:
                cur.execute(sql, list(params))
            else:
                cur.execute(sql)
            return [tuple(row) for row in cur.fetchall()]
        finally:
            conn.close()

    async def query(self, sql: str, params: Sequence[Any]) -> list[tuple]:
        """Rows of `sql`. Once cancelled, it cancels the Trino query and returns only
        when the thread running it has finished."""
        cursors: list = []
        work = asyncio.ensure_future(asyncio.to_thread(self._run, sql, params, cursors))
        try:
            return await asyncio.shield(work)
        except asyncio.CancelledError:
            if cursors:
                with contextlib.suppress(Exception):
                    await asyncio.to_thread(cursors[0].cancel)
            await asyncio.wait([work])
            raise
