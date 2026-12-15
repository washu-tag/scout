"""What processing keeps in Postgres: each launch made from Data Explorer with its bulk launches,
and which launches each user was told had ended, claimed so several tabs or a restart tell them
once."""

import logging
from uuid import uuid4

from psycopg.types.json import Jsonb

from .db import OUTAGES, Database

logger = logging.getLogger(__name__)

# How long a claim on a notice holds without the notice being sent: longer than a send can take.
CLAIM_SECONDS = 300


# The run_notices row that says a user's notices were checked before; no launch has this key.
CHECKED = "~checked"


# A project's answer once settled without one: no bulk launch, no target taken.
_NONE = '{"launch": "", "taken": 0}'
# The projects of a launch with each one still to answer settled as taking nothing.
_SETTLED = (
    "(SELECT coalesce(jsonb_object_agg(key, CASE WHEN value = 'null'::jsonb"
    f" THEN '{_NONE}'::jsonb ELSE value END), '{{}}'::jsonb) FROM jsonb_each(projects))"
)
_UNANSWERED = "EXISTS (SELECT 1 FROM jsonb_each(projects) WHERE value = 'null'::jsonb)"


class Launches:
    """Each launch made from Data Explorer (a Run, a worklist launch or a rerun): the projects it
    goes to, each one's bulk launch and how many targets XNAT took in it once it answers, who made
    it and when."""

    def __init__(self, db: Database):
        self.db = db

    async def begin(self, username: str, projects: list[str]) -> str:
        """Records a launch before its first bulk launch goes to XNAT, every project still to
        answer, and returns its ID."""
        made = str(uuid4())
        async with self.db.connection() as conn:
            await conn.execute(
                "INSERT INTO launches (id, username, projects) VALUES (%s, %s, %s)",
                (made, username, Jsonb(dict.fromkeys(projects))),
            )
        return made

    async def answer(self, made: str, project: str, launch_id: str, taken: int) -> None:
        """Records a project's answer: its bulk launch ('' where XNAT refused the project) and
        how many targets XNAT took in it."""
        async with self.db.connection() as conn:
            await conn.execute(
                "UPDATE launches SET projects = jsonb_set(projects, ARRAY[%s], %s),"
                " launch_ids = CASE WHEN %s = '' THEN launch_ids"
                " ELSE array_append(launch_ids, %s) END WHERE id = %s",
                (
                    project,
                    Jsonb({"launch": launch_id, "taken": taken}),
                    launch_id,
                    launch_id,
                    made,
                ),
            )

    async def close(self, made: str) -> None:
        """Settles a launch's projects still to answer as taking nothing."""
        async with self.db.connection() as conn:
            await conn.execute(
                f"UPDATE launches SET projects = {_SETTLED} WHERE id = %s", (made,)
            )

    async def close_all(self) -> None:
        """Settles every launch a stopped process left with projects still to answer. Only one
        process runs the app, so none is mid-launch as it starts."""
        async with self.db.connection() as conn:
            await conn.execute(
                f"UPDATE launches SET projects = {_SETTLED} WHERE {_UNANSWERED}"
            )

    @staticmethod
    def _shown(row: dict) -> dict:
        answered = [a for a in row["projects"].values() if a]
        return {
            "id": str(row["id"]),
            "username": row["username"],
            "at": row["launched_at"],
            "launchIds": sorted(a["launch"] for a in answered if a["launch"]),
            "taken": {a["launch"]: a["taken"] for a in answered if a["launch"]},
            "pending": len(answered) < len(row["projects"]),
            "projects": row["projects"],
        }

    async def recent(self, username: str, days: int) -> list[dict]:
        """The user's launches of the last `days` days they weren't told had ended, as `of` gives
        each."""
        async with self.db.connection() as conn:
            rows = await (
                await conn.execute(
                    "SELECT id, username, launched_at, projects FROM launches l"
                    " WHERE username = %s AND launched_at > now() - make_interval(days => %s)"
                    " AND NOT EXISTS (SELECT 1 FROM run_notices n WHERE n.username = l.username"
                    " AND n.launch = l.id::text AND n.sent_at IS NOT NULL)",
                    (username, days),
                )
            ).fetchall()
        return [self._shown(r) for r in rows]

    async def of(self, launch_ids: list[str]) -> dict[str, dict]:
        """The launch from Data Explorer each of these bulk launches was made in, where one was:
        its ID, bulk launches, how many targets XNAT took in each, whether a project is still to
        answer, each project's answer (null until it answers), who made it and when."""
        async with self.db.connection() as conn:
            rows = await (
                await conn.execute(
                    "SELECT id, username, launched_at, projects FROM launches"
                    " WHERE launch_ids && %s",
                    (list(launch_ids),),
                )
            ).fetchall()
        wanted = set(launch_ids)
        out = {}
        for r in rows:
            shown = self._shown(r)
            out.update({x: shown for x in shown["launchIds"] if x in wanted})
        return out


class Mine:
    """One user's launches from Data Explorer of the last `days` days, for the notice check."""

    def __init__(self, launches: Launches, username: str, days: int):
        self.launches, self.username, self.days = launches, username, days

    async def of(self, launch_ids: list[str]) -> dict[str, dict]:
        return await self.launches.of(launch_ids)

    async def recent(self) -> list[dict]:
        return await self.launches.recent(self.username, self.days)


# What a launch's answer says when its runs started but Postgres couldn't keep it.
UNRECORDED = (
    "Data Explorer couldn't record this launch, though its runs started in XNAT."
)


def unrecorded(username: str) -> None:
    logger.warning(
        "Data Explorer couldn't record a launch by %s after XNAT took it.", username
    )


class Recorder:
    """Records one launch: started before its first bulk launch, then each project's answer as
    XNAT gives it, and closed once the request ends, any project still to answer settled as
    taking nothing. Where Postgres fails after the start, it notes so once and lets the launch
    go on."""

    def __init__(self, launches: Launches, username: str):
        self.launches, self.username = launches, username
        self.made: str | None = None
        self.failed = False

    async def start(self, projects: list[str]) -> None:
        self.made = await self.launches.begin(self.username, projects)

    async def answered(self, project: str, launch_id: str, taken: int) -> None:
        if self.made is not None:
            await self._keep(self.launches.answer(self.made, project, launch_id, taken))

    async def close(self) -> None:
        if self.made is not None:
            await self._keep(self.launches.close(self.made))

    async def _keep(self, write) -> None:
        try:
            await write
        except OUTAGES:
            if not self.failed:
                unrecorded(self.username)
            self.failed = True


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
