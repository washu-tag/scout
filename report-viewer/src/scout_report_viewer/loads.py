"""A search's one load, shared by everyone waiting on it.

Creating a search starts loading its rows in the background and returns at once,
so chat can show the viewer while Trino runs. The load keeps its state, progress,
first rows and result in Valkey, so the viewer's request and chat's sample, on
any replica, wait on it rather than running the search again. A running load
renews a short lease; if its pod goes away the lease lapses and waiters run the
search themselves, and a load that outlives its lease stops without publishing.
Only an error in the SQL fails the search for its waiters; any other failure
leaves them to run it themselves. Valkey being unreachable means no sharing,
never an error.

On whenever the result cache is.
"""

from __future__ import annotations

import asyncio
import json
import logging
from typing import Any, Awaitable, Callable

from . import cache, progress, trino_client

log = logging.getLogger(__name__)

_PREFIX = "rv:v1:load:"
_LEASE_SECONDS = 30
_TICK_SECONDS = 1.0
# How long a finished load's state and rows are kept for late waiters; the
# result cache keeps them for later reads.
_KEEP_SECONDS = 900
FIRST_ROWS = 10

# ABANDONED: the load ended without a result to share (its pod shut down, or a
# failure that isn't the SQL's), so waiters run the search themselves.
RUNNING, DONE, FAILED, CANCELLED, ABANDONED = (
    "running",
    "done",
    "failed",
    "cancelled",
    "abandoned",
)


class LoadFailed(Exception):
    """The shared load's SQL failed at Trino; waiters report its error."""


class LoadCancelled(Exception):
    """Someone stopped the shared load from the viewer."""


class Attempt:
    """The query handle of the load's current attempt, so a cancel reaches
    whichever attempt is running."""

    def __init__(self) -> None:
        self.handle: trino_client.QueryHandle | None = None
        self.cancelled = False
        # The permissions fingerprint the rows are read under, or None when
        # they may not be shared (cache.Lookup.settled).
        self.fingerprint: str | None = None

    def new_handle(self) -> trino_client.QueryHandle:
        self.handle = trino_client.QueryHandle()
        if self.cancelled:
            self.handle.cancel()
        return self.handle

    def cancel(self) -> None:
        self.cancelled = True
        if self.handle is not None:
            self.handle.cancel()


# Loads `(progress_key, attempt)` and returns the lean columns, the lean rows,
# whether they were cut at the cap, and the permissions fingerprint they were
# read under.
Loader = Callable[
    [str, Attempt], Awaitable[tuple[list[str], list[dict[str, Any]], bool, str | None]]
]


def enabled() -> bool:
    return cache.enabled()


def _key(search_id: str, part: str) -> str:
    return f"{_PREFIX}{search_id}:{part}"


def _progress_key(search_id: str) -> str:
    return f"load:{search_id}"


async def _put(key: str, value: Any, ttl: int, *, xx: bool = False) -> bool:
    """With `xx`, only if the key exists: a lapsed lease is never recreated."""
    done = await cache._valkey_client().set(
        key, json.dumps(value, default=str), ex=ttl, xx=xx
    )
    return bool(done)


async def _get(key: str) -> Any | None:
    raw = await cache._valkey_client().get(key)
    return None if raw is None else json.loads(raw)


async def start(search_id: str, user: str, load: Loader) -> bool:
    """Mark the load running and start it. False if Valkey is unreachable, in
    which case nothing is shared and each reader runs the search itself."""
    try:
        await _put(
            _key(search_id, "state"), {"status": RUNNING, "user": user}, _LEASE_SECONDS
        )
    except Exception:
        log.warning("load: cannot mark the load running; not sharing", exc_info=True)
        return False
    cache._spawn(_run(search_id, user, load))
    return True


async def _cancel(attempt: Attempt) -> None:
    """Off the event loop: cancelling calls Trino and can be slow."""
    try:
        await asyncio.get_running_loop().run_in_executor(
            trino_client._CANCEL_POOL, attempt.cancel
        )
    except Exception:
        log.warning("load: cannot cancel the query", exc_info=True)


