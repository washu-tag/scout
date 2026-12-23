"""Trino client. Service-principal auth + X-Trino-User impersonation (ADR 0022).

The service authenticates to Trino as `report_viewer_svc` and passes
`X-Trino-User: <preferred_username>` on every query so OPA evaluates
filters/masks against the real end user. Same pattern as Superset.

The svc access token is cached process-wide and refreshed proactively
when ⅕ of the lifetime remains (ADR 0024 ratio). Refresh is
single-flight under a `threading.Lock`.
"""

from __future__ import annotations

import asyncio
import base64
import json
import logging
import threading
import time
import contextlib
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from datetime import date, datetime, time as _time
from decimal import Decimal
from typing import Any, AsyncIterator, Awaitable, Callable, Iterator, Mapping, TypeVar

import httpx
from trino.auth import JWTAuthentication
from trino.dbapi import connect as trino_connect

from . import progress
from .config import settings

log = logging.getLogger(__name__)

T = TypeVar("T")


class ClientDisconnected(Exception):
    """The HTTP caller went away while its query was still running."""


# Failures the added columns cannot cause, so a plain rerun would fail too.
_NOT_RETRYABLE = frozenset(
    {
        "PERMISSION_DENIED",
        "USER_CANCELED",
        "ADMINISTRATIVELY_KILLED",
        "ADMINISTRATIVELY_PREEMPTED",
    }
)


def is_retryable(exc: BaseException) -> bool:
    """Whether rerunning without the evidence or highlight columns could succeed."""
    return getattr(exc, "error_name", None) not in _NOT_RETRYABLE


def is_user_error(exc: BaseException) -> bool:
    """A failure in the SQL itself, which a rerun would repeat, rather than a
    transient one (resources, an internal error, an external system)."""
    return getattr(exc, "error_type", None) == "USER_ERROR"


# Separate from asyncio's default pool, which the scans themselves occupy: a
# cancel queued behind them would wait on the query it is meant to end.
_CANCEL_POOL = ThreadPoolExecutor(max_workers=4, thread_name_prefix="trino-cancel")


