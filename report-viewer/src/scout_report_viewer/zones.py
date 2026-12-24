"""One Trino zone per chat, fixed by the chat's first successful request."""

from __future__ import annotations

from fastapi import HTTPException, status

from .auth import User
from .config import settings
from .store import ChatZoneStore


def _other_zone(pinned: str, asked: str) -> HTTPException:
    return HTTPException(
        status_code=status.HTTP_409_CONFLICT,
        detail=(
            f"This conversation works with {pinned} data. Start a new "
            f"conversation to work with {asked} data."
        ),
    )


async def resolve_zone(
    chats: ChatZoneStore,
    user: User,
    owui_chat_id: str | None,
    asked: str | None = None,
) -> str:
    """The zone this request runs in. A request that names none runs in the
    chat's zone, or `settings.trino_zone` when the chat has none yet. 409 when
    it names a zone other than the chat's."""
    pinned = await chats.get(user.sub, owui_chat_id) if owui_chat_id else None
    if asked is None:
        return pinned or settings.trino_zone
    if pinned and pinned != asked:
        raise _other_zone(pinned, asked)
    return asked


async def pin_zone(
    chats: ChatZoneStore, user: User, owui_chat_id: str | None, zone: str
) -> None:
    """Fix the chat to `zone`. Call once the request's queries have succeeded,
    so a query refused for naming the wrong zone leaves the chat free. 409 when
    a concurrent request fixed the chat to another zone first."""
    if owui_chat_id:
        pinned = await chats.pin(user.sub, owui_chat_id, zone)
        if pinned != zone:
            raise _other_zone(pinned, zone)
