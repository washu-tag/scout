"""Query-result cache in Valkey (#806).

A key covers the user, zone and query plus the user's permissions fingerprint from OPA
(their bundle record and the policy revision) and the Delta version of every
table the query reads, so a permission, policy or data change makes older
entries unreachable and the TTL removes them. Trino's planner names the input
tables (`EXPLAIN (TYPE IO)`, which sees through views); a query reading anything
outside the Delta catalog has no version to key on and runs uncached. Versions
are read as Report Viewer's own identity, which OPA exempts from row filters on
`$history` tables only, so every user's searches key on the same real versions.

OPA's replicas each poll the user bundle on their own, and are replaced one at
a time on a policy change, so Trino's decisions may come from a replica that
differs from the one a fingerprint is read from. Every replica is therefore
asked: the cache is used only when they all agree on the user's hash, and a
result is stored only if they also agree on the bundle's publish time and it was
already `cache_bundle_age_seconds` old when the query started, longer than OPA's
polling delay.

Off unless `valkey_url` and `opa_url` are set and `cache_ttl_seconds` is
positive. Any Valkey, OPA or Trino failure here means running uncached, never a
request error.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import math
import socket
import time
import zlib
from collections import OrderedDict
from dataclasses import dataclass
from typing import Any
from urllib.parse import urlsplit

import httpx
import redis.asyncio as redis
import sqlglot
from sqlglot import exp
from sqlglot.tokens import TokenType

from . import metrics, trino_client
from .config import settings
from .evidence import DIALECT
from .logging_setup import scrub_for_log

log = logging.getLogger(__name__)

# Bump the version when the stored encoding changes; old entries expire unread.
_PREFIX = "rv:v1:"

_valkey: redis.Redis | None = None
_opa: httpx.AsyncClient | None = None
# Detached so neither a write nor a table or version lookup holds up a response
# or its connection.
_pending: set[asyncio.Task] = set()

# SQL -> (its input tables, when looked up). Tables are None when the lookup
# failed or one can't be versioned; either is retried once the refresh interval
# passes. A query's tables change only if a view over them is redefined.
# Bounded, least recently used out.
_TABLES_MAX = 1024
_Table = tuple[str, str, str]  # catalog, schema, table
_tables: OrderedDict[str, tuple[tuple[_Table, ...] | None, float]] = OrderedDict()
_resolving: dict[str, asyncio.Task] = {}
# Table -> its version, shared by every query reading the table, and when each
# table was last looked up, successfully or not.
_versions: dict[_Table, str] = {}
_checked: dict[_Table, float] = {}
# When each version was last read successfully. A timer re-reads them all every
# refresh interval, busy or idle; one older than a few intervals means those
# reads are failing, and isn't trusted, since its table may have moved since.
_read_at: dict[_Table, float] = {}
_refresher: asyncio.Task | None = None
_refreshing: set[_Table] = set()

# Startup read of every table's version, so a search is cacheable from its first
# run. Readiness waits for it, but only up to cache_warm_up_seconds.
_warm_up: asyncio.Task | None = None
_warm_up_started = 0.0


@dataclass
class Lookup:
    op: str
    user: str
    sql: str = ""
    parts: tuple[Any, ...] = ()
    # None when the key isn't known yet, or this request runs uncached (cache off
    # or a dependency unavailable).
    digest: str | None = None
    fingerprint: str | None = None
    published_ms: int | None = None
    # The table versions known at lookup when the key couldn't be built yet: read
    # before the query started, so safe to key a write on once its tables are known.
    known: dict[_Table, str] | None = None
    # Whether every OPA replica had the user bundle when the query started.
    settled: bool = False
    value: Any = None

    @property
    def key(self) -> str | None:
        return None if self.digest is None else _key(self.op, self.digest)


def _key(op: str, digest: str) -> str:
    return f"{_PREFIX}{op}:{digest}"


def enabled() -> bool:
    return bool(settings.valkey_url and settings.opa_url) and (
        settings.cache_ttl_seconds > 0
    )


def _valkey_client() -> redis.Redis:
    global _valkey
    if _valkey is None:
        _valkey = redis.from_url(
            settings.valkey_url,
            username=settings.valkey_username or None,
            password=settings.valkey_password or None,
            socket_timeout=settings.valkey_timeout_seconds,
            socket_connect_timeout=settings.valkey_timeout_seconds,
        )
    return _valkey


def _opa_client() -> httpx.AsyncClient:
    global _opa
    if _opa is None:
        _opa = httpx.AsyncClient(
            base_url=settings.opa_url, timeout=settings.opa_timeout_seconds
        )
    return _opa


async def aclose() -> None:
    """Drop pending work (a lost write only costs a later miss) and close."""
    global _valkey, _opa, _refresher
    if _refresher is not None:
        _refresher.cancel()
        await asyncio.wait([_refresher])
        _refresher = None
    for task in list(_pending):
        task.cancel()
    await wait_pending()
    if _valkey is not None:
        await _valkey.aclose()
        _valkey = None
    if _opa is not None:
        await _opa.aclose()
        _opa = None


async def _fingerprint(user: str) -> tuple[str, int | None] | None:
    """The user's permissions hash, and when the user bundle behind it was
    published (epoch ms), as every OPA replica sees them, since Trino may get
    its decisions from any of them. None if a replica can't be asked or they
    disagree on the hash; the publish time is None if they disagree on it, so
    nothing is stored until they've all caught up."""
    try:
        urls = await _opa_replicas()
        if not urls:
            raise RuntimeError("no OPA replicas resolved")
        answers = await asyncio.gather(*(_ask_replica(url, user) for url in urls))
    except Exception:
        log.warning("cache: OPA fingerprint unavailable", exc_info=True)
        return None
    hashes = {h for h, _ in answers}
    if len(hashes) != 1:
        return None
    published = {p for _, p in answers}
    return hashes.pop(), published.pop() if len(published) == 1 else None