async def _run(search_id: str, user: str, load: Loader) -> None:
    pkey = _progress_key(search_id)
    attempt = Attempt()
    task = asyncio.ensure_future(load(pkey, attempt))
    sent: Any = None
    try:
        while not task.done():
            await asyncio.wait([task], timeout=_TICK_SECONDS)
            if task.done():
                break
            held, sent = await _tick(search_id, user, pkey, attempt, sent)
            if not held:
                log.warning("load: its lease lapsed; waiters run the search")
                await _cancel(attempt)
                task.cancel()
                await asyncio.gather(task, return_exceptions=True)
                return
        columns, rows, truncated, fingerprint = task.result()
    except asyncio.CancelledError:
        await _cancel(attempt)
        task.cancel()
        await _finish(search_id, user, pkey, ABANDONED)
        raise
    except trino_client.ClientDisconnected:
        await _finish(search_id, user, pkey, CANCELLED)
        return
    except Exception as exc:
        if attempt.cancelled:
            await _finish(search_id, user, pkey, CANCELLED)
        elif trino_client.is_user_error(exc):
            log.warning("load: the search's SQL failed", exc_info=True)
            await _finish(search_id, user, pkey, FAILED, error=str(exc))
        else:
            log.warning("load: the search failed; waiters run it", exc_info=True)
            await _finish(search_id, user, pkey, ABANDONED)
        return
    finally:
        progress.drop_first(pkey)
    try:
        # From the final result, so chat's sample matches the viewer's rows even
        # when an earlier attempt shared its own.
        await _put(
            _key(search_id, "first"),
            {
                "columns": columns,
                "rows": rows[:FIRST_ROWS],
                "fingerprint": fingerprint,
            },
            _KEEP_SECONDS,
        )
        blob = await asyncio.to_thread(
            cache._encode,
            {
                "columns": columns,
                "rows": cache.pack_rows(columns, rows),
                "truncated": truncated,
                "fingerprint": fingerprint,
            },
        )
        await cache._valkey_client().set(
            _key(search_id, "rows"), blob, ex=_KEEP_SECONDS
        )
    except Exception:
        log.warning("load: cannot share the result", exc_info=True)
        await _finish(search_id, user, pkey, ABANDONED)
        return
    await _finish(search_id, user, pkey, DONE)


async def _tick(
    search_id: str, user: str, pkey: str, attempt: Attempt, sent: Any
) -> tuple[bool, Any]:
    """Renew the lease, share progress and the current attempt's first rows,
    and act on a cancel. False once the lease has lapsed."""
    try:
        if await _get(_key(search_id, "cancel")) and not attempt.cancelled:
            await _cancel(attempt)
        if not await _put(
            _key(search_id, "state"),
            {"status": RUNNING, "user": user},
            _LEASE_SECONDS,
            xx=True,
        ):
            return False, sent
        stats = progress.get(pkey)
        if stats:
            await _put(_key(search_id, "progress"), stats, _KEEP_SECONDS)
        first = progress.first(pkey)
        if first is not sent:
            shared = None
            if first is not None:
                columns, raw = first
                shared = {
                    "columns": columns,
                    "rows": [
                        {c: trino_client._normalize(v) for c, v in zip(columns, r)}
                        for r in raw
                    ],
                    "fingerprint": attempt.fingerprint,
                }
            await _put(_key(search_id, "first"), shared, _KEEP_SECONDS)
            sent = first
    except Exception:
        log.warning("load: cannot share progress", exc_info=True)
    return True, sent


async def _finish(
    search_id: str, user: str, pkey: str, status: str, error: str = ""
) -> None:
    try:
        stats = progress.get(pkey)
        if stats:
            await _put(_key(search_id, "progress"), stats, _KEEP_SECONDS)
        await _put(
            _key(search_id, "state"),
            {"status": status, "user": user, "error": error},
            _KEEP_SECONDS,
            xx=True,
        )
    except Exception:
        log.warning("load: cannot record the load's end", exc_info=True)


