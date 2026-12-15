"""Persistence layer for searches and charts."""

from __future__ import annotations

import asyncio
import logging
from typing import Any

from fastapi import Depends
from psycopg.types.json import Jsonb
from psycopg_pool import AsyncConnectionPool

from . import metrics
from .db import get_pool

log = logging.getLogger(__name__)


class SearchStore:
    """Owner-scoped CRUD over the `searches` table."""

    def __init__(self, pool: AsyncConnectionPool) -> None:
        self._pool = pool

    async def insert_search(
        self,
        *,
        search_id: str,
        sql: str,
        owner_sub: str,
        match_terms: list[str] | None = None,
        match_diagnoses: list[str] | None = None,
        sql_explanation: str | None = None,
        owui_chat_id: str | None = None,
        uploaded_ids: list[str] | None = None,
    ) -> dict[str, Any]:
        with metrics.time_postgres("insert_search"):
            async with self._pool.connection() as conn:
                async with conn.cursor() as cur:
                    await cur.execute(
                        """
                        INSERT INTO searches
                          (id, sql, sql_explanation,
                           match_terms, match_diagnoses,
                           uploaded_ids, owner_sub, owui_chat_id)
                        VALUES
                          (%s, %s, %s, %s, %s, %s, %s, %s)
                        RETURNING id, sql, sql_explanation,
                                  match_terms, match_diagnoses,
                                  uploaded_ids, owner_sub, owui_chat_id, created_at
                        """,
                        (
                            search_id,
                            sql,
                            sql_explanation or "",
                            match_terms or [],
                            match_diagnoses or [],
                            uploaded_ids,
                            owner_sub,
                            owui_chat_id or "",
                        ),
                    )
                    row = await cur.fetchone()
                await conn.commit()
        assert row is not None
        return _row_to_dict(row)

    async def get_search(self, search_id: str, owner_sub: str) -> dict[str, Any] | None:
        """Owner-scoped fetch. Returns None when no row matches (wrong id or
        wrong owner) so callers can 404 without distinguishing the two."""
        with metrics.time_postgres("get_search"):
            async with self._pool.connection() as conn:
                async with conn.cursor() as cur:
                    await cur.execute(
                        """
                        SELECT id, sql, sql_explanation,
                               match_terms, match_diagnoses,
                               uploaded_ids, owner_sub, owui_chat_id, created_at
                        FROM searches
                        WHERE id = %s
                          AND owner_sub = %s
                        """,
                        (search_id, owner_sub),
                    )
                    row = await cur.fetchone()
                    if row is None:
                        return None
        return _row_to_dict(row)

    async def delete_search(self, search_id: str, owner_sub: str) -> bool:
        """Owner-scoped delete. Returns True if a row was removed."""
        with metrics.time_postgres("delete_search"):
            async with self._pool.connection() as conn:
                async with conn.cursor() as cur:
                    await cur.execute(
                        "DELETE FROM searches WHERE id = %s AND owner_sub = %s",
                        (search_id, owner_sub),
                    )
                    deleted = cur.rowcount
                await conn.commit()
        return deleted > 0

    async def list_searches(
        self, owner_sub: str, *, limit: int = 200
    ) -> list[dict[str, Any]]:
        """Return the caller's searches, newest first."""
        with metrics.time_postgres("list_searches"):
            async with self._pool.connection() as conn:
                async with conn.cursor() as cur:
                    await cur.execute(
                        """
                        SELECT id, sql, sql_explanation,
                               match_terms, match_diagnoses,
                               uploaded_ids, owner_sub, owui_chat_id, created_at
                        FROM searches
                        WHERE owner_sub = %s
                        ORDER BY created_at DESC
                        LIMIT %s
                        """,
                        (owner_sub, limit),
                    )
                    rows = await cur.fetchall()
        return [_row_to_dict(r) for r in rows]