async def _opa_replicas() -> list[str]:
    if not settings.opa_replicas_host:
        return [settings.opa_url]
    port = urlsplit(settings.opa_url).port or 8181
    infos = await asyncio.get_running_loop().getaddrinfo(
        settings.opa_replicas_host, port, type=socket.SOCK_STREAM
    )
    hosts = sorted({info[4][0] for info in infos})
    return [f"http://[{h}]:{port}" if ":" in h else f"http://{h}:{port}" for h in hosts]


async def _ask_replica(url: str, user: str) -> tuple[str, int | None]:
    resp = await _opa_client().post(
        f"{url}/v1/data/scout/cache_fingerprint", json={"input": {"user": user}}
    )
    resp.raise_for_status()
    result = resp.json()["result"]
    return result["hash"], result.get("published_ms")


def _spawn(coro: Any) -> asyncio.Task:
    task = asyncio.create_task(coro)
    _pending.add(task)
    task.add_done_callback(_pending.discard)
    return task


def _data_version(user: str, sql: str, zone: str) -> str | None:
    """The versions of `sql`'s input tables, from what's already known; anything
    missing or stale is looked up in the background, so no request waits on it.
    None while a lookup is outstanding or when the query can't be versioned."""
    now = time.monotonic()
    tables, resolved_at = _tables.get(sql, (None, -math.inf))
    if sql in _tables:
        _tables.move_to_end(sql)
    if tables is None:
        retry = now - resolved_at > settings.cache_version_refresh_seconds
        if retry and sql not in _resolving:
            _resolving[sql] = _spawn(_resolve_tables(user, sql, zone))
        return None
    # The timer keeps versions already read fresh; only never-read ones (or ones
    # whose first read failed) are fetched here.
    unread = [
        t
        for t in tables
        if t not in _read_at
        and t not in _refreshing
        and now - _checked.get(t, -math.inf) > settings.cache_version_refresh_seconds
    ]
    if unread:
        _refreshing.update(unread)
        _spawn(_refresh_versions(unread))
    return _version_of(tables, _trusted_versions(now))


async def _learn_tables(user: str, sql: str, zone: str) -> None:
    """Resolve `sql`'s input tables now, unless they're known or a recent
    attempt failed; joins a resolution already under way."""
    tables, resolved_at = _tables.get(sql, (None, -math.inf))
    if tables is not None:
        return
    task = _resolving.get(sql)
    if task is None:
        if time.monotonic() - resolved_at <= settings.cache_version_refresh_seconds:
            return
        task = _resolving[sql] = _spawn(_resolve_tables(user, sql, zone))
    await asyncio.wait([task])


