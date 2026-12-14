"""Shared worklists in Postgres. A worklist holds references to XNAT sessions, never their data,
and every read is narrowed to the sessions the reader's own XNAT access shows, so sharing a
worklist never shares images. Owners share, assign and change the task; readers work items."""

import json
import re
from collections.abc import Awaitable, Callable
from uuid import UUID, uuid4

import psycopg
from fastapi import HTTPException
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb
from psycopg_pool import AsyncConnectionPool, PoolClosed, PoolTimeout

from . import xnat
from .members import ROLES as PROJECT_ROLES
from .process import check_inputs

KINDS = ("qc", "annotate", "process")
# What a processing worklist's command runs on: each session, or scans in each session.
LEVELS = ("session", "scan")
ROLES = ("owner", "reader")
STATES = ("todo", "done", "skipped")
QUALITY = ("usable", "questionable", "unusable")
MAX_ITEMS = 1000
MAX_JSON = 16 * 1024
NOT_SHARED = "This worklist does not exist or is not shared with you."
# What a call to the store raises while Postgres is out of reach, or before the app has started
# or once it has stopped.
OUTAGES = (PoolTimeout, PoolClosed, psycopg.OperationalError)
UNAVAILABLE = "Worklist storage is temporarily unavailable."
# How long a claim on a processing notice holds without the notice being sent: longer than a
# send can take.
CLAIM_SECONDS = 300
# Longer than the Runs page looks back.
LAUNCH_IDS_KEPT_DAYS = 120
# Which of these sessions the reader's XNAT access shows, asked of XNAT as the reader.
Visible = Callable[[list[str]], Awaitable[set[str]]]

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
    kind text NOT NULL CHECK (kind IN ('qc', 'annotate', 'process')),
    command jsonb,
    ask text NOT NULL DEFAULT '',
    filter jsonb NOT NULL DEFAULT '{}',
    created_by text NOT NULL,
    created_at timestamptz NOT NULL DEFAULT now(),
    launched_at timestamptz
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
    launched_by text,
    launched_at timestamptz,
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
CREATE TABLE workflow_launches (
    workflow text PRIMARY KEY,
    launch text NOT NULL,
    read_at timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX workflow_launches_read_idx ON workflow_launches (read_at);
CREATE TABLE run_notices (
    username text NOT NULL,
    launch text NOT NULL,
    claimed_at timestamptz NOT NULL DEFAULT now(),
    sent_at timestamptz,
    PRIMARY KEY (username, launch)
);
""",
)


def _bad(message: str) -> HTTPException:
    return HTTPException(400, message)


def _text(value, limit: int, what: str, empty: bool = True) -> str:
    if (
        not isinstance(value, str)
        or len(value) > limit
        or (not empty and not value.strip())
    ):
        raise _bad(f"That is not a valid {what}.")
    return value.strip()


def _json(value, what: str):
    if len(json.dumps(value)) > MAX_JSON:
        raise _bad(f"The {what} is too large.")
    return value


def _username(value) -> str:
    if not isinstance(value, str) or not xnat.USERNAME.match(value):
        raise _bad("That is not a valid username.")
    return value


def _command(kind: str, command) -> dict | None:
    if kind != "process":
        return None
    if not isinstance(command, dict) or not isinstance(command.get("wrapperId"), int):
        raise _bad("A processing worklist needs an XNAT command.")
    out = {"wrapperId": command["wrapperId"]}
    for key in ("name", "label", "description", "image", "root"):
        out[key] = _text(command.get(key) or "", 500, "command")
    level = command.get("level") or "session"
    if level not in LEVELS:
        raise _bad("That is not a valid command.")
    if level != "session":
        out["level"] = level
    if command.get("inputs"):
        out["inputs"] = check_inputs(command["inputs"], out["root"])
    if command.get("scans"):
        out["scans"] = _text(command["scans"], 500, "choice of scans")
    return _json(out, "command")


def _result(value) -> dict | None:
    if value is None:
        return None
    if not isinstance(value, dict) or set(value) - {
        "verdict",
        "scans",
        "note",
        "at",
        "found",
    }:
        raise _bad("That is not a valid result.")
    if value.get("verdict") not in (None, "pass", "fail"):
        raise _bad("A QC verdict is pass or fail.")
    scans = value.get("scans") or {}
    if not isinstance(scans, dict) or any(
        not isinstance(k, str) or len(k) > 64 or v not in QUALITY
        for k, v in scans.items()
    ):
        raise _bad("Scan ratings are usable, questionable or unusable.")
    _text(value.get("note") or "", 2000, "note")
    if not isinstance(value.get("found", 0), int):
        raise _bad("That is not a valid result.")
    return _json(value, "result")


def _id(value: str) -> UUID:
    try:
        return UUID(value)
    except (ValueError, TypeError):
        raise HTTPException(404, NOT_SHARED) from None


def _iso(value) -> str | None:
    return value.isoformat() if value else None


class Store:
    def __init__(self, database_url: str):
        self.pool = AsyncConnectionPool(
            database_url,
            open=False,
            min_size=1,
            max_size=5,
            timeout=3,
            kwargs={
                "row_factory": dict_row,
                "connect_timeout": 3,
                "options": "-c statement_timeout=5000 -c lock_timeout=3000",
            },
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

    async def run_notices(self, username: str, launches: list[str]) -> set[str]:
        """Which of these launches the user was already told had ended."""
        async with self.pool.connection() as conn:
            rows = await (
                await conn.execute(
                    "SELECT launch FROM run_notices WHERE username = %s AND launch = ANY(%s)"
                    " AND sent_at IS NOT NULL",
                    (username, launches),
                )
            ).fetchall()
        return {r["launch"] for r in rows}

    async def claim_run_notice(self, username: str, launch: str) -> bool:
        """Takes the notice for one launch, once across every tab and replica, until it is
        sent or released, or for CLAIM_SECONDS should the claimant stop before either.
        """
        async with self.pool.connection() as conn:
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

    async def launch_ids(self, workflows: list[str]) -> dict[str, str]:
        async with self.pool.connection() as conn:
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
        async with self.pool.connection() as conn, conn.transaction():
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

    async def sent_run_notice(self, username: str, launch: str) -> None:
        async with self.pool.connection() as conn:
            await conn.execute(
                "UPDATE run_notices SET sent_at = now() WHERE username = %s AND launch = %s",
                (username, launch),
            )

    async def release_run_notice(self, username: str, launch: str) -> None:
        async with self.pool.connection() as conn:
            await conn.execute(
                "DELETE FROM run_notices WHERE username = %s AND launch = %s"
                " AND sent_at IS NULL",
                (username, launch),
            )

    async def _role(self, conn, wid: UUID, username: str) -> str:
        row = await (
            await conn.execute(
                "SELECT role FROM members WHERE worklist_id = %s AND username = %s",
                (wid, username),
            )
        ).fetchone()
        if not row:
            raise HTTPException(404, NOT_SHARED)
        return row["role"]

    async def _owner(self, conn, wid: UUID, username: str) -> None:
        if await self._role(conn, wid, username) != "owner":
            raise HTTPException(403, "Only an owner of this worklist can do that.")

    async def _event(
        self,
        conn,
        wid: UUID,
        actor: str,
        action: str,
        session: str | None = None,
        detail: dict | None = None,
    ) -> None:
        await conn.execute(
            "INSERT INTO events (worklist_id, session_id, actor, action, detail)"
            " VALUES (%s, %s, %s, %s, %s)",
            (wid, session, actor, action, Jsonb(detail) if detail else None),
        )

    async def seen(self, username: str, name: str) -> None:
        async with self.connection() as conn:
            await conn.execute(
                "INSERT INTO people (username, name) VALUES (%s, %s) ON CONFLICT (username)"
                " DO UPDATE SET name = EXCLUDED.name, seen_at = now()",
                (username, name[:200]),
            )

    async def people(self, q: str) -> list[dict]:
        like = re.sub(r"([%_\\])", r"\\\1", q.strip().lower()) + "%"
        async with self.connection() as conn:
            rows = await (
                await conn.execute(
                    "SELECT username, name, xnat_at FROM people WHERE lower(username) LIKE %s"
                    " OR lower(name) LIKE %s OR lower(name) LIKE %s ORDER BY seen_at DESC LIMIT 8",
                    (like, like, "% " + like),
                )
            ).fetchall()
        return [
            {
                "username": r["username"],
                "login": xnat.login(r["username"]),
                "name": r["name"],
                "xnat": r["xnat_at"] is not None,
            }
            for r in rows
        ]

    async def xnat_seen(self, username: str) -> None:
        """Records that XNAT answered as this user, so they have an XNAT account to add to a
        project. XNAT emails an invitation to a name it doesn't know, so only these are added.
        """
        async with self.connection() as conn:
            await conn.execute(
                "INSERT INTO people (username, xnat_at) VALUES (%s, now()) ON CONFLICT (username)"
                " DO UPDATE SET xnat_at = now()"
                " WHERE people.xnat_at IS NULL OR people.xnat_at < now() - interval '1 day'",
                (username,),
            )

    async def usernames(self, logins: set[str]) -> list[str]:
        async with self.connection() as conn:
            rows = await (await conn.execute("SELECT username FROM people")).fetchall()
        return [r["username"] for r in rows if xnat.login(r["username"]) in logins]

    async def knows_xnat(self, username: str) -> bool:
        async with self.connection() as conn:
            row = await (
                await conn.execute(
                    "SELECT 1 FROM people WHERE username = %s AND xnat_at IS NOT NULL",
                    (username,),
                )
            ).fetchone()
        return row is not None

    async def ask_access(
        self, project: str, username: str, role: str, note: str
    ) -> None:
        if role not in PROJECT_ROLES:
            raise _bad("Ask to be an owner, member or collaborator.")
        note = _text(note, 1000, "note")
        async with self.connection() as conn:
            await conn.execute(
                "INSERT INTO access_requests (project, username, role, note)"
                " VALUES (%s, %s, %s, %s) ON CONFLICT (project, username)"
                " DO UPDATE SET role = EXCLUDED.role, note = EXCLUDED.note, asked_at = now()",
                (project, username, role, note),
            )

    async def access_requests(
        self, project: str, username: str | None = None
    ) -> list[dict]:
        """A project's waiting requests, or only this user's own when a username is given."""
        async with self.connection() as conn:
            rows = await (
                await conn.execute(
                    "SELECT r.username, coalesce(p.name, '') AS name, r.role, r.note, r.asked_at"
                    " FROM access_requests r LEFT JOIN people p ON p.username = r.username"
                    " WHERE r.project = %s AND (%s::text IS NULL OR r.username = %s)"
                    " ORDER BY r.asked_at",
                    (project, username, username),
                )
            ).fetchall()
        return [
            {
                "username": r["username"],
                "name": r["name"] or r["username"],
                "role": r["role"],
                "note": r["note"],
                "askedAt": _iso(r["asked_at"]),
            }
            for r in rows
        ]

    async def drop_request(self, project: str, username: str) -> bool:
        async with self.connection() as conn:
            row = await (
                await conn.execute(
                    "DELETE FROM access_requests WHERE project = %s AND username = %s RETURNING 1",
                    (project, username),
                )
            ).fetchone()
        return row is not None

    async def summaries(self, username: str) -> list[dict]:
        async with self.connection() as conn:
            rows = await (
                await conn.execute(
                    """SELECT w.id, w.name, w.kind, w.command, w.created_by, w.created_at,
                          w.launched_at, m.role, coalesce(pc.name, '') AS created_by_name,
                          (SELECT count(*) FROM members x WHERE x.worklist_id = w.id) AS people,
                          count(i.session_id) AS total,
                          count(*) FILTER (WHERE i.state = 'todo') AS todo,
                          count(*) FILTER (WHERE i.state = 'done') AS done,
                          count(*) FILTER (WHERE i.state = 'skipped') AS skipped,
                          count(*) FILTER (WHERE i.state = 'todo' AND i.assignee = %s) AS mine
                   FROM members m JOIN worklists w ON w.id = m.worklist_id
                   LEFT JOIN items i ON i.worklist_id = w.id
                   LEFT JOIN people pc ON pc.username = w.created_by
                   WHERE m.username = %s
                   GROUP BY w.id, m.role, pc.name ORDER BY w.created_at DESC""",
                    (username, username),
                )
            ).fetchall()
        return [
            {
                "id": str(r["id"]),
                "name": r["name"],
                "kind": r["kind"],
                "command": r["command"],
                "role": r["role"],
                "createdBy": r["created_by"],
                "createdByName": r["created_by_name"],
                "created": _iso(r["created_at"]),
                "launchedAt": _iso(r["launched_at"]),
                "people": r["people"],
                "counts": {
                    k: r[k] for k in ("total", "todo", "done", "skipped", "mine")
                },
            }
            for r in rows
        ]

    async def create(
        self, username: str, body: dict, project_of: dict[str, str]
    ) -> str:
        name = _text(body.get("name"), 200, "name", empty=False)
        kind = body.get("kind")
        if kind not in KINDS:
            raise _bad("That is not a valid task.")
        command = _command(kind, body.get("command"))
        ask = _text(body.get("ask") or "", 500, "request")
        flt = _json(body.get("filter") or {}, "filter")
        items = body.get("items")
        if not isinstance(items, list) or not 0 < len(items) <= MAX_ITEMS:
            raise _bad(f"A worklist holds one to {MAX_ITEMS} sessions.")
        rows, seen = [], set()
        for it in items:
            sid = it.get("session") if isinstance(it, dict) else None
            if sid in seen:
                continue
            if not isinstance(sid, str) or sid not in project_of:
                raise HTTPException(
                    404, "A session in this worklist is not in your XNAT projects."
                )
            state = it.get("state") or "todo"
            if state not in STATES:
                raise _bad("That is not a valid state.")
            done = state != "todo"
            seen.add(sid)
            rows.append(
                (
                    sid,
                    project_of[sid],
                    len(rows),
                    state,
                    username if done else None,
                    username if done else None,
                    Jsonb(_result(it.get("result"))),
                )
            )
        wid = uuid4()
        async with self.connection() as conn, conn.transaction():
            await conn.execute(
                "INSERT INTO worklists (id, name, kind, command, ask, filter, created_by)"
                " VALUES (%s, %s, %s, %s, %s, %s, %s)",
                (
                    wid,
                    name,
                    kind,
                    Jsonb(command) if command else None,
                    ask,
                    Jsonb(flt),
                    username,
                ),
            )
            await conn.execute(
                "INSERT INTO members (worklist_id, username, role, added_by)"
                " VALUES (%s, %s, 'owner', %s)",
                (wid, username, username),
            )
            async with conn.cursor() as cur:
                await cur.executemany(
                    "INSERT INTO items (worklist_id, session_id, project, position, state,"
                    " assignee, done_by, done_at, result) VALUES (%s, %s, %s, %s, %s, %s, %s,"
                    " CASE WHEN %s = 'todo' THEN NULL ELSE now() END, %s)",
                    [(wid, s, p, n, st, a, d, st, r) for s, p, n, st, a, d, r in rows],
                )
            await self._event(
                conn, wid, username, "created", detail={"items": len(rows)}
            )
        return str(wid)

    async def add_items(
        self, username: str, worklist_id: str, sessions, project_of: dict[str, str]
    ) -> int:
        """Appends sessions the owner's XNAT access shows; ones already listed are skipped."""
        wid = _id(worklist_id)
        if not isinstance(sessions, list) or not 0 < len(sessions) <= MAX_ITEMS:
            raise _bad(f"Add one to {MAX_ITEMS} sessions at a time.")
        if any(not isinstance(s, str) or s not in project_of for s in sessions):
            raise HTTPException(404, "A session to add is not in your XNAT projects.")
        async with self.connection() as conn, conn.transaction():
            await self._owner(conn, wid, username)
            await conn.execute(
                "SELECT 1 FROM worklists WHERE id = %s FOR UPDATE", (wid,)
            )
            row = await (
                await conn.execute(
                    "SELECT count(*) AS n, coalesce(max(position), -1) AS last FROM items"
                    " WHERE worklist_id = %s",
                    (wid,),
                )
            ).fetchone()
            have = {
                r["session_id"]
                for r in await (
                    await conn.execute(
                        "SELECT session_id FROM items WHERE worklist_id = %s", (wid,)
                    )
                ).fetchall()
            }
            new = [s for s in dict.fromkeys(sessions) if s not in have]
            if row["n"] + len(new) > MAX_ITEMS:
                raise _bad(f"A worklist holds up to {MAX_ITEMS} sessions.")
            async with conn.cursor() as cur:
                await cur.executemany(
                    "INSERT INTO items (worklist_id, session_id, project, position)"
                    " VALUES (%s, %s, %s, %s)",
                    [
                        (wid, s, project_of[s], row["last"] + 1 + n)
                        for n, s in enumerate(new)
                    ],
                )
            if new:
                await self._event(
                    conn, wid, username, "added", detail={"items": len(new)}
                )
        return len(new)

    async def detail(self, username: str, worklist_id: str, visible: Visible) -> dict:
        wid = _id(worklist_id)
        async with self.connection() as conn:
            role = await self._role(conn, wid, username)
            w = await (
                await conn.execute("SELECT * FROM worklists WHERE id = %s", (wid,))
            ).fetchone()
            members = await (
                await conn.execute(
                    "SELECT m.username, m.role, coalesce(p.name, '') AS name FROM members m"
                    " LEFT JOIN people p USING (username) WHERE m.worklist_id = %s"
                    " ORDER BY m.role, m.added_at",
                    (wid,),
                )
            ).fetchall()
            items = await (
                await conn.execute(
                    "SELECT * FROM items WHERE worklist_id = %s ORDER BY position",
                    (wid,),
                )
            ).fetchall()
            events = await (
                await conn.execute(
                    "SELECT * FROM events WHERE worklist_id = %s ORDER BY id DESC LIMIT 60",
                    (wid,),
                )
            ).fetchall()
        seen = await visible([i["session_id"] for i in items])
        shown = [i for i in items if i["session_id"] in seen]
        return {
            "id": str(w["id"]),
            "name": w["name"],
            "kind": w["kind"],
            "command": w["command"],
            "ask": w["ask"],
            "filter": w["filter"],
            "createdBy": w["created_by"],
            "created": _iso(w["created_at"]),
            "launchedAt": _iso(w["launched_at"]),
            "role": role,
            "members": [dict(m) for m in members],
            "hidden": len(items) - len(shown),
            "counts": {s: sum(1 for i in shown if i["state"] == s) for s in STATES},
            "items": [
                {
                    "id": i["session_id"],
                    "project": i["project"],
                    "state": i["state"],
                    "assignee": i["assignee"],
                    "doneBy": i["done_by"],
                    "doneAt": _iso(i["done_at"]),
                    "result": i["result"],
                    "launchedBy": i["launched_by"],
                    "launchedAt": _iso(i["launched_at"]),
                }
                for i in shown
            ],
            "activity": [
                {
                    "actor": e["actor"],
                    "action": e["action"],
                    "session": e["session_id"],
                    "detail": e["detail"],
                    "at": _iso(e["at"]),
                }
                for e in events
                if e["session_id"] is None or e["session_id"] in seen
            ][:20],
        }

    async def update(self, username: str, worklist_id: str, body: dict) -> None:
        wid = _id(worklist_id)
        async with self.connection() as conn, conn.transaction():
            role = await self._role(conn, wid, username)
            changes = {
                k: body[k]
                for k in ("name", "kind", "command", "inputs", "scans")
                if k in body
            }
            if not changes:
                return
            if role != "owner":
                raise HTTPException(403, "Only an owner of this worklist can do that.")
            if "name" in changes:
                name = _text(changes["name"], 200, "name", empty=False)
                await conn.execute(
                    "UPDATE worklists SET name = %s WHERE id = %s", (name, wid)
                )
                await self._event(conn, wid, username, "renamed", detail={"name": name})
            if "kind" in changes:
                kind = changes["kind"]
                if kind not in KINDS:
                    raise _bad("That is not a valid task.")
                command = _command(kind, changes.get("command"))
                old = await (
                    await conn.execute(
                        """SELECT kind, command, launched_at IS NOT NULL OR EXISTS (
                               SELECT 1 FROM items WHERE worklist_id = w.id
                               AND (state <> 'todo' OR coalesce(result, 'null') <> 'null')
                           ) AS started
                           FROM worklists w WHERE id = %s FOR UPDATE""",
                        (wid,),
                    )
                ).fetchone()
                if old["started"] and (old["kind"], old["command"]) != (kind, command):
                    raise HTTPException(
                        409,
                        "Work has started on this worklist, so its task can't change.",
                    )
                await conn.execute(
                    "UPDATE worklists SET kind = %s, command = %s WHERE id = %s",
                    (kind, Jsonb(command) if command else None, wid),
                )
                await self._event(
                    conn,
                    wid,
                    username,
                    "task",
                    detail={"kind": kind, "command": command and command["label"]},
                )
            runs_with = {k: changes[k] for k in ("inputs", "scans") if k in changes}
            if runs_with:
                row = await (
                    await conn.execute(
                        "SELECT command FROM worklists WHERE id = %s AND kind = 'process'"
                        " FOR UPDATE",
                        (wid,),
                    )
                ).fetchone()
                if not row or not row["command"]:
                    raise _bad("Only a processing worklist has command inputs.")
                command = _command("process", {**row["command"], **runs_with})
                await conn.execute(
                    "UPDATE worklists SET command = %s WHERE id = %s",
                    (Jsonb(command), wid),
                )
                for key in runs_with:
                    await self._event(conn, wid, username, key)

    async def launching(self, username: str, worklist_id: str) -> tuple[dict, set[str]]:
        """What a member launches from a processing worklist: its command, and its sessions."""
        wid = _id(worklist_id)
        async with self.connection() as conn:
            await self._role(conn, wid, username)
            w = await (
                await conn.execute(
                    "SELECT kind, command FROM worklists WHERE id = %s", (wid,)
                )
            ).fetchone()
            items = await (
                await conn.execute(
                    "SELECT session_id FROM items WHERE worklist_id = %s", (wid,)
                )
            ).fetchall()
        if w["kind"] != "process" or not w["command"]:
            raise _bad("Only a processing worklist launches a command.")
        return w["command"], {i["session_id"] for i in items}

    async def launched(
        self, username: str, worklist_id: str, sessions: list[str], count: int
    ) -> str | None:
        """Records a member's launch: when, and who launched each session XNAT took."""
        wid = _id(worklist_id)
        async with self.connection() as conn, conn.transaction():
            await self._role(conn, wid, username)
            row = await (
                await conn.execute(
                    "UPDATE worklists SET launched_at = now() WHERE id = %s"
                    " RETURNING launched_at",
                    (wid,),
                )
            ).fetchone()
            await conn.execute(
                "UPDATE items SET launched_by = %s, launched_at = now()"
                " WHERE worklist_id = %s AND session_id = ANY(%s)",
                (username, wid, sessions),
            )
            await self._event(
                conn, wid, username, "launched", detail={"sessions": count}
            )
        return _iso(row["launched_at"])

    async def delete(self, username: str, worklist_id: str) -> None:
        wid = _id(worklist_id)
        async with self.connection() as conn, conn.transaction():
            await self._owner(conn, wid, username)
            await conn.execute("DELETE FROM worklists WHERE id = %s", (wid,))
            await self._event(conn, wid, username, "deleted")

    async def share(self, username: str, worklist_id: str, who: str, role: str) -> None:
        wid, who = _id(worklist_id), _username(who)
        if role not in ROLES:
            raise _bad("That is not a valid role.")
        async with self.connection() as conn, conn.transaction():
            await self._owner(conn, wid, username)
            await conn.execute(
                "SELECT 1 FROM worklists WHERE id = %s FOR UPDATE", (wid,)
            )
            if role != "owner":
                await self._keep_an_owner(conn, wid, who)
            await conn.execute(
                "INSERT INTO members (worklist_id, username, role, added_by)"
                " VALUES (%s, %s, %s, %s) ON CONFLICT (worklist_id, username)"
                " DO UPDATE SET role = EXCLUDED.role",
                (wid, who, role, username),
            )
            await self._event(
                conn, wid, username, "shared", detail={"with": who, "role": role}
            )

    async def _keep_an_owner(self, conn, wid: UUID, leaving: str) -> None:
        others = await (
            await conn.execute(
                "SELECT count(*) AS n FROM members WHERE worklist_id = %s AND role = 'owner'"
                " AND username <> %s",
                (wid, leaving),
            )
        ).fetchone()
        if not others["n"]:
            raise HTTPException(409, "A worklist needs at least one owner.")

    async def unshare(self, username: str, worklist_id: str, who: str) -> None:
        wid, who = _id(worklist_id), _username(who)
        async with self.connection() as conn, conn.transaction():
            if who != username:
                await self._owner(conn, wid, username)
            else:
                await self._role(conn, wid, username)
            await conn.execute(
                "SELECT 1 FROM worklists WHERE id = %s FOR UPDATE", (wid,)
            )
            await self._keep_an_owner(conn, wid, who)
            await conn.execute(
                "DELETE FROM members WHERE worklist_id = %s AND username = %s",
                (wid, who),
            )
            await conn.execute(
                "UPDATE items SET assignee = NULL, assigned_at = NULL"
                " WHERE worklist_id = %s AND assignee = %s AND state = 'todo'",
                (wid, who),
            )
            await self._event(conn, wid, username, "unshared", detail={"with": who})

    async def assign(
        self, username: str, worklist_id: str, body: dict, visible: Visible
    ) -> int:
        """Assigns to-do items to one member, unassigns them, or splits the unassigned ones
        the owner can see evenly among the readers (every member when there are none).
        """
        wid = _id(worklist_id)
        split = bool(body.get("split"))
        sessions = body.get("sessions")
        async with self.connection() as conn:
            await self._owner(conn, wid, username)
            open_items = (
                await (
                    await conn.execute(
                        "SELECT session_id FROM items WHERE worklist_id = %s"
                        " AND state = 'todo' AND assignee IS NULL",
                        (wid,),
                    )
                ).fetchall()
                if split
                else []
            )
        if split:
            seen = list(await visible([i["session_id"] for i in open_items]))
        elif (
            not isinstance(sessions, list)
            or not 0 < len(sessions) <= MAX_ITEMS
            or not all(isinstance(s, str) for s in sessions)
            or set(sessions) - await visible(sessions)
        ):
            raise _bad("Choose sessions from this worklist.")
        async with self.connection() as conn, conn.transaction():
            await self._owner(conn, wid, username)
            members = await (
                await conn.execute(
                    "SELECT username, role FROM members WHERE worklist_id = %s ORDER BY added_at",
                    (wid,),
                )
            ).fetchall()
            if split:
                readers = [m["username"] for m in members if m["role"] == "reader"]
                readers = readers or [m["username"] for m in members]
                todo = await (
                    await conn.execute(
                        "SELECT session_id FROM items WHERE worklist_id = %s AND state = 'todo'"
                        " AND assignee IS NULL AND session_id = ANY(%s)"
                        " ORDER BY position FOR UPDATE",
                        (wid, seen),
                    )
                ).fetchall()
                pairs = [
                    (readers[n % len(readers)], wid, r["session_id"])
                    for n, r in enumerate(todo)
                ]
                async with conn.cursor() as cur:
                    await cur.executemany(
                        "UPDATE items SET assignee = %s, assigned_at = now()"
                        " WHERE worklist_id = %s AND session_id = %s",
                        pairs,
                    )
                await self._event(
                    conn,
                    wid,
                    username,
                    "split",
                    detail={"items": len(pairs), "among": readers},
                )
                return len(pairs)
            who = body.get("assignee")
            if who is not None and who not in {m["username"] for m in members}:
                raise _bad("Share the worklist with that person first.")
            result = await conn.execute(
                "UPDATE items SET assignee = %s, assigned_at = CASE WHEN %s::text IS NULL THEN NULL"
                " ELSE now() END WHERE worklist_id = %s AND state = 'todo'"
                " AND session_id = ANY(%s)",
                (who, who, wid, sessions),
            )
            await self._event(
                conn,
                wid,
                username,
                "assigned",
                detail={"to": who, "items": result.rowcount},
            )
            return result.rowcount

    async def set_item(
        self,
        username: str,
        worklist_id: str,
        session: str,
        body: dict,
        visible: Visible,
    ) -> dict:
        wid = _id(worklist_id)
        if session not in await visible([session]):
            raise HTTPException(404, "That session is not in this worklist.")
        state = body.get("state")
        if state not in STATES:
            raise _bad("That is not a valid state.")
        result = _result(body.get("result")) if "result" in body else None
        async with self.connection() as conn, conn.transaction():
            role = await self._role(conn, wid, username)
            item = await (
                await conn.execute(
                    "SELECT assignee, result FROM items WHERE worklist_id = %s AND session_id = %s"
                    " FOR UPDATE",
                    (wid, session),
                )
            ).fetchone()
            if not item:
                raise HTTPException(404, "That session is not in this worklist.")
            if item["assignee"] not in (None, username) and role != "owner":
                raise HTTPException(
                    409, f"This session is assigned to {item['assignee']}."
                )
            done = state != "todo"
            row = await (
                await conn.execute(
                    """UPDATE items SET state = %s, result = %s,
                       assignee = CASE WHEN %s THEN coalesce(assignee, %s) ELSE assignee END,
                       assigned_at = CASE WHEN %s AND assignee IS NULL THEN now()
                                     ELSE assigned_at END,
                       done_by = CASE WHEN %s THEN %s END,
                       done_at = CASE WHEN %s THEN now() END
                   WHERE worklist_id = %s AND session_id = %s
                   RETURNING assignee, done_by, done_at""",
                    (
                        state,
                        Jsonb(result if "result" in body else item["result"]),
                        done,
                        username,
                        done,
                        done,
                        username,
                        done,
                        wid,
                        session,
                    ),
                )
            ).fetchone()
            await self._event(
                conn,
                wid,
                username,
                state,
                session,
                {"verdict": result.get("verdict")} if result else None,
            )
        return {
            "assignee": row["assignee"],
            "doneBy": row["done_by"],
            "doneAt": _iso(row["done_at"]),
        }

    async def take_next(
        self, username: str, worklist_id: str, visible: Visible, after: str | None
    ) -> str | None:
        """Claims the reader's next session: their own assigned items first, then unassigned
        ones, each in worklist order starting after the current session. Two readers asking at
        once never get the same session."""
        wid = _id(worklist_id)
        async with self.connection() as conn:
            await self._role(conn, wid, username)
            open_items = await (
                await conn.execute(
                    "SELECT session_id FROM items WHERE worklist_id = %s AND state = 'todo'"
                    " AND (assignee IS NULL OR assignee = %s)",
                    (wid, username),
                )
            ).fetchall()
        seen = list(await visible([i["session_id"] for i in open_items]))
        if not seen:
            return None
        async with self.connection() as conn, conn.transaction():
            await self._role(conn, wid, username)
            start = -1
            if after:
                row = await (
                    await conn.execute(
                        "SELECT position FROM items WHERE worklist_id = %s AND session_id = %s",
                        (wid, after),
                    )
                ).fetchone()
                start = row["position"] if row else -1
            row = await (
                await conn.execute(
                    """WITH pick AS (
                       SELECT session_id FROM items
                       WHERE worklist_id = %s AND state = 'todo' AND session_id = ANY(%s)
                         AND (assignee IS NULL OR assignee = %s)
                       ORDER BY assignee IS NULL, position <= %s, position
                       LIMIT 1 FOR UPDATE SKIP LOCKED)
                   UPDATE items i SET assignee = %s,
                       assigned_at = coalesce(i.assigned_at, now())
                   FROM pick WHERE i.worklist_id = %s AND i.session_id = pick.session_id
                   RETURNING i.session_id""",
                    (wid, seen, username, start, username, wid),
                )
            ).fetchone()
        return row["session_id"] if row else None


DOWNLOAD_MODES = ("zip", "part", "folder", "parts")


async def record_download(
    store: "Store",
    username: str,
    mode: str,
    plan: dict,
    catalog: str | None = None,
    size: int | None = None,
    download_id: str | None = None,
) -> str:
    """Keeps who downloaded which sessions, what and how: the download log, and the plan a
    download tab works from. The page may name the download, so it can open the tab before the
    plan is saved; saving the same id again is a no-op for its owner."""
    if mode not in DOWNLOAD_MODES:
        raise _bad("That is not a valid download.")
    try:
        did = UUID(download_id) if download_id else uuid4()
    except (ValueError, TypeError):
        raise _bad("That is not a valid download id.") from None
    async with store.connection() as conn:
        await conn.execute(
            "INSERT INTO downloads (id, username, mode, sessions, scan_types, formats, layout,"
            " simplified, catalog, size) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s)"
            " ON CONFLICT (id) DO NOTHING",
            (
                did,
                username,
                mode,
                Jsonb(plan["sessions"]),
                Jsonb(plan["scanTypes"]),
                Jsonb(plan["formats"]),
                plan["layout"],
                plan["simplified"],
                catalog,
                size,
            ),
        )
        row = await (
            await conn.execute("SELECT username FROM downloads WHERE id = %s", (did,))
        ).fetchone()
    if row["username"] != username:
        raise HTTPException(409, "That download id is taken.")
    return str(did)


DOWNLOAD_STATES = (
    "started",
    "listing",
    "ready",
    "running",
    "paused",
    "done",
    "cancelled",
    "failed",
)


def _download(row) -> dict:
    return {
        "id": str(row["id"]),
        "mode": row["mode"],
        "sessions": row["sessions"],
        "scanTypes": row["scan_types"],
        "formats": row["formats"],
        "layout": row["layout"],
        "simplified": row["simplified"],
        "created": _iso(row["created_at"]),
        "status": row["status"],
        "size": row["size"],
        "filesTotal": row["files_total"],
        "filesDone": row["files_done"],
        "bytesTotal": row["bytes_total"],
        "bytesDone": row["bytes_done"],
        "failed": row["failed"],
        "updated": _iso(row["updated_at"]),
    }


async def list_downloads(store: "Store", username: str) -> list[dict]:
    async with store.connection() as conn:
        rows = await (
            await conn.execute(
                "SELECT * FROM downloads WHERE username = %s ORDER BY created_at DESC LIMIT 50",
                (username,),
            )
        ).fetchall()
    return [_download(r) for r in rows]


async def update_download(
    store: "Store", username: str, download_id: str, body: dict
) -> None:
    """Progress a download tab reports, so the user's list shows where each download got to."""
    try:
        did = UUID(download_id)
    except (ValueError, TypeError):
        raise HTTPException(404, "This download does not exist.") from None
    status = body.get("status")
    if status not in DOWNLOAD_STATES:
        raise _bad("That is not a valid download status.")
    numbers = []
    for key in ("filesTotal", "filesDone", "bytesTotal", "bytesDone", "failed"):
        value = body.get(key)
        if value is not None and (not isinstance(value, int) or value < 0):
            raise _bad("Download progress must be whole numbers.")
        numbers.append(value)
    async with store.connection() as conn:
        result = await conn.execute(
            "UPDATE downloads SET status = %s, files_total = coalesce(%s, files_total),"
            " files_done = coalesce(%s, files_done), bytes_total = coalesce(%s, bytes_total),"
            " bytes_done = coalesce(%s, bytes_done), failed = coalesce(%s, failed),"
            " updated_at = now() WHERE id = %s AND username = %s",
            (status, *numbers, did, username),
        )
    if not result.rowcount:
        raise HTTPException(404, "This download does not exist.")


async def get_download(store: "Store", username: str, download_id: str) -> dict:
    try:
        did = UUID(download_id)
    except (ValueError, TypeError):
        raise HTTPException(404, "This download does not exist.") from None
    async with store.connection() as conn:
        row = await (
            await conn.execute(
                "SELECT * FROM downloads WHERE id = %s AND username = %s",
                (did, username),
            )
        ).fetchone()
    if not row:
        raise HTTPException(404, "This download does not exist.")
    return _download(row)
