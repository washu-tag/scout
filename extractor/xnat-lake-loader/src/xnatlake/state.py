"""The loader's own records, kept outside Temporal so they outlive workflow history: a watermark per
feed, one row per run, and the lease that keeps two runs from writing at once.
"""

import json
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
"""


class State(Protocol):
    def get(self, feed: str) -> str | None: ...

    def set(self, feed: str, watermark: str) -> None: ...

    def acquire(self, holder: str, ttl_seconds: int) -> bool:
        """Take or extend the lease. False when another holder has it."""

    def release(self, holder: str) -> None: ...

    def record_run(
        self, workflow_id: str, mode: str, status: str, started_at: str, stats: dict
    ) -> None: ...


class PostgresState:
    def __init__(self, conninfo: str):
        self.conninfo = conninfo

    def _run(self, sql: str, params=()):
        with psycopg.connect(self.conninfo) as con:
            cur = con.execute(sql, params)
            return cur.fetchone() if cur.description else None

    def ensure_schema(self) -> None:
        with psycopg.connect(self.conninfo) as con:
            con.execute(SCHEMA)

    def get(self, feed: str) -> str | None:
        row = self._run(
            "SELECT watermark FROM xnat_lake.watermarks WHERE feed = %s", (feed,)
        )
        return row[0] if row else None

    def set(self, feed: str, watermark: str) -> None:
        self._run(
            """INSERT INTO xnat_lake.watermarks (feed, watermark) VALUES (%s, %s)
                     ON CONFLICT (feed) DO UPDATE SET watermark = EXCLUDED.watermark, updated_at = now()""",
            (feed, watermark),
        )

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


class MemoryState:
    """For tests."""

    def __init__(self):
        self.watermarks: dict[str, str] = {}
        self.holder: str | None = None
        self.runs: list[dict] = []

    def get(self, feed):
        return self.watermarks.get(feed)

    def set(self, feed, watermark):
        self.watermarks[feed] = watermark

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