def _trusted_versions(now: float) -> dict[_Table, str]:
    max_age = 3 * settings.cache_version_refresh_seconds
    return {
        t: v
        for t, v in _versions.items()
        if now - _read_at.get(t, -math.inf) <= max_age
    }


def _version_of(tables: tuple[_Table, ...], versions: dict[_Table, str]) -> str | None:
    if any(t not in versions for t in tables):
        return None
    return json.dumps([[*t, versions[t]] for t in tables])


def _explainable(sql: str) -> str:
    """`sql` with each bound parameter replaced by an empty ID list. The only
    parameter Report Viewer binds is an uploaded ID array (`contains(?, col)`),
    and its value can't change which tables a query reads."""
    tokens = sqlglot.tokenize(sql, dialect=DIALECT)
    for t in reversed([t for t in tokens if t.token_type == TokenType.PLACEHOLDER]):
        sql = f"{sql[:t.start]}CAST(ARRAY[] AS array(varchar)){sql[t.end + 1:]}"
    return sql


async def _resolve_tables(user: str, sql: str, zone: str) -> None:
    tables = None
    try:
        # safe: sql is this user's own saved search, which /rows also runs as
        # them; EXPLAIN only plans it, and OPA is the AuthZ boundary
        # nosemgrep: python.sqlalchemy.security.sqlalchemy-execute-raw-query.sqlalchemy-execute-raw-query
        _cols, rows = await trino_client.execute(
            f"EXPLAIN (TYPE IO, FORMAT JSON) {_explainable(sql)}", user=user, zone=zone
        )
        plan = json.loads(next(iter(rows[0].values())))
        names: set[_Table] = set()
        for info in plan.get("inputTableColumnInfos", []):
            table = info["table"]
            names.add(
                (
                    table["catalog"],
                    table["schemaTable"]["schema"],
                    table["schemaTable"]["table"],
                )
            )
        if all(catalog == settings.trino_catalog for catalog, _, _ in names):
            tables = tuple(sorted(names))
    except Exception:
        log.warning("cache: input tables unavailable", exc_info=True)
    finally:
        _tables[sql] = (tables, time.monotonic())
        _tables.move_to_end(sql)
        if len(_tables) > _TABLES_MAX:
            _tables.popitem(last=False)
        _resolving.pop(sql, None)
    new = [t for t in tables or () if t not in _versions and t not in _refreshing]
    if new:
        _refreshing.update(new)
        await _refresh_versions(new)


def _quote(name: str) -> str:
    return '"' + name.replace('"', '""') + '"'


async def _refresh_versions(tables: list[_Table], quiet: bool = False) -> bool:
    def history(i: int, table: _Table) -> str:
        catalog, schema, name = table
        return (
            f"SELECT {i} AS i, max(version) AS version, max(timestamp) AS ts "
            f"FROM {_quote(catalog)}.{_quote(schema)}.{_quote(name + '$history')}"
        )

    try:
        _cols, rows = await trino_client.execute(
            " UNION ALL ".join(history(i, t) for i, t in enumerate(tables))
        )
        # Every Delta table has a commit, so no history means the read was
        # filtered, and a version recorded from it would never change.
        now = time.monotonic()
        for row in rows:
            if row["version"] is not None:
                _versions[tables[row["i"]]] = f"{row['version']}:{row['ts']}"
                _read_at[tables[row["i"]]] = now
    except Exception:
        if not quiet:
            log.warning("cache: input-table version refresh failed", exc_info=True)
        return False
    finally:
        now = time.monotonic()
        for t in tables:
            _checked[t] = now
        _refreshing.difference_update(tables)
    return True


def start_warm_up() -> None:
    global _warm_up, _warm_up_started, _refresher
    if enabled():
        _warm_up_started = time.monotonic()
        _warm_up = _spawn(_read_all_versions())
        _refresher = asyncio.create_task(_refresh_loop())


