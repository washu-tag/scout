"""What processing keeps in Postgres: each launch made from Data Explorer with its bulk launches,
and which launches each user was told had ended, claimed so several tabs or a restart tell them
once."""

from collections.abc import Awaitable, Callable
from uuid import uuid4

from psycopg.types.json import Jsonb

from .db import Database

# How long a claim on a notice holds without the notice being sent: longer than a send can take.
CLAIM_SECONDS = 300


# The run_notices row that says a user's notices were checked before; no launch has this key.
CHECKED = "~checked"


class Launches:
    """Each launch made from Data Explorer (a Run, a worklist launch or a rerun): its bulk launches,
    one per project, with how many targets XNAT took in each, who made it and when."""

    def __init__(self, db: Database):
        self.db = db

    async def add(
        self, made: str | None, username: str, launch_id: str, taken: int
    ) -> str:
        """Records one bulk launch of a launch and the targets XNAT took in it, starting the
        launch where `made` is None, and returns the launch's ID."""
        async with self.db.connection() as conn:
            if made is None:
                made = str(uuid4())
                await conn.execute(
                    "INSERT INTO launches (id, username, launch_ids, taken)"
                    " VALUES (%s, %s, %s, %s)",
                    (made, username, [launch_id], Jsonb({launch_id: taken})),
                )
            else:
                await conn.execute(
                    "UPDATE launches SET launch_ids = array_append(launch_ids, %s),"
                    " taken = taken || %s WHERE id = %s",
                    (launch_id, Jsonb({launch_id: taken}), made),
                )
        return made

    async def of(self, launch_ids: list[str]) -> dict[str, dict]:
        """The launch from Data Explorer each of these bulk launches was made in, where one was:
        its ID, bulk launches, who made it and when."""
        async with self.db.connection() as conn:
            rows = await (
                await conn.execute(
                    "SELECT id, username, launched_at, launch_ids, taken FROM launches"
                    " WHERE launch_ids && %s",
                    (list(launch_ids),),
                )
            ).fetchall()
        wanted = set(launch_ids)
        return {
            launch: {
                "id": str(r["id"]),
                "username": r["username"],
                "at": r["launched_at"],
                "launchIds": sorted(r["launch_ids"]),
                "taken": r["taken"],
            }
            for r in rows
            for launch in r["launch_ids"]
            if launch in wanted
        }


def recorder(
    launches: Launches, username: str
) -> Callable[[str, int], Awaitable[None]]:
    """What records one launch's bulk launches as XNAT answers each."""
    made = None

    async def answered(launch_id: str, taken: int) -> None:
        nonlocal made
        made = await launches.add(made, username, launch_id, taken)

    return answered


class RunNotices:
    def __init__(self, db: Database):
        self.db = db

    async def first_check(self, username: str) -> bool:
        """Whether this is the user's first check for notices, recorded once across every tab and
        replica."""
        async with self.db.connection() as conn:
            row = await (
                await conn.execute(
                    "INSERT INTO run_notices (username, launch, sent_at) VALUES (%s, %s, now())"
                    " ON CONFLICT (username, launch) DO NOTHING RETURNING launch",
                    (username, CHECKED),
                )
            ).fetchone()
        return row is not None

    async def mark_told(self, username: str, launches: list[str]) -> None:
        """Records these launches as told without telling the user of them."""
        async with self.db.connection() as conn, conn.cursor() as cur:
            await cur.executemany(
                "INSERT INTO run_notices (username, launch, sent_at) VALUES (%s, %s, now())"
                " ON CONFLICT (username, launch) DO UPDATE"
                " SET sent_at = coalesce(run_notices.sent_at, now())",
                [(username, launch) for launch in launches],
            )

    async def told(self, username: str, launches: list[str]) -> set[str]:
        """Which of these launches the user was already told had ended."""
        async with self.db.connection() as conn:
            rows = await (
                await conn.execute(
                    "SELECT launch FROM run_notices WHERE username = %s AND launch = ANY(%s)"
                    " AND sent_at IS NOT NULL",
                    (username, launches),
                )
            ).fetchall()
        return {r["launch"] for r in rows}

    async def claim(self, username: str, launch: str) -> bool:
        """Takes the notice for one launch, once across every tab and replica, until it is
        sent or released, or for CLAIM_SECONDS should the claimant stop before either.
        """
        async with self.db.connection() as conn:
            row = await (
                await conn.execute(
                    "INSERT INTO run_notices (username, launch) VALUES (%s, %s)"
                    " ON CONFLICT (username, launch) DO UPDATE SET claimed_at = now()"
                    " WHERE run_notices.sent_at IS NULL"
                    " AND run_notices.claimed_at < now() - make_interval(secs => %s)"
                    " RETURNING launch",
                    (username, launch, CLAIM_SECONDS),
                )
            ).fetchone()
        return row is not None

    async def sent(self, username: str, launch: str) -> None:
        async with self.db.connection() as conn:
            await conn.execute(
                "UPDATE run_notices SET sent_at = now() WHERE username = %s AND launch = %s",
                (username, launch),
            )

    async def refused(self, username: str, launch: str) -> int:
        """Counts a refusal of a claimed notice, which may be claimed again at once, and says how
        many there have been."""
        async with self.db.connection() as conn:
            row = await (
                await conn.execute(
                    "UPDATE run_notices SET failures = failures + 1,"
                    " claimed_at = now() - make_interval(secs => %s)"
                    " WHERE username = %s AND launch = %s AND sent_at IS NULL"
                    " RETURNING failures",
                    (CLAIM_SECONDS + 1, username, launch),
                )
            ).fetchone()
        return row["failures"] if row else 0

    async def release(self, username: str, launch: str) -> None:
        """Ends the claim on a notice not sent, keeping its count of refusals."""
        async with self.db.connection() as conn:
            await conn.execute(
                "UPDATE run_notices SET claimed_at = now() - make_interval(secs => %s)"
                " WHERE username = %s AND launch = %s AND sent_at IS NULL",
                (CLAIM_SECONDS + 1, username, launch),
            )
