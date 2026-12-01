"""Finds the patient IDs the lake links to a PatientID."""

import asyncio
import json
import time
from collections.abc import Awaitable, Callable, Sequence
from pathlib import Path
from typing import Any, Protocol

from .metrics import LAKE_QUERY_DURATION
from .patient_ids import normalize


class AmbiguousPatient(Exception):
    """The PatientID matches more than one lake patient."""


class LakeUnavailable(Exception):
    """The lake couldn't answer, so no label may be created."""


class Resolver(Protocol):
    async def linked_ids(self, patient_id: str) -> frozenset[str]:
        """IDs the lake links to `patient_id`, possibly including it; empty for an
        unknown or inconsistent patient."""


LINKED_IDS_SQL = """
SELECT scout_patient_id, bool_and(consistent), max(mpi), max(epic_mrn)
FROM delta.app_views.patient_id_links
WHERE scout_patient_id IN (
    SELECT scout_patient_id
    FROM delta.app_views.patient_id_links
    WHERE mpi = ? OR epic_mrn = ?
)
GROUP BY scout_patient_id
LIMIT 2
"""

# Returns a query's rows. Once cancelled, it cancels the query and returns only when
# the query has stopped.
Query = Callable[[str, Sequence[Any]], Awaitable[list[tuple]]]


class TrinoResolver:
    """Runs at most `max_concurrent` lookups at once, and turns lookups away while
    `max_waiting` wait for a turn. A lookup's timeout includes its wait."""

    def __init__(
        self,
        query: Query,
        max_concurrent: int = 4,
        max_waiting: int = 16,
        lookup_timeout: float = 20.0,
    ) -> None:
        self._query = query
        self._turns = asyncio.Semaphore(max_concurrent)
        self._max_waiting = max_waiting
        self._waiting = 0
        self._lookup_timeout = lookup_timeout

    async def linked_ids(self, patient_id: str) -> frozenset[str]:
        try:
            async with asyncio.timeout(self._lookup_timeout):
                rows = await self._lookup([patient_id, patient_id])
        except TimeoutError as exc:
            raise LakeUnavailable from exc
        if len(rows) > 1:
            raise AmbiguousPatient
        if not rows:
            return frozenset()
        _, consistent, mpi, epic_mrn = rows[0]
        if not consistent:
            return frozenset()
        return frozenset(i for i in (mpi, epic_mrn) if i)

    async def _lookup(self, params: Sequence[Any]) -> list[tuple]:
        if self._turns.locked() and self._waiting >= self._max_waiting:
            raise LakeUnavailable
        self._waiting += 1
        try:
            await self._turns.acquire()
        finally:
            self._waiting -= 1
        # The turn outlasts a caller that gives up, until the query stops.
        query = asyncio.ensure_future(self._timed(LINKED_IDS_SQL, params))
        query.add_done_callback(lambda _: self._turns.release())
        try:
            return await asyncio.shield(query)
        finally:
            query.cancel()

    async def _timed(self, sql: str, params: Sequence[Any]) -> list[tuple]:
        start = time.monotonic()
        result = "error"
        try:
            rows = await self._query(sql, params)
            result = "ok"
            return rows
        except Exception as exc:
            raise LakeUnavailable from exc
        finally:
            LAKE_QUERY_DURATION.labels(result=result).observe(time.monotonic() - start)


class FixtureResolver:
    """Reads linked-ID groups from a JSON file, for testing without a lake.

    The file holds `{"patients": [["<id>", ...], ...], "unavailable": false}`, one
    list of IDs per patient. It's re-read on every lookup, so edits apply at once;
    `"unavailable": true` makes every lookup fail as if the lake were down.
    """

    def __init__(self, path: Path) -> None:
        self._path = path

    def _groups(self) -> list[frozenset[str]]:
        try:
            data = json.loads(self._path.read_text())
            if data.get("unavailable"):
                raise LakeUnavailable
            return [
                frozenset(normalize(str(i)) for i in group)
                for group in data.get("patients", [])
            ]
        except (OSError, ValueError, AttributeError, TypeError) as exc:
            raise LakeUnavailable from exc

    async def linked_ids(self, patient_id: str) -> frozenset[str]:
        matches = [g for g in self._groups() if patient_id in g]
        if len(matches) > 1:
            raise AmbiguousPatient
        return matches[0] if matches else frozenset()