async def _state(search_id: str, user: str) -> dict[str, Any] | None:
    try:
        state = await _get(_key(search_id, "state"))
    except Exception:
        log.warning("load: cannot read the load's state", exc_info=True)
        return None
    if not state or state.get("user") != user:
        return None
    return state


async def _until(
    check: Callable[[], Awaitable[Any]],
    receive: Callable[[], Awaitable[Any]] | None,
) -> Any:
    """Poll `check` until it returns something other than None. With `receive`,
    a client disconnect stops the wait with ClientDisconnected."""

    async def poll() -> Any:
        while True:
            result = await check()
            if result is not None:
                return result
            await asyncio.sleep(_TICK_SECONDS / 2)

    if receive is None:
        return await poll()
    waiter = asyncio.ensure_future(poll())
    watcher = asyncio.ensure_future(trino_client._wait_for_disconnect(receive))
    try:
        done, _ = await asyncio.wait(
            {waiter, watcher}, return_when=asyncio.FIRST_COMPLETED
        )
    finally:
        watcher.cancel()
        if not waiter.done():
            waiter.cancel()
    if waiter in done:
        return waiter.result()
    raise trino_client.ClientDisconnected


_NOTHING = object()


async def wait_rows(
    search_id: str,
    user: str,
    receive: Callable[[], Awaitable[Any]],
) -> dict[str, Any] | None:
    """The shared load's result for the viewer: columns, packed rows and
    whether they were cut, or None when there is no usable load, so the caller
    runs the search itself. The result is used only under the permissions it
    was read with. A viewer that goes away while waiting stops the load, as
    Cancel did when the viewer ran the search."""

    async def check() -> Any:
        state = await _state(search_id, user)
        status = state["status"] if state else None
        if status == FAILED:
            raise LoadFailed(state.get("error") or "the search failed")
        if status == RUNNING:
            return None
        if status != DONE:
            return _NOTHING
        try:
            blob = await cache._valkey_client().get(_key(search_id, "rows"))
        except Exception:
            log.warning("load: cannot read the shared rows", exc_info=True)
            return _NOTHING
        if blob is None:
            return _NOTHING
        current = await cache._fingerprint(user)
        value = await asyncio.to_thread(cache._decode, blob)
        if current is None or value.get("fingerprint") != current[0]:
            return _NOTHING
        return value

    try:
        result = await _until(check, receive)
    except trino_client.ClientDisconnected:
        await cancel(search_id)
        raise
    return None if result is _NOTHING else result


async def wait_first(
    search_id: str, user: str, receive: Callable[[], Awaitable[Any]]
) -> dict[str, Any] | None:
    """The shared load's first rows for chat's sample, as soon as they exist:
    columns and up to FIRST_ROWS rows. None when there is no usable load."""

    async def check() -> Any:
        state = await _state(search_id, user)
        if state is None or state["status"] == ABANDONED:
            return _NOTHING
        if state["status"] == FAILED:
            raise LoadFailed(state.get("error") or "the search failed")
        try:
            if state["status"] == CANCELLED or await _get(_key(search_id, "cancel")):
                raise LoadCancelled
            first = await _get(_key(search_id, "first"))
        except LoadCancelled:
            raise
        except Exception:
            log.warning("load: cannot read the first rows", exc_info=True)
            return _NOTHING
        if first is None:
            return _NOTHING if state["status"] == DONE else None
        current = await cache._fingerprint(user)
        if current is None or first.get("fingerprint") != current[0]:
            return _NOTHING
        return first

    result = await _until(check, receive)
    return None if result is _NOTHING else result


async def get_progress(search_id: str, user: str) -> dict[str, Any] | None:
    """The shared load's latest progress, for the viewer's loading line."""
    if await _state(search_id, user) is None:
        return None
    try:
        return await _get(_key(search_id, "progress"))
    except Exception:
        return None


async def cancel(search_id: str) -> None:
    try:
        await _put(_key(search_id, "cancel"), True, _KEEP_SECONDS)
    except Exception:
        log.warning("load: cannot ask the load to stop", exc_info=True)