async def _refresh_loop() -> None:
    while True:
        await asyncio.sleep(settings.cache_version_refresh_seconds)
        await _refresh_read_versions()


async def _refresh_read_versions() -> None:
    """Re-read every version read before, in one query; if that fails (a table
    gone, say), one query per table, so one bad table can't stall the rest."""
    tables = [t for t in _read_at if t not in _refreshing]
    if not tables:
        return
    _refreshing.update(tables)
    if await _refresh_versions(tables, quiet=True):
        return
    limit = asyncio.Semaphore(8)

    async def one(table: _Table) -> None:
        async with limit:
            _refreshing.add(table)
            await _refresh_versions([table])

    await asyncio.gather(*(one(t) for t in tables))


def warmed_up() -> bool:
    """Whether the startup read has finished, failed, or run out of time."""
    return (
        _warm_up is None
        or _warm_up.done()
        or time.monotonic() - _warm_up_started > settings.cache_warm_up_seconds
    )


async def _read_all_versions() -> None:
    """The version of every table in the configured schema, plus the tables its
    views read, which covers tables hidden from listing (the patient mapping).
    One query per table, since the schema also lists Spark views that have no
    Delta history and would fail a combined query."""
    catalog, schema = settings.trino_catalog, settings.trino_schema
    try:
        _cols, rows = await trino_client.execute(
            f"SELECT table_name FROM {_quote(catalog)}.information_schema.tables "
            "WHERE table_schema = ? AND table_type = 'BASE TABLE'",
            params=[schema],
        )
        _cols, views = await trino_client.execute(
            f"SELECT view_definition FROM {_quote(catalog)}.information_schema.views "
            "WHERE table_schema = ?",
            params=[schema],
        )
    except Exception:
        log.warning("cache: table list unavailable; starting cold", exc_info=True)
        return
    tables = {(catalog, schema, r["table_name"]) for r in rows}
    for v in views:
        tables |= _view_tables(v["view_definition"] or "", catalog, schema)
    limit = asyncio.Semaphore(8)

    async def one(table: _Table) -> None:
        async with limit:
            await _refresh_versions([table], quiet=True)

    await asyncio.gather(*(one(t) for t in sorted(tables)))
    log.info("cache: read %d of %d table versions", len(_versions), len(tables))


def _view_tables(definition: str, catalog: str, schema: str) -> set[_Table]:
    """The tables a view's SQL names, in this catalog, less its CTEs."""
    try:
        tree = sqlglot.parse_one(definition, dialect=DIALECT)
    except Exception:
        return set()
    ctes = {cte.alias_or_name for cte in tree.find_all(exp.CTE)}
    found = set()
    for t in tree.find_all(exp.Table):
        name = (t.catalog or catalog, t.db or schema, t.name)
        if name[0] == catalog and not (not t.db and t.name in ctes):
            found.add(name)
    return found


def _digest(*parts: Any) -> str:
    raw = json.dumps(parts, separators=(",", ":"), default=str)
    return hashlib.sha256(raw.encode()).hexdigest()


def pack_rows(columns: list[str], rows: list[dict[str, Any]]) -> list[list[Any]]:
    return [[r.get(c) for c in columns] for r in rows]


def unpack_rows(columns: list[str], rows: list[list[Any]]) -> list[dict[str, Any]]:
    return [dict(zip(columns, r)) for r in rows]


def _encode(value: Any) -> bytes:
    return zlib.compress(json.dumps(value, separators=(",", ":")).encode(), 1)


def _decode(blob: bytes) -> Any:
    return json.loads(zlib.decompress(blob))


