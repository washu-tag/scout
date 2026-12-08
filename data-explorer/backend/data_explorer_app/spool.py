"""Relays a download from XNAT as fast as XNAT sends it to the browser as fast as the browser takes
it. XNAT drops a connection it can't write to for 20 seconds, so a browser that pauses (a save
prompt, a slow link) would otherwise cut the download short. What the browser hasn't taken yet
waits in segment files, each deleted once sent."""

import asyncio
import contextlib
import os
import shutil
import tempfile
from collections.abc import AsyncIterator

SEGMENT_BYTES = 32 * 1024 * 1024
READ_BYTES = 1024 * 1024


async def relay(
    source: AsyncIterator[bytes],
    limit: int,
    directory: str | None = None,
    segment: int = SEGMENT_BYTES,
) -> AsyncIterator[bytes]:
    """Yields what `source` yields, reading ahead of the consumer by at most `limit` bytes. An
    error from `source` is raised once everything before it has been yielded."""
    folder = tempfile.mkdtemp(prefix="download-", dir=directory)
    changed = asyncio.Condition()
    segments: list[str] = []
    state = {"written": 0, "read": 0, "done": False}
    failure: list[Exception] = []

    async def fill() -> None:
        out = None
        size = 0
        try:
            async for chunk in source:
                async with changed:
                    await changed.wait_for(
                        lambda: state["written"] - state["read"] < limit
                    )
                if out is None or size >= segment:
                    if out:
                        out.close()
                    path = os.path.join(folder, f"{len(segments):06d}")
                    out = open(path, "wb")
                    segments.append(path)
                    size = 0
                out.write(chunk)
                out.flush()
                size += len(chunk)
                async with changed:
                    state["written"] += len(chunk)
                    changed.notify_all()
        except Exception as exc:
            failure.append(exc)
        finally:
            if out:
                out.close()
            async with changed:
                state["done"] = True
                changed.notify_all()

    task = asyncio.create_task(fill())
    current = 0
    handle = None
    try:
        while True:
            async with changed:
                await changed.wait_for(
                    lambda: state["read"] < state["written"] or state["done"]
                )
                if state["read"] >= state["written"]:
                    if failure:
                        raise failure[0]
                    return
            if handle is None:
                handle = open(segments[current], "rb")
            data = handle.read(READ_BYTES)
            if not data:
                handle.close()
                handle = None
                os.unlink(segments[current])
                current += 1
                continue
            yield data
            async with changed:
                state["read"] += len(data)
                changed.notify_all()
    finally:
        task.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await task
        if handle:
            handle.close()
        shutil.rmtree(folder, ignore_errors=True)
