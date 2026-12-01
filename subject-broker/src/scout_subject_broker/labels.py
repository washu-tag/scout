"""Subject-label assignment."""

import enum
import hashlib
import logging
import secrets
from dataclasses import dataclass

from psycopg import AsyncConnection
from psycopg_pool import AsyncConnectionPool

from .patient_ids import normalize
from .resolver import Resolver

log = logging.getLogger(__name__)

_LABEL_DIGITS = 8
_MAX_LABEL_ATTEMPTS = 20


class Outcome(enum.StrEnum):
    KNOWN = "known"
    LINKED = "linked"
    SPLIT = "split"
    NEW = "new"


@dataclass(frozen=True)
class Assignment:
    label: str
    outcome: Outcome


def _random_digits() -> int:
    return secrets.randbelow(10**_LABEL_DIGITS)


def _lock_key(patient_id: str) -> int:
    return int.from_bytes(
        hashlib.sha256(patient_id.encode()).digest()[:8], "big", signed=True
    )


async def _label_of(conn: AsyncConnection, patient_id: str) -> str | None:
    cur = await conn.execute(
        "SELECT subject_label FROM patient_identifier WHERE patient_id = %s",
        (patient_id,),
    )
    row = await cur.fetchone()
    return row[0] if row else None


async def _create_label(conn: AsyncConnection, prefix: str) -> str:
    for _ in range(_MAX_LABEL_ATTEMPTS):
        label = f"{prefix}{_random_digits():0{_LABEL_DIGITS}d}"
        cur = await conn.execute(
            "INSERT INTO subject_label (label) VALUES (%s) "
            "ON CONFLICT DO NOTHING RETURNING label",
            (label,),
        )
        if await cur.fetchone():
            return label
    raise RuntimeError("no unused subject label found")


async def assign(
    pool: AsyncConnectionPool, resolver: Resolver, patient_id: str, prefix: str
) -> Assignment:
    """Return the label of `patient_id`, as `patient_ids.parse` returns it, creating
    the label if needed.

    Raises the resolver's AmbiguousPatient or LakeUnavailable for a PatientID that has
    no label yet.
    """
    async with pool.connection() as conn:
        label = await _label_of(conn, patient_id)
    if label:
        return Assignment(label, Outcome.KNOWN)

    linked = {normalize(i) for i in await resolver.linked_ids(patient_id)}
    ids = sorted(({patient_id} | linked) - {""})

    async with pool.connection() as conn, conn.transaction():
        # Requests touching any of the same IDs run one after the other.
        for key in sorted({_lock_key(i) for i in ids}):
            await conn.execute("SELECT pg_advisory_xact_lock(%s)", (key,))

        label = await _label_of(conn, patient_id)
        if label:
            return Assignment(label, Outcome.KNOWN)

        cur = await conn.execute(
            "SELECT subject_label FROM patient_identifier WHERE patient_id = ANY(%s) "
            "GROUP BY subject_label ORDER BY min(created), subject_label",
            (ids,),
        )
        linked_labels = [row[0] for row in await cur.fetchall()]
        if len(linked_labels) > 1:
            log.warning(
                "linked patient IDs carry more than one label; using the earliest",
                extra={"subject_labels": linked_labels},
            )
            label, outcome = linked_labels[0], Outcome.SPLIT
        elif linked_labels:
            label, outcome = linked_labels[0], Outcome.LINKED
        else:
            label, outcome = await _create_label(conn, prefix), Outcome.NEW

        await conn.execute(
            "INSERT INTO patient_identifier (patient_id, subject_label) VALUES (%s, %s)",
            (patient_id, label),
        )
    return Assignment(label, outcome)