async def lookup(
    op: str,
    user: str,
    sql: str,
    *parts: Any,
    item_id: str = "",
    zone: str | None = None,
    fresh: bool = False,
) -> Lookup:
    """Find a cached result for this user's `sql` run in `zone` (None means
    `settings.trino_zone`); `parts` covers anything else the result depends on.
    Call just before running the query: whether a result may be stored depends
    on the user bundle's age at this point. A hit is logged with `item_id`,
    since it never reaches Trino or OPA's decision log.

    `fresh` is for a caller that runs the query whatever is cached and must
    store its result before answering: nothing is read, and the query's input
    tables are learned first, so the result's key is known before it runs."""
    zone = zone or settings.trino_zone
    found = Lookup(op=op, user=user, sql=sql, parts=(zone, *parts))
    if enabled():
        fingerprint = await _fingerprint(user)
        if fresh:
            await _learn_tables(user, sql, zone)
        version = _data_version(user, sql, zone)
        if fingerprint is None:
            metrics.CACHE_LOOKUPS.labels(op=op, result="unavailable").inc()
            return found
        found.fingerprint, found.published_ms = fingerprint
        found.settled = found.published_ms is not None and (
            time.time() * 1000 - found.published_ms
            >= settings.cache_bundle_age_seconds * 1000
        )
        if version is None:
            found.known = _trusted_versions(time.monotonic())
            metrics.CACHE_LOOKUPS.labels(op=op, result="cold").inc()
        else:
            found.digest = _digest(user, found.fingerprint, version, sql, *found.parts)
            if not fresh:
                found.value = await _get(op, found.key)
            if found.value is not None:
                # No SQL or uploaded IDs: either can carry patient identifiers.
                log.info(
                    "cache: hit",
                    extra={
                        "user": scrub_for_log(user),
                        "op": op,
                        "item_id": scrub_for_log(item_id),
                    },
                )
    return found


async def _digest_late(found: Lookup) -> str | None:
    """The key's digest for a lookup that couldn't build one: once the query's
    tables are known, from the versions known at lookup. None if any of them
    wasn't known then, since a version read after the query started could be
    newer than the data it read."""
    if found.digest is not None:
        return found.digest
    if found.known is None:
        return None
    task = _resolving.get(found.sql)
    if task is not None:
        await asyncio.wait([task])
    tables, _ = _tables.get(found.sql, (None, 0.0))
    version = None if tables is None else _version_of(tables, found.known)
    if version is None:
        return None
    return _digest(found.user, found.fingerprint, version, found.sql, *found.parts)


async def _get(op: str, key: str) -> Any | None:
    try:
        blob = await _valkey_client().get(key)
        value = None if blob is None else await asyncio.to_thread(_decode, blob)
    except Exception:
        log.warning("cache: read failed; running uncached", exc_info=True)
        metrics.CACHE_LOOKUPS.labels(op=op, result="error").inc()
        return None
    result = "miss" if value is None else "hit"
    metrics.CACHE_LOOKUPS.labels(op=op, result=result).inc()
    return value


def remember(found: Lookup, value: Any) -> asyncio.Task | None:
    """Store `value` under the lookup's key, unless the user bundle was too new
    when the query started for every OPA replica to have had it, or the user's
    fingerprint has changed by the time the result is written. Returns the
    write, for a caller whose next request must find it."""
    if found.digest is None and found.known is None:
        return None
    if not found.settled:
        metrics.CACHE_WRITES.labels(op=found.op, result="unsettled").inc()
        return None
    return _spawn(_put_late(found, value))


async def _put_late(found: Lookup, value: Any) -> None:
    digest = await _digest_late(found)
    if digest is None:
        metrics.CACHE_WRITES.labels(op=found.op, result="unversioned").inc()
        return
    # A bundle published while the query ran may have reached the replica Trino
    # asked, so the rows could reflect permissions other than the key's.
    if await _fingerprint(found.user) != (found.fingerprint, found.published_ms):
        metrics.CACHE_WRITES.labels(op=found.op, result="unsettled").inc()
        return
    await _put(found.op, _key(found.op, digest), value, settings.cache_ttl_seconds)


async def _put(op: str, key: str, value: Any, ttl: int) -> None:
    try:
        blob = await asyncio.to_thread(_encode, value)
        await _valkey_client().set(key, blob, ex=ttl)
    except Exception:
        log.warning("cache: write failed", exc_info=True)
        metrics.CACHE_WRITES.labels(op=op, result="error").inc()
        return
    metrics.CACHE_WRITES.labels(op=op, result="stored").inc()


async def wait_pending() -> None:
    """Let in-flight writes and lookups finish."""
    if _pending:
        await asyncio.gather(*_pending, return_exceptions=True)
