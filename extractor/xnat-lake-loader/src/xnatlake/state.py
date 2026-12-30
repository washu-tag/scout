"""The loader's own records, kept outside Temporal so they outlive workflow history: a watermark per
feed, one row per run, the lease that keeps two runs from writing at once, and the tables known to be
registered.
"""

import json
import time
from collections.abc import Callable
from typing import Protocol

import psycopg

SCHEMA = """
CREATE SCHEMA IF NOT EXISTS xnat_lake;
CREATE TABLE IF NOT EXISTS xnat_lake.watermarks (
    feed text PRIMARY KEY,
    watermark text NOT NULL,
    updated_at timestamptz NOT NULL DEFAULT now());
CREATE TABLE IF NOT EXISTS xnat_lake.lease (
    id int PRIMARY KEY CHECK (id = 1),
    holder text NOT NULL,
    expires_at timestamptz NOT NULL);
CREATE TABLE IF NOT EXISTS xnat_lake.runs (
    id bigserial PRIMARY KEY,
    workflow_id text NOT NULL,
    mode text NOT NULL,
    status text NOT NULL,
    started_at timestamptz NOT NULL,
    finished_at timestamptz NOT NULL DEFAULT now(),
    stats jsonb NOT NULL);
CREATE INDEX IF NOT EXISTS runs_finished_at ON xnat_lake.runs (finished_at);
CREATE TABLE IF NOT EXISTS xnat_lake.registered_tables (
    name text PRIMARY KEY,
    registered_at timestamptz NOT NULL DEFAULT now());
"""


class State(Protocol):
    def get(self, feed: str) -> str | None: ...

    def set(self, feed: str, watermark: str) -> None: ...

    def settled(self, feed: str, seconds: float) -> bool:
        """Whether the feed's watermark has held its current value for at least `seconds`."""

    def acquire(self, holder: str, ttl_seconds: int) -> bool:
        """Take or extend the lease. False when another holder has it."""

    def release(self, holder: str) -> None: ...

    def record_run(
        self, workflow_id: str, mode: str, status: str, started_at: str, stats: dict
    ) -> None: ...

    def registered(self) -> frozenset[str]:
        """The tables last seen registered."""

    def set_registered(self, names: frozenset[str]) -> None: ...


class PostgresState:
    def __init__(self, connect_args: Callable[[], dict]):
        """connect_args gives psycopg.connect's arguments, once per connection."""
        self.connect_args = connect_args

    def _connect(self) -> psycopg.Connection:
        return psycopg.connect(**self.connect_args())

    def _run(self, sql: str, params=()):
        with self._connect() as con:
            cur = con.execute(sql, params)
            return cur.fetchone() if cur.description else None

    def ensure_schema(self) -> None:
        with self._connect() as con:
            con.execute(SCHEMA)

    def get(self, feed: str) -> str | None:
        row = self._run(
            "SELECT watermark FROM xnat_lake.watermarks WHERE feed = %s", (feed,)
        )
        return row[0] if row else None

    def set(self, feed: str, watermark: str) -> None:
        self._run(
            """INSERT INTO xnat_lake.watermarks (feed, watermark) VALUES (%s, %s)
                     ON CONFLICT (feed) DO UPDATE SET watermark = EXCLUDED.watermark,
                       updated_at = CASE WHEN watermarks.watermark = EXCLUDED.watermark
                                         THEN watermarks.updated_at ELSE now() END""",
            (feed, watermark),
        )

    def settled(self, feed: str, seconds: float) -> bool:
        row = self._run(
            """SELECT updated_at <= now() - make_interval(secs => %s)
               FROM xnat_lake.watermarks WHERE feed = %s""",
            (seconds, feed),
        )
        return bool(row and row[0])

    def acquire(self, holder: str, ttl_seconds: int) -> bool:
        row = self._run(
            """INSERT INTO xnat_lake.lease (id, holder, expires_at)
                           VALUES (1, %s, now() + make_interval(secs => %s))
                           ON CONFLICT (id) DO UPDATE SET holder = EXCLUDED.holder, expires_at = EXCLUDED.expires_at
                           WHERE lease.holder = EXCLUDED.holder OR lease.expires_at < now()
                           RETURNING holder""",
            (holder, ttl_seconds),
        )
        return row is not None

    def release(self, holder: str) -> None:
        self._run("DELETE FROM xnat_lake.lease WHERE holder = %s", (holder,))

    def record_run(
        self, workflow_id: str, mode: str, status: str, started_at: str, stats: dict
    ) -> None:
        self._run(
            """INSERT INTO xnat_lake.runs (workflow_id, mode, status, started_at, stats)
                     VALUES (%s, %s, %s, %s, %s)""",
            (workflow_id, mode, status, started_at, json.dumps(stats)),
        )

    def registered(self) -> frozenset[str]:
        with self._connect() as con:
            return frozenset(
                r[0]
                for r in con.execute("SELECT name FROM xnat_lake.registered_tables")
            )

    def set_registered(self, names: frozenset[str]) -> None:
        with self._connect() as con:
            con.execute(
                "DELETE FROM xnat_lake.registered_tables WHERE NOT name = ANY(%s)",
                (sorted(names),),
            )
            con.execute(
                """INSERT INTO xnat_lake.registered_tables (name)
                   SELECT unnest(%s::text[]) ON CONFLICT DO NOTHING""",
                (sorted(names),),
            )


class MemoryState:
    """For tests."""

    def __init__(self):
        self.watermarks: dict[str, str] = {}
        self.changed_at: dict[str, float] = {}
        self.clock = time.monotonic
        self.holder: str | None = None
        self.runs: list[dict] = []
        self.registered_tables: frozenset[str] = frozenset()

    def get(self, feed):
        return self.watermarks.get(feed)

    def set(self, feed, watermark):
        if self.watermarks.get(feed) != watermark:
            self.changed_at[feed] = self.clock()
        self.watermarks[feed] = watermark

    def settled(self, feed, seconds):
        return (
            feed in self.changed_at and self.clock() - self.changed_at[feed] >= seconds
        )

    def acquire(self, holder, ttl_seconds):
        if self.holder not in (None, holder):
            return False
        self.holder = holder
        return True

    def release(self, holder):
        if self.holder == holder:
            self.holder = None

    def record_run(self, workflow_id, mode, status, started_at, stats):
        self.runs.append(
            {"workflow_id": workflow_id, "mode": mode, "status": status, "stats": stats}
        )

    def registered(self):
        return self.registered_tables

    def set_registered(self, names):
        self.registered_tables = frozenset(names)