class QueryHandle:
    """Cancel hook for a single query. One per request, so concurrent queries
    for the same search cannot clobber each other, and a cancel arriving before
    the cursor exists still takes effect once it does."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._cancel: Callable[[], None] | None = None
        self._cancelled = False

    def arm(self, cancel: Callable[[], None]) -> bool:
        """Called from the Trino worker thread once the cursor exists. False
        means the caller already went away, so the query must not be started:
        cancelling a cursor that has no query id yet is a no-op."""
        with self._lock:
            if self._cancelled:
                return False
            self._cancel = cancel
            return True

    @property
    def cancelled(self) -> bool:
        with self._lock:
            return self._cancelled

    def disarm(self) -> None:
        with self._lock:
            self._cancel = None

    def cancel(self) -> None:
        with self._lock:
            self._cancelled = True
            cancel = self._cancel
        if cancel is not None:
            cancel()


_REFRESH_BEFORE_EXPIRY_FRACTION = 5
_FALLBACK_LIFETIME_SECONDS = 300


class _SvcTokenCache:
    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._token: str | None = None
        self._refresh_at: float = 0.0

    def get(self) -> str:
        now = time.time()
        if self._token is not None and now < self._refresh_at:
            return self._token
        with self._lock:
            now = time.time()
            if self._token is not None and now < self._refresh_at:
                return self._token
            self._fetch_locked()
            assert self._token is not None
            return self._token

    def invalidate(self) -> None:
        with self._lock:
            self._token = None
            self._refresh_at = 0.0

    def _fetch_locked(self) -> None:
        if not (
            settings.trino_auth_token_url
            and settings.trino_auth_client_id
            and settings.trino_auth_client_secret
        ):
            raise RuntimeError(
                "report_viewer_svc credentials not configured "
                "(REPORT_VIEWER_TRINO_AUTH_*); cannot mint Trino token"
            )
        resp = httpx.post(
            settings.trino_auth_token_url,
            data={
                "grant_type": "client_credentials",
                "client_id": settings.trino_auth_client_id,
                "client_secret": settings.trino_auth_client_secret,
            },
            timeout=15.0,
        )
        resp.raise_for_status()
        payload = resp.json()
        token = payload.get("access_token")
        if not token:
            raise RuntimeError("keycloak token response had no access_token")
        lifetime = _token_lifetime(token, payload.get("expires_in"))
        self._token = token
        self._refresh_at = (
            time.time() + lifetime - (lifetime / _REFRESH_BEFORE_EXPIRY_FRACTION)
        )
        log.info(
            "minted report_viewer_svc Trino token",
            extra={"lifetime_s": lifetime, "client_id": settings.trino_auth_client_id},
        )


def _token_lifetime(jwt_token: str, expires_in: int | None) -> int:
    """exp − iat from the JWT, falling back to `expires_in` then a floor."""
    try:
        payload_b64 = jwt_token.split(".")[1]
        payload_b64 += "=" * (-len(payload_b64) % 4)
        payload = json.loads(base64.urlsafe_b64decode(payload_b64))
        iat = payload.get("iat")
        exp = payload.get("exp")
        if isinstance(iat, int) and isinstance(exp, int) and exp > iat:
            return exp - iat
    except Exception:
        log.debug("could not decode JWT for lifetime calc", exc_info=True)
    if isinstance(expires_in, int) and expires_in > 0:
        return expires_in
    return _FALLBACK_LIFETIME_SECONDS


_default_cache = _SvcTokenCache()


def _new_conn(user: str | None, zone: str | None = None) -> Any:
    token = _default_cache.get()
    return trino_connect(
        host=settings.trino_host,
        port=settings.trino_port,
        http_scheme=settings.trino_scheme,
        # `user=` becomes X-Trino-User → OPA evaluates against this identity;
        # without one, Trino uses the token's own principal.
        user=user,
        catalog=settings.trino_catalog,
        schema=settings.trino_schema,
        extra_credential=[("zone", zone or settings.trino_zone)],
        auth=JWTAuthentication(token),
    )


@contextmanager
def _connect(user: str | None, zone: str | None = None) -> Iterator[Any]:
    conn = _new_conn(user, zone)
    try:
        yield conn
    finally:
        try:
            conn.close()
        except Exception:
            log.debug("trino connection close failed (ignored)", exc_info=True)


_FETCH_BATCH = 1000


def _fetch(
    cur: Any, max_rows: int | None, progress_key: str | None, first_rows: int = 0
) -> list[list[Any]]:
    """Read up to `max_rows`, publishing the count read so far to `progress_key`,
    and with `first_rows`, the first that many rows as soon as they are read."""
    rows: list[list[Any]] = []
    while max_rows is None or len(rows) < max_rows:
        want = first_rows if first_rows and not rows else _FETCH_BATCH
        if max_rows is not None:
            want = min(want, max_rows - len(rows))
        batch = cur.fetchmany(want)
        rows.extend(batch)
        if progress_key and first_rows and len(rows) == len(batch):
            columns = [d[0] for d in cur.description] if cur.description else []
            progress.first_rows(progress_key, columns, rows[:first_rows])
        if progress_key and batch:
            progress.fetched(progress_key, len(rows))
        if len(batch) < want:
            break
    return rows


def _execute_sync(
    sql: str,
    user: str | None,
    params: list | tuple | None,
    progress_key: str | None = None,
    handle: QueryHandle | None = None,
    max_rows: int | None = None,
    first_rows: int = 0,
    zone: str | None = None,
) -> tuple[list[str], list[list[Any]]]:
    with _connect(user, zone) as conn:
        cur = conn.cursor(
            stats_callback=(
                (lambda stats: progress.report(progress_key, stats))
                if progress_key
                else None
            )
        )
        if handle is not None and not handle.arm(cur.cancel):
            raise ClientDisconnected
        try:
            # Driver requires None or non-empty sequence for params (asserts on type).
            if params:
                cur.execute(sql, params)
            else:
                cur.execute(sql)
            # The driver ignores cancel() until the query has an id, so a
            # cancel from the window above has to be re-applied here.
            if handle is not None and handle.cancelled:
                cur.cancel()
                raise ClientDisconnected
            if max_rows is None and progress_key is None:
                rows = cur.fetchall()
            else:
                rows = _fetch(cur, max_rows, progress_key, first_rows)
                if max_rows is not None and len(rows) == max_rows:
                    # Stop the rest of the scan; nothing will read it.
                    try:
                        cur.cancel()
                    except Exception:
                        log.debug("trino cancel failed (ignored)", exc_info=True)
            columns = [d[0] for d in cur.description] if cur.description else []
            return columns, rows
        finally:
            if handle is not None:
                handle.disarm()


def _normalize(value: Any) -> Any:
    """Convert Trino-native types to JSON-friendly Python equivalents.

    trino-python-client returns ROW values as a `NamedRowTuple`
    (subclass of tuple) where the column names are stored in `_names`
    (not `_fields` like collections.namedtuple) and the values are
    stored positionally as the tuple itself. Walk by zip(names,
    self) to build a {name: value} dict.

    Walk arrays / nested rows and turn them into plain dicts so the
    eventual JSON has the field names the SPA expects.
    """
    names = getattr(value, "_names", None)
    if (
        names is not None
        and isinstance(value, tuple)
        and len(names) == len(value)
        and not isinstance(value, (str, bytes))
    ):
        return {
            (n if n is not None else f"_{i}"): _normalize(v)
            for i, (n, v) in enumerate(zip(names, value))
        }
    if isinstance(value, dict):
        return {k: _normalize(v) for k, v in value.items()}
    if isinstance(value, list):
        return [_normalize(v) for v in value]
    if isinstance(value, tuple):
        return [_normalize(v) for v in value]
    if isinstance(value, (datetime, date, _time, Decimal)):
        return str(value)
    return value


async def execute(
    sql: str,
    user: str | None = None,
    params: list | tuple | None = None,
    progress_key: str | None = None,
    handle: QueryHandle | None = None,
    max_rows: int | None = None,
    first_rows: int = 0,
    zone: str | None = None,
) -> tuple[list[str], list[dict[str, Any]]]:
    """Run `sql` against Trino. `params` is bound positionally (`?`).

    `zone` is the zone the connection reads; None means `settings.trino_zone`.

    With `max_rows`, at most that many rows are read and the query is
    cancelled after them.

    With `progress_key`, live Trino stats are published there for the
    duration of the query (see `progress`), and with `first_rows`, the
    first that many rows as soon as they are read (`progress.first`).

    Lists/tuples bind as Trino ARRAY values, so prefer
    `WHERE contains(?, col)` over `WHERE col IN (...)` for matching a
    column against a caller-supplied list (the driver doesn't expand
    list params into IN-clauses).
    """
    try:
        columns, raw_rows = await asyncio.to_thread(
            _execute_sync,
            sql,
            user,
            params,
            progress_key,
            handle,
            max_rows,
            first_rows,
            zone,
        )
    finally:
        if progress_key:
            progress.finish(progress_key)
    from . import metrics  # metrics imports this module

    with metrics.time_step("to_rows"):
        # Seconds of CPU on a large result; off the event loop, so other
        # requests are served meanwhile.
        dict_rows = await asyncio.to_thread(_to_rows, columns, raw_rows)
    return columns, dict_rows


def _to_rows(columns: list[str], raw_rows: list[list[Any]]) -> list[dict[str, Any]]:
    return [
        {col: _normalize(raw_rows[i][j]) for j, col in enumerate(columns)}
        for i in range(len(raw_rows))
    ]


async def execute_with_timeout(
    sql: str,
    timeout_s: float,
    user: str | None = None,
    params: list | tuple | None = None,
    zone: str | None = None,
) -> tuple[list[str], list[dict[str, Any]]]:
    """execute(), cancelled at Trino after `timeout_s` (raising TimeoutError) or
    when the caller is cancelled."""
    handle = QueryHandle()
    task = asyncio.ensure_future(
        execute(sql, user=user, params=params, handle=handle, zone=zone)
    )
    try:
        return await asyncio.wait_for(asyncio.shield(task), timeout_s)
    except (asyncio.TimeoutError, asyncio.CancelledError):
        task.add_done_callback(_ignore_result)
        try:
            await asyncio.get_running_loop().run_in_executor(
                _CANCEL_POOL, handle.cancel
            )
        except Exception:
            log.debug("trino cancel failed (ignored)", exc_info=True)
        raise


def _ignore_result(task: asyncio.Future) -> None:
    if not task.cancelled():
        task.exception()


async def cancel_on_disconnect(
    receive: Callable[[], Awaitable[Mapping[str, Any]]],
    work: Awaitable[T],
    handle: QueryHandle,
) -> T:
    """Stop `work` at Trino if the caller goes away. ASGI pushes
    `http.disconnect`, and the worker thread cannot be interrupted, so
    cancelling the query itself is the only way to end the scan."""
    task = asyncio.ensure_future(work)
    watcher = asyncio.ensure_future(_wait_for_disconnect(receive))
    done, _pending = await asyncio.wait(
        {task, watcher}, return_when=asyncio.FIRST_COMPLETED
    )
    watcher.cancel()
    if task in done:
        return task.result()
    try:
        # Issues DELETE /v1/query/{id}, so keep it off the event loop.
        await asyncio.get_running_loop().run_in_executor(_CANCEL_POOL, handle.cancel)
    except Exception:
        log.debug("trino cancel failed (ignored)", exc_info=True)
    with contextlib.suppress(Exception):
        await task
    raise ClientDisconnected


async def _wait_for_disconnect(
    receive: Callable[[], Awaitable[Mapping[str, Any]]],
) -> None:
    while True:
        message = await receive()
        if message.get("type") == "http.disconnect":
            return


async def stream(
    sql: str,
    user: str | None = None,
    params: list | tuple | None = None,
    chunk_size: int = 1000,
    zone: str | None = None,
) -> AsyncIterator[tuple[list[str], list[dict[str, Any]]]]:
    """Stream one query as (columns, rows) batches: a single Trino scan
    paged with fetchmany, versus execute()'s buffered fetchall. The
    first batch carries the columns with no rows (for a header); each
    later batch carries up to chunk_size normalized rows.
    """

    def _open() -> tuple[Any, Any, list[str]]:
        conn = _new_conn(user, zone)
        cur = conn.cursor()
        if params:
            cur.execute(sql, params)
        else:
            cur.execute(sql)
        columns = [d[0] for d in cur.description] if cur.description else []
        return conn, cur, columns

    conn, cur, columns = await asyncio.to_thread(_open)
    try:
        yield columns, []
        while True:
            batch = await asyncio.to_thread(cur.fetchmany, chunk_size)
            if not batch:
                break
            yield columns, [
                {col: _normalize(row[j]) for j, col in enumerate(columns)}
                for row in batch
            ]
    finally:
        await asyncio.to_thread(conn.close)