class PlotStore:
    """Owner-scoped CRUD over the `plots` table. Stores SQL, spec, and any
    uploaded ID list, so charts are re-evaluated on view."""

    def __init__(self, pool: AsyncConnectionPool) -> None:
        self._pool = pool

    async def insert_plot(
        self,
        *,
        plot_id: str,
        sql: str,
        spec: dict[str, Any],
        owner_sub: str,
        zone: str,
        sql_explanation: str | None = None,
        owui_chat_id: str | None = None,
        uploaded_ids: list[str] | None = None,
    ) -> None:
        with metrics.time_postgres("insert_plot"):
            async with self._pool.connection() as conn:
                async with conn.cursor() as cur:
                    await cur.execute(
                        """
                        INSERT INTO plots
                          (id, sql, sql_explanation, spec, uploaded_ids,
                           owner_sub, owui_chat_id, zone)
                        VALUES (%s, %s, %s, %s, %s, %s, %s, %s)
                        """,
                        (
                            plot_id,
                            sql,
                            sql_explanation or "",
                            Jsonb(spec),
                            uploaded_ids,
                            owner_sub,
                            owui_chat_id or "",
                            zone,
                        ),
                    )
                await conn.commit()

    async def list_plots(
        self, owner_sub: str, *, limit: int = 200
    ) -> list[dict[str, Any]]:
        """Return the caller's charts, newest first. The spec is left behind -
        the listing only needs metadata, and specs are re-read on view."""
        with metrics.time_postgres("list_plots"):
            async with self._pool.connection() as conn:
                async with conn.cursor() as cur:
                    await cur.execute(
                        """
                        SELECT id, sql, sql_explanation, owner_sub,
                               owui_chat_id, created_at
                        FROM plots
                        WHERE owner_sub = %s
                        ORDER BY created_at DESC
                        LIMIT %s
                        """,
                        (owner_sub, limit),
                    )
                    rows = await cur.fetchall()
        return [
            {
                "id": id_,
                "sql": sql,
                "sql_explanation": explanation or "",
                "owner_sub": owner,
                "owui_chat_id": chat_id or "",
                "created_at": created_at,
            }
            for id_, sql, explanation, owner, chat_id, created_at in rows
        ]

    async def get_plot(self, plot_id: str, owner_sub: str) -> dict[str, Any] | None:
        with metrics.time_postgres("get_plot"):
            async with self._pool.connection() as conn:
                async with conn.cursor() as cur:
                    await cur.execute(
                        """
                        SELECT id, sql, sql_explanation, spec, uploaded_ids,
                               owner_sub, owui_chat_id, zone, created_at
                        FROM plots
                        WHERE id = %s AND owner_sub = %s
                        """,
                        (plot_id, owner_sub),
                    )
                    row = await cur.fetchone()
        if row is None:
            return None
        (
            id_,
            sql,
            explanation,
            spec,
            uploaded_ids,
            owner,
            chat_id,
            zone,
            created_at,
        ) = row
        return {
            "id": id_,
            "sql": sql,
            "sql_explanation": explanation or "",
            "spec": spec,
            "uploaded_ids": uploaded_ids,
            "owner_sub": owner,
            "owui_chat_id": chat_id or "",
            "zone": zone,
            "created_at": created_at,
        }


class ChatZoneStore:
    """The zone each chat works in, fixed by its first successful request."""

    def __init__(self, pool: AsyncConnectionPool) -> None:
        self._pool = pool

    async def get(self, owner_sub: str, chat_id: str) -> str | None:
        with metrics.time_postgres("get_chat_zone"):
            async with self._pool.connection() as conn:
                async with conn.cursor() as cur:
                    await cur.execute(
                        """
                        SELECT zone FROM chat_zones
                        WHERE owner_sub = %s AND owui_chat_id = %s
                        """,
                        (owner_sub, chat_id),
                    )
                    row = await cur.fetchone()
        return row[0] if row else None

    async def pin(self, owner_sub: str, chat_id: str, zone: str) -> str:
        """Fix the chat's zone if it has none. Returns the zone it has now."""
        with metrics.time_postgres("pin_chat_zone"):
            async with self._pool.connection() as conn:
                async with conn.cursor() as cur:
                    await cur.execute(
                        """
                        INSERT INTO chat_zones (owner_sub, owui_chat_id, zone)
                        VALUES (%s, %s, %s)
                        ON CONFLICT (owner_sub, owui_chat_id) DO NOTHING
                        """,
                        (owner_sub, chat_id, zone),
                    )
                    await cur.execute(
                        """
                        SELECT zone FROM chat_zones
                        WHERE owner_sub = %s AND owui_chat_id = %s
                        """,
                        (owner_sub, chat_id),
                    )
                    row = await cur.fetchone()
                await conn.commit()
        assert row is not None
        return row[0]


