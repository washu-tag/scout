"""Live Trino query progress for the SPA's loading indicator.

In-process and best-effort: a restart or a second replica is a cache miss.
"""

from __future__ import annotations

import re
import threading
import time
from typing import Any

# Finished entries keep their final totals, so this sweep is the only cleanup.
_MAX_AGE_SECONDS = 600

_lock = threading.Lock()
_entries: dict[str, dict[str, Any]] = {}
_first: dict[str, tuple[list[str], list[list[Any]]]] = {}

_FIELDS = (
    "state",
    "queued",
    "scheduled",
    "totalSplits",
    "completedSplits",
    "processedRows",
    "processedBytes",
)


# Client supplied, and it becomes a dict key, so bound the charset and length.
_TOKEN_RE = re.compile(r"[A-Za-z0-9-]{1,64}\Z")


def valid_token(token: str | None) -> str | None:
    """One token per query attempt, so a retry cannot overwrite the stats of
    the attempt it replaced."""
    return token if token and _TOKEN_RE.match(token) else None


def report(key: str, stats: dict[str, Any]) -> None:
    """Called from the Trino worker thread, so it must not block or await."""
    now = time.time()
    trimmed = {k: stats[k] for k in _FIELDS if k in stats}
    with _lock:
        for stale in [
            k for k, v in _entries.items() if now - v["at"] > _MAX_AGE_SECONDS
        ]:
            del _entries[stale]
        previous = _entries.get(key)
        if previous and "fetchedRows" in previous["stats"]:
            trimmed["fetchedRows"] = previous["stats"]["fetchedRows"]
        _entries[key] = {"at": now, "stats": trimmed}


def fetched(key: str, rows: int) -> None:
    """Result rows read so far. Trino's own counters stop moving while the
    results are read, so this is what shows that phase advancing."""
    with _lock:
        entry = _entries.get(key)
        if entry:
            entry["at"] = time.time()
            entry["stats"]["fetchedRows"] = rows


def get(key: str) -> dict[str, Any] | None:
    with _lock:
        entry = _entries.get(key)
        return dict(entry["stats"]) if entry else None


def first_rows(key: str, columns: list[str], rows: list[list[Any]]) -> None:
    """A query's first rows as read, for a caller that shares them before the
    rest arrive. Kept until `drop_first`."""
    with _lock:
        _first.setdefault(key, (columns, rows))


def first(key: str) -> tuple[list[str], list[list[Any]]] | None:
    with _lock:
        return _first.get(key)


def drop_first(key: str) -> None:
    with _lock:
        _first.pop(key, None)


def finish(key: str) -> None:
    """Keeps the terminal stats: the SPA's last poll of a running query is up to
    one poll interval short of the real totals."""
    with _lock:
        entry = _entries.get(key)
        if entry:
            entry["stats"]["done"] = True
