"""What processing notices keep in Postgres: each XNAT workflow's launch ID, read from XNAT once,
and which launches each user was told had ended, claimed so several tabs or a restart tell them
once."""

from .db import Database

# How long a claim on a notice holds without the notice being sent: longer than a send can take.
CLAIM_SECONDS = 300
# Longer than the Runs page looks back.
LAUNCH_IDS_KEPT_DAYS = 120


class LaunchIds:
    def __init__(self, db: Database):
        self.db = db

    async def launch_ids(self, workflows: list[str]) -> dict[str, str]:
        async with self.db.connection() as conn:
            rows = await (
                await conn.execute(
                    "SELECT workflow, launch FROM workflow_launches WHERE workflow = ANY(%s)",
                    (workflows,),
                )
            ).fetchall()
        return {r["workflow"]: r["launch"] for r in rows}

    async def keep_launch_ids(self, found: dict[str, str]) -> None:
        """Keeps launch IDs, dropping those read long before any workflow the app still asks
        about was made."""
        async with self.db.connection() as conn, conn.transaction():
            async with conn.cursor() as cur:
                await cur.executemany(
                    "INSERT INTO workflow_launches (workflow, launch) VALUES (%s, %s)"
                    " ON CONFLICT (workflow) DO NOTHING",
                    list(found.items()),
                )
            await conn.execute(
                "DELETE FROM workflow_launches WHERE read_at < now() - make_interval(days => %s)",
                (LAUNCH_IDS_KEPT_DAYS,),
            )


class RunNotices:
    def __init__(self, db: Database):
        self.db = db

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
