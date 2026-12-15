"""What processing notices keep in Postgres: each XNAT workflow's launch ID, read from XNAT once,
and which launches each user was told had ended, claimed so several tabs or a restart tell them
once."""

from .db import Database
from .process import FAILED_READS, FAILED_READS_DAYS

# How long a claim on a notice holds without the notice being sent: longer than a send can take.
CLAIM_SECONDS = 300
# Longer than the Runs page looks back.
LAUNCH_IDS_KEPT_DAYS = 120
# A launch ID still asked about is kept on, at most once this often.
LAUNCH_IDS_RENEW_DAYS = 30


class LaunchIds:
    def __init__(self, db: Database):
        self.db = db

    async def launch_ids(self, workflows: list[str]) -> dict[str, str]:
        """The launch IDs known of these workflows; one asked about is kept another
        LAUNCH_IDS_KEPT_DAYS."""
        async with self.db.connection() as conn:
            await conn.execute(
                "UPDATE workflow_launches SET read_at = now() WHERE workflow = ANY(%s)"
                " AND read_at < now() - make_interval(days => %s)",
                (workflows, LAUNCH_IDS_RENEW_DAYS),
            )
            rows = await (
                await conn.execute(
                    "SELECT workflow, coalesce(launch, '') AS launch FROM workflow_launches"
                    " WHERE workflow = ANY(%s) AND (launch IS NOT NULL OR failures >= %s"
                    " OR first_failed_at < now() - make_interval(days => %s))",
                    (workflows, FAILED_READS, FAILED_READS_DAYS),
                )
            ).fetchall()
        return {r["workflow"]: r["launch"] for r in rows}

    async def keep_launch_ids(self, found: dict[str, str | None]) -> None:
        """Keeps launch IDs and counts failed reads, dropping those nobody asked about for
        LAUNCH_IDS_KEPT_DAYS."""
        read = [(w, launch) for w, launch in found.items() if launch is not None]
        failed = [(w,) for w, launch in found.items() if launch is None]
        async with self.db.connection() as conn, conn.transaction():
            async with conn.cursor() as cur:
                await cur.executemany(
                    "INSERT INTO workflow_launches (workflow, launch) VALUES (%s, %s)"
                    " ON CONFLICT (workflow) DO UPDATE SET launch = EXCLUDED.launch,"
                    " read_at = now()",
                    read,
                )
                await cur.executemany(
                    "INSERT INTO workflow_launches (workflow, failures, first_failed_at)"
                    " VALUES (%s, 1, now()) ON CONFLICT (workflow) DO UPDATE"
                    " SET failures = workflow_launches.failures + 1, read_at = now()"
                    " WHERE workflow_launches.launch IS NULL",
                    failed,
                )
            await conn.execute(
                "DELETE FROM workflow_launches WHERE read_at < now() - make_interval(days => %s)",
                (LAUNCH_IDS_KEPT_DAYS,),
            )


# The run_notices row that says a user's notices were checked before; no launch has this key.
CHECKED = "~checked"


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

    async def release(self, username: str, launch: str) -> None:
        async with self.db.connection() as conn:
            await conn.execute(
                "DELETE FROM run_notices WHERE username = %s AND launch = %s"
                " AND sent_at IS NULL",
                (username, launch),
            )
