"""Shared worklists in Postgres. A worklist holds references to XNAT sessions, never their data,
and every read is narrowed to the sessions the reader's own XNAT access shows, so sharing a
worklist never shares images. Owners share, assign and change the task; readers work items."""

import json
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from datetime import datetime
from uuid import UUID, uuid4

from fastapi import HTTPException
from psycopg.types.json import Jsonb

from . import xnat
from .db import Database, iso, uuid_or_404
from .process import check_inputs
from .search import MAX_SESSIONS

KINDS = ("qc", "annotate", "process")
# What a processing worklist's command runs on: each session, or scans in each session.
LEVELS = ("session", "scan")
ROLES = ("owner", "reader")
STATES = ("todo", "done", "skipped")
LAUNCHING = "A launch from this worklist is still starting. Try again in a moment."
QUALITY = ("usable", "questionable", "unusable")
MAX_JSON = 16 * 1024
NOT_SHARED = "This worklist does not exist or is not shared with you."
# Which of these sessions the reader's XNAT access shows, asked of XNAT as the reader.
Visible = Callable[[list[str]], Awaitable[set[str]]]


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
    return uuid_or_404(value, NOT_SHARED)


class Worklists:
    def __init__(self, db: Database):
        self.db = db

    def connection(self):
        return self.db.connection()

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
                "created": iso(r["created_at"]),
                "launchedAt": iso(r["launched_at"]),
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
        if not isinstance(items, list) or not 0 < len(items) <= MAX_SESSIONS:
            raise _bad(f"A worklist holds one to {MAX_SESSIONS} sessions.")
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
        if not isinstance(sessions, list) or not 0 < len(sessions) <= MAX_SESSIONS:
            raise _bad(f"Add one to {MAX_SESSIONS} sessions at a time.")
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
            if row["n"] + len(new) > MAX_SESSIONS:
                raise _bad(f"A worklist holds up to {MAX_SESSIONS} sessions.")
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
            "created": iso(w["created_at"]),
            "launchedAt": iso(w["launched_at"]),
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
                    "doneAt": iso(i["done_at"]),
                    "result": i["result"],
                    "launchedBy": i["launched_by"],
                    "launchedAt": iso(i["launched_at"]),
                    "launchIds": i["launch_ids"] or [],
                    "launchError": i["launch_error"],
                    "launchTargets": i["launch_targets"],
                }
                for i in shown
            ],
            "activity": [
                {
                    "actor": e["actor"],
                    "action": e["action"],
                    "session": e["session_id"],
                    "detail": e["detail"],
                    "at": iso(e["at"]),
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
                free = await (
                    await conn.execute(
                        "SELECT pg_try_advisory_xact_lock(hashtextextended(%s, 0)) AS got",
                        (str(wid),),
                    )
                ).fetchone()
                if not free["got"]:
                    raise HTTPException(409, LAUNCHING)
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

    @asynccontextmanager
    async def launch_lock(self, worklist_id: str) -> AsyncIterator[None]:
        """Holds the worklist's launch lock for one launch, on a connection of its own, so its
        command can't change and no other launch from it starts meanwhile. Postgres lets it go
        should the connection drop."""
        wid = _id(worklist_id)
        async with self.connection() as conn:
            got = await (
                await conn.execute(
                    "SELECT pg_try_advisory_lock(hashtextextended(%s, 0)) AS got",
                    (str(wid),),
                )
            ).fetchone()
            if not got["got"]:
                raise HTTPException(409, LAUNCHING)
            try:
                yield
            finally:
                await conn.execute(
                    "SELECT pg_advisory_unlock(hashtextextended(%s, 0))", (str(wid),)
                )

    async def launched(
        self,
        username: str,
        worklist_id: str,
        launch_ids: dict[str, str],
        refused: dict[str, str],
        scans: dict[str, dict],
        count: int,
        at: datetime,
        group: str | None = None,
    ) -> str | None:
        """Records a member's launch: when it started and who launched each session, with the
        bulk launch XNAT ran it in, or why XNAT started nothing on it, and for a scan command the
        scans XNAT took and refused. A batch of the same `group` as a session's last one adds to
        it, so a session whose scans went to XNAT in several batches keeps every launch.
        """
        wid = _id(worklist_id)
        async with self.connection() as conn, conn.transaction():
            await self._role(conn, wid, username)
            row = await (
                await conn.execute(
                    "UPDATE worklists SET launched_at = %s WHERE id = %s"
                    " RETURNING launched_at",
                    (at, wid),
                )
            ).fetchone()
            sessions = list({**launch_ids, **refused})
            before = {
                r["session_id"]: r
                for r in await (
                    await conn.execute(
                        "SELECT session_id, launch_group, launch_ids, launch_error,"
                        " launch_targets FROM items WHERE worklist_id = %s"
                        " AND session_id = ANY(%s) FOR UPDATE",
                        (wid, sessions),
                    )
                ).fetchall()
            }
            rows = []
            for s in sessions:
                ids = [launch_ids[s]] if s in launch_ids else []
                targets = scans.get(s)
                old = before.get(s)
                if group and old and old["launch_group"] == group:
                    ids = list(dict.fromkeys([*(old["launch_ids"] or []), *ids]))
                    if old["launch_targets"] and targets:
                        targets = {
                            "launched": old["launch_targets"]["launched"]
                            + targets["launched"],
                            "refused": {
                                **old["launch_targets"]["refused"],
                                **targets["refused"],
                            },
                        }
                    targets = targets or old["launch_targets"]
                error = None if ids else refused.get(s)
                rows.append(
                    (
                        username,
                        at,
                        group,
                        Jsonb(ids),
                        error,
                        Jsonb(targets) if targets else None,
                        wid,
                        s,
                    )
                )
            async with conn.cursor() as cur:
                await cur.executemany(
                    "UPDATE items SET launched_by = %s, launched_at = %s, launch_group = %s,"
                    " launch_ids = %s, launch_error = %s, launch_targets = %s"
                    " WHERE worklist_id = %s AND session_id = %s",
                    rows,
                )
            await self._event(
                conn, wid, username, "launched", detail={"sessions": count}
            )
        return iso(row["launched_at"])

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
            or not 0 < len(sessions) <= MAX_SESSIONS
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
            "doneAt": iso(row["done_at"]),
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