_CHOICE_TIMEOUT_S = 2.0


class UploadChoiceStore:
    """The ID column each user chose for an uploaded file in a chat, keyed by
    the file's SHA-256. Best-effort: each call, connection and query together,
    gives up after a short timeout so a database outage can't stall an upload."""

    def __init__(self, pool: AsyncConnectionPool) -> None:
        self._pool = pool

    async def get(
        self, owner_sub: str, chat_id: str, digest: str
    ) -> tuple[str, str | None] | None:
        return await asyncio.wait_for(
            self._get(owner_sub, chat_id, digest), _CHOICE_TIMEOUT_S
        )

    async def remember(
        self,
        owner_sub: str,
        chat_id: str,
        digest: str,
        id_column: str,
        id_header: str | None,
    ) -> None:
        await asyncio.wait_for(
            self._remember(owner_sub, chat_id, digest, id_column, id_header),
            _CHOICE_TIMEOUT_S,
        )

    async def _get(
        self, owner_sub: str, chat_id: str, digest: str
    ) -> tuple[str, str | None] | None:
        with metrics.time_postgres("get_upload_choice"):
            async with self._pool.connection(timeout=_CHOICE_TIMEOUT_S) as conn:
                async with conn.cursor() as cur:
                    await cur.execute(
                        """
                        SELECT id_column, id_header FROM upload_choices
                        WHERE owner_sub = %s AND owui_chat_id = %s
                          AND content_sha256 = %s
                        """,
                        (owner_sub, chat_id, digest),
                    )
                    row = await cur.fetchone()
        return (row[0], row[1]) if row else None

    async def _remember(
        self,
        owner_sub: str,
        chat_id: str,
        digest: str,
        id_column: str,
        id_header: str | None,
    ) -> None:
        with metrics.time_postgres("remember_upload_choice"):
            async with self._pool.connection(timeout=_CHOICE_TIMEOUT_S) as conn:
                async with conn.cursor() as cur:
                    await cur.execute(
                        """
                        INSERT INTO upload_choices
                          (owner_sub, owui_chat_id, content_sha256, id_column,
                           id_header)
                        VALUES (%s, %s, %s, %s, %s)
                        ON CONFLICT (owner_sub, owui_chat_id, content_sha256)
                        DO UPDATE
                          SET id_column = EXCLUDED.id_column,
                              id_header = EXCLUDED.id_header,
                              updated_at = now()
                        """,
                        (owner_sub, chat_id, digest, id_column, id_header),
                    )


def get_store(pool: AsyncConnectionPool = Depends(get_pool)) -> SearchStore:
    return SearchStore(pool)


def get_plot_store(pool: AsyncConnectionPool = Depends(get_pool)) -> PlotStore:
    return PlotStore(pool)


def get_chat_zone_store(
    pool: AsyncConnectionPool = Depends(get_pool),
) -> ChatZoneStore:
    return ChatZoneStore(pool)


def get_upload_choice_store(
    pool: AsyncConnectionPool = Depends(get_pool),
) -> UploadChoiceStore:
    return UploadChoiceStore(pool)


def _row_to_dict(row: tuple) -> dict[str, Any]:
    (
        id_,
        sql,
        sql_explanation,
        match_terms,
        match_diagnoses,
        uploaded_ids,
        owner_sub,
        owui_chat_id,
        created_at,
    ) = row
    return {
        "id": id_,
        "sql": sql,
        "sql_explanation": sql_explanation or "",
        "match_terms": match_terms or [],
        "match_diagnoses": match_diagnoses or [],
        "uploaded_ids": uploaded_ids,
        "owner_sub": owner_sub,
        "owui_chat_id": owui_chat_id or "",
        "created_at": created_at,
    }
