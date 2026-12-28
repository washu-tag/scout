"""The download log: who downloaded which sessions, what and how, the plan a download tab works
from, and how far each download got as its tab reports."""

from uuid import UUID, uuid4

from fastapi import HTTPException
from psycopg.types.json import Jsonb

from .db import Database, iso, uuid_or_404

MODES = ("zip", "part", "folder", "parts")
STATES = (
    "started",
    "listing",
    "ready",
    "running",
    "paused",
    "done",
    "cancelled",
    "failed",
)
MISSING = "This download does not exist."


def _download(row) -> dict:
    return {
        "id": str(row["id"]),
        "mode": row["mode"],
        "sessions": row["sessions"],
        "scanTypes": row["scan_types"],
        "formats": row["formats"],
        "layout": row["layout"],
        "simplified": row["simplified"],
        "created": iso(row["created_at"]),
        "status": row["status"],
        "size": row["size"],
        "filesTotal": row["files_total"],
        "filesDone": row["files_done"],
        "bytesTotal": row["bytes_total"],
        "bytesDone": row["bytes_done"],
        "failed": row["failed"],
        "updated": iso(row["updated_at"]),
    }


class DownloadLog:
    def __init__(self, db: Database):
        self.db = db

    async def record(
        self,
        username: str,
        mode: str,
        plan: dict,
        catalog: str | None = None,
        size: int | None = None,
        download_id: str | None = None,
    ) -> str:
        """Logs a download. The page may name the download, so it can open the tab before the
        plan is saved; saving the same id again is a no-op for its owner."""
        if mode not in MODES:
            raise HTTPException(400, "That is not a valid download.")
        try:
            did = UUID(download_id) if download_id else uuid4()
        except (ValueError, TypeError):
            raise HTTPException(400, "That is not a valid download id.") from None
        async with self.db.connection() as conn:
            await conn.execute(
                "INSERT INTO downloads (id, username, mode, sessions, scan_types, formats,"
                " layout, simplified, catalog, size)"
                " VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s) ON CONFLICT (id) DO NOTHING",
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
                await conn.execute(
                    "SELECT username FROM downloads WHERE id = %s", (did,)
                )
            ).fetchone()
        if row["username"] != username:
            raise HTTPException(409, "That download id is taken.")
        return str(did)

    async def recent(self, username: str) -> list[dict]:
        async with self.db.connection() as conn:
            rows = await (
                await conn.execute(
                    "SELECT * FROM downloads WHERE username = %s"
                    " ORDER BY created_at DESC LIMIT 50",
                    (username,),
                )
            ).fetchall()
        return [_download(r) for r in rows]

    async def progress(self, username: str, download_id: str, body: dict) -> None:
        """Progress a download tab reports, so the user's list shows where each download got
        to."""
        did = uuid_or_404(download_id, MISSING)
        status = body.get("status")
        if status not in STATES:
            raise HTTPException(400, "That is not a valid download status.")
        numbers = []
        for key in ("filesTotal", "filesDone", "bytesTotal", "bytesDone", "failed"):
            value = body.get(key)
            if value is not None and (not isinstance(value, int) or value < 0):
                raise HTTPException(400, "Download progress must be whole numbers.")
            numbers.append(value)
        async with self.db.connection() as conn:
            result = await conn.execute(
                "UPDATE downloads SET status = %s, files_total = coalesce(%s, files_total),"
                " files_done = coalesce(%s, files_done),"
                " bytes_total = coalesce(%s, bytes_total),"
                " bytes_done = coalesce(%s, bytes_done), failed = coalesce(%s, failed),"
                " updated_at = now() WHERE id = %s AND username = %s",
                (status, *numbers, did, username),
            )
        if not result.rowcount:
            raise HTTPException(404, MISSING)

    async def get(self, username: str, download_id: str) -> dict:
        did = uuid_or_404(download_id, MISSING)
        async with self.db.connection() as conn:
            row = await (
                await conn.execute(
                    "SELECT * FROM downloads WHERE id = %s AND username = %s",
                    (did, username),
                )
            ).fetchone()
        if not row:
            raise HTTPException(404, MISSING)
        return _download(row)
