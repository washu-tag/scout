"""UploadChoiceStore's timeout covers the query, not just the pool checkout."""

from __future__ import annotations

import asyncio

import pytest

from scout_report_viewer import store


async def _hang(*_args, **_kwargs):
    await asyncio.sleep(10)


@pytest.mark.parametrize(
    "method, args",
    [
        ("get", ("u1", "c1", "d")),
        ("remember", ("u1", "c1", "d", "epic_mrn", None)),
    ],
)
def test_a_hung_query_gives_up_after_the_timeout(monkeypatch, method, args):
    monkeypatch.setattr(store, "_CHOICE_TIMEOUT_S", 0.05)
    monkeypatch.setattr(store.UploadChoiceStore, f"_{method}", _hang)
    choices = store.UploadChoiceStore(pool=None)  # type: ignore[arg-type]

    async def run():
        loop = asyncio.get_running_loop()
        start = loop.time()
        with pytest.raises(asyncio.TimeoutError):
            await getattr(choices, method)(*args)
        return loop.time() - start

    assert asyncio.run(run()) < 1
