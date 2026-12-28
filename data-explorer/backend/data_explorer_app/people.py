"""Data Explorer's people: everyone who has signed in, for sharing and notices, and the requests
to join a protected project that wait for its owners, since XNAT has no API for asking."""

import re

from fastapi import HTTPException

from . import xnat
from .db import Database, iso
from .members import ROLES


class People:
    def __init__(self, db: Database):
        self.db = db

    async def seen(self, username: str, name: str) -> None:
        async with self.db.connection() as conn:
            await conn.execute(
                "INSERT INTO people (username, name) VALUES (%s, %s) ON CONFLICT (username)"
                " DO UPDATE SET name = EXCLUDED.name, seen_at = now()",
                (username, name[:200]),
            )

    async def search(self, q: str) -> list[dict]:
        like = re.sub(r"([%_\\])", r"\\\1", q.strip().lower()) + "%"
        async with self.db.connection() as conn:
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
        async with self.db.connection() as conn:
            await conn.execute(
                "INSERT INTO people (username, xnat_at) VALUES (%s, now()) ON CONFLICT (username)"
                " DO UPDATE SET xnat_at = now()"
                " WHERE people.xnat_at IS NULL OR people.xnat_at < now() - interval '1 day'",
                (username,),
            )

    async def usernames(self, logins: set[str]) -> list[str]:
        """The Scout usernames whose XNAT logins are among `logins`."""
        async with self.db.connection() as conn:
            rows = await (await conn.execute("SELECT username FROM people")).fetchall()
        return [r["username"] for r in rows if xnat.login(r["username"]) in logins]

    async def knows_xnat(self, username: str) -> bool:
        async with self.db.connection() as conn:
            row = await (
                await conn.execute(
                    "SELECT 1 FROM people WHERE username = %s AND xnat_at IS NOT NULL",
                    (username,),
                )
            ).fetchone()
        return row is not None


class AccessRequests:
    def __init__(self, db: Database):
        self.db = db

    async def ask(self, project: str, username: str, role: str, note) -> None:
        if role not in ROLES:
            raise HTTPException(400, "Ask to be an owner, member or collaborator.")
        if not isinstance(note, str) or len(note) > 1000:
            raise HTTPException(400, "That is not a valid note.")
        async with self.db.connection() as conn:
            await conn.execute(
                "INSERT INTO access_requests (project, username, role, note)"
                " VALUES (%s, %s, %s, %s) ON CONFLICT (project, username)"
                " DO UPDATE SET role = EXCLUDED.role, note = EXCLUDED.note, asked_at = now()",
                (project, username, role, note.strip()),
            )

    async def waiting(self, project: str, username: str | None = None) -> list[dict]:
        """A project's waiting requests, or only this user's own when a username is given."""
        async with self.db.connection() as conn:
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
                "askedAt": iso(r["asked_at"]),
            }
            for r in rows
        ]

    async def drop(self, project: str, username: str) -> bool:
        async with self.db.connection() as conn:
            row = await (
                await conn.execute(
                    "DELETE FROM access_requests WHERE project = %s AND username = %s RETURNING 1",
                    (project, username),
                )
            ).fetchone()
        return row is not None
