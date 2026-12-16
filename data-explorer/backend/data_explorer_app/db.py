"""Data Explorer's Postgres: one connection pool for every record the app keeps, a connection of
its own for each worklist launch's lock, and its schema, brought up to date a version at a time
when the app starts."""

from uuid import UUID

import psycopg
from fastapi import HTTPException
from psycopg.rows import dict_row
from psycopg_pool import AsyncConnectionPool, PoolClosed, PoolTimeout

# What a call to the database raises while Postgres is out of reach, or before the app has
# started or once it has stopped.
OUTAGES = (PoolTimeout, PoolClosed, psycopg.OperationalError)
UNAVAILABLE = "Data Explorer's storage is temporarily unavailable."

# Each entry takes the schema from the version before it to the next; the first creates it.
# schema_version records the versions applied.
MIGRATIONS = (
    """
CREATE TABLE people (
    username text PRIMARY KEY,
    name text NOT NULL DEFAULT '',
    seen_at timestamptz NOT NULL DEFAULT now(),
    xnat_at timestamptz
);
CREATE TABLE worklists (
    id uuid PRIMARY KEY,
    name text NOT NULL,
    kind text NOT NULL CHECK (kind IN ('qc', 'annotate')),
    ask text NOT NULL DEFAULT '',
    filter jsonb NOT NULL DEFAULT '{}',
    created_by text NOT NULL,
    created_at timestamptz NOT NULL DEFAULT now()
);
CREATE TABLE members (
    worklist_id uuid NOT NULL REFERENCES worklists ON DELETE CASCADE,
    username text NOT NULL,
    role text NOT NULL CHECK (role IN ('owner', 'reader')),
    added_by text NOT NULL,
    added_at timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (worklist_id, username)
);
CREATE INDEX members_username_idx ON members (username);
CREATE TABLE items (
    worklist_id uuid NOT NULL REFERENCES worklists ON DELETE CASCADE,
    session_id text NOT NULL,
    project text NOT NULL,
    position integer NOT NULL,
    state text NOT NULL DEFAULT 'todo' CHECK (state IN ('todo', 'done', 'skipped')),
    assignee text,
    assigned_at timestamptz,
    done_by text,
    done_at timestamptz,
    result jsonb,
    PRIMARY KEY (worklist_id, session_id)
);
CREATE INDEX items_position_idx ON items (worklist_id, position);
CREATE TABLE events (
    id bigserial PRIMARY KEY,
    worklist_id uuid NOT NULL,
    session_id text,
    actor text NOT NULL,
    action text NOT NULL,
    detail jsonb,
    at timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX events_worklist_idx ON events (worklist_id, id);
CREATE TABLE downloads (
    id uuid PRIMARY KEY,
    username text NOT NULL,
    mode text NOT NULL,
    sessions jsonb NOT NULL,
    scan_types jsonb NOT NULL,
    formats jsonb NOT NULL,
    layout text NOT NULL,
    simplified boolean NOT NULL,
    catalog text,
    size bigint,
    created_at timestamptz NOT NULL DEFAULT now(),
    status text NOT NULL DEFAULT 'started',
    files_total integer,
    files_done integer,
    bytes_total bigint,
    bytes_done bigint,
    failed integer,
    updated_at timestamptz
);
CREATE INDEX downloads_user_idx ON downloads (username, created_at);
CREATE TABLE access_requests (
    project text NOT NULL,
    username text NOT NULL,
    role text NOT NULL CHECK (role IN ('owner', 'member', 'collaborator')),
    note text NOT NULL DEFAULT '',
    asked_at timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (project, username)
);
""",
    # Launching. Every step can run again: preview builds made it in version 1.
    """
ALTER TABLE worklists DROP CONSTRAINT IF EXISTS worklists_kind_check;
ALTER TABLE worklists ADD CONSTRAINT worklists_kind_check
    CHECK (kind IN ('qc', 'annotate', 'process'));
ALTER TABLE worklists
    ADD COLUMN IF NOT EXISTS command jsonb,
    ADD COLUMN IF NOT EXISTS launched_at timestamptz;
ALTER TABLE items
    ADD COLUMN IF NOT EXISTS launched_by text,
    ADD COLUMN IF NOT EXISTS launched_at timestamptz,
    ADD COLUMN IF NOT EXISTS launch_id text,
    ADD COLUMN IF NOT EXISTS launch_error text,
    ADD COLUMN IF NOT EXISTS launch_targets jsonb;
CREATE TABLE IF NOT EXISTS launches (
    id uuid PRIMARY KEY,
    username text NOT NULL,
    launched_at timestamptz NOT NULL DEFAULT now(),
    projects jsonb NOT NULL,
    launch_ids text[] NOT NULL DEFAULT '{}'
);
CREATE INDEX IF NOT EXISTS launches_ids_idx ON launches USING gin (launch_ids);
CREATE INDEX IF NOT EXISTS launches_user_idx ON launches (username, launched_at);
CREATE TABLE IF NOT EXISTS run_notices (
    username text NOT NULL,
    launch text NOT NULL,
    claimed_at timestamptz NOT NULL DEFAULT now(),
    sent_at timestamptz,
    failures integer NOT NULL DEFAULT 0,
    PRIMARY KEY (username, launch)
);
""",
)


class Database:
    def __init__(self, url: str):
        self.url = url
        self.kwargs = {
            "row_factory": dict_row,
            "connect_timeout": 3,
            "options": "-c statement_timeout=5000 -c lock_timeout=3000",
        }
        self.pool = AsyncConnectionPool(
            url, open=False, min_size=1, max_size=5, timeout=3, kwargs=self.kwargs
        )

    async def open(self):
        await self.pool.open(wait=True, timeout=10)
        async with self.pool.connection() as conn, conn.transaction():
            await conn.execute("SELECT pg_advisory_xact_lock(734031006)")
            await conn.execute(
                "CREATE TABLE IF NOT EXISTS schema_version (version integer PRIMARY KEY,"
                " applied_at timestamptz NOT NULL DEFAULT now())"
            )
            row = await (
                await conn.execute("SELECT max(version) AS v FROM schema_version")
            ).fetchone()
            current = row["v"] or 0
            for version, sql in enumerate(MIGRATIONS[current:], current + 1):
                await conn.execute(sql)
                await conn.execute(
                    "INSERT INTO schema_version (version) VALUES (%s)", (version,)
                )

    async def close(self):
        await self.pool.close()

    def connection(self):
        return self.pool.connection()

    async def own_connection(self) -> psycopg.AsyncConnection:
        """A connection of its own, outside the pool, for a session that holds one for long."""
        return await psycopg.AsyncConnection.connect(
            self.url, autocommit=True, **self.kwargs
        )


def uuid_or_404(value, message: str) -> UUID:
    try:
        return UUID(value)
    except (ValueError, TypeError):
        raise HTTPException(404, message) from None


def iso(value) -> str | None:
    return value.isoformat() if value else None
