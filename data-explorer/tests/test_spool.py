import asyncio
import os

import pytest
from data_explorer_app import spool


def chunks(n: int, size: int = 10_000) -> list[bytes]:
    return [bytes([i % 251]) * size for i in range(n)]


async def source(
    parts: list[bytes], seen: list[int] | None = None, fail_after: int | None = None
):
    for i, part in enumerate(parts):
        if fail_after is not None and i == fail_after:
            raise ConnectionError("XNAT closed the connection")
        if seen is not None:
            seen.append(i)
        yield part


def test_a_slow_reader_gets_every_byte_and_the_segments_go(tmp_path):
    parts = chunks(200)

    async def run():
        out = bytearray()
        relay = spool.relay(
            source(parts), limit=10**9, directory=str(tmp_path), segment=50_000
        )
        async for data in relay:
            out.extend(data)
            await asyncio.sleep(0)
        return bytes(out)

    assert asyncio.run(run()) == b"".join(parts)
    assert os.listdir(tmp_path) == []


def test_the_source_runs_ahead_but_no_further_than_the_limit(tmp_path):
    parts = chunks(100)
    seen: list[int] = []

    async def run():
        relay = spool.relay(source(parts, seen), limit=50_000, directory=str(tmp_path))
        first = await relay.__anext__()
        await asyncio.sleep(0.05)
        ahead = len(seen)
        rest = [data async for data in relay]
        return first + b"".join(rest), ahead

    out, ahead = asyncio.run(run())
    assert out == b"".join(parts)
    assert 2 <= ahead <= 8


def test_an_error_comes_after_what_arrived_before_it(tmp_path):
    parts = chunks(30)

    async def run():
        out = bytearray()
        relay = spool.relay(
            source(parts, fail_after=20), limit=10**9, directory=str(tmp_path)
        )
        with pytest.raises(ConnectionError):
            async for data in relay:
                out.extend(data)
        return bytes(out)

    assert asyncio.run(run()) == b"".join(parts[:20])
    assert os.listdir(tmp_path) == []


def test_stopping_early_stops_the_source_and_cleans_up(tmp_path):
    seen: list[int] = []

    async def endless():
        i = 0
        while True:
            seen.append(i)
            i += 1
            yield b"x" * 10_000
            await asyncio.sleep(0)

    async def run():
        relay = spool.relay(endless(), limit=100_000, directory=str(tmp_path))
        await relay.__anext__()
        await relay.aclose()
        count = len(seen)
        await asyncio.sleep(0.05)
        return count, len(seen)

    before, after = asyncio.run(run())
    assert before == after
    assert os.listdir(tmp_path) == []
