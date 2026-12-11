from datetime import timedelta

import pytest

from conftest import ITEMS, FakeSource, stored, version
from xnatlake.loader import Loader
from xnatlake.state import MemoryState


def sync(loader, mode):
    """The workflow's loop, in process."""
    plans = loader.plan(mode)
    for plan in plans:
        after = None
        while True:
            after = loader.load_batch(plan, after)["last"]
            if after is None:
                break
        if plan.mode != "incremental":
            loader.prune(plan)
        loader.commit(plan)
    return plans


@pytest.fixture
def source():
    s = FakeSource()
    for i in range(5):
        s.put(f"u{i}", "2026-01-01 00:00:00", **{f"k{i}": "1"})
    return s


@pytest.fixture
def loader(source, sink):
    return Loader(
        [source], sink, MemoryState(), batch_units=2, overlap=timedelta(minutes=10)
    )


def test_the_first_incremental_is_a_bulk_load_in_batches(loader, source, sink):
    plans = sync(loader, "incremental")
    assert [p.mode for p in plans] == ["bulk"]
    assert source.extracted == [["u0", "u1"], ["u2", "u3"], ["u4"]]
    assert stored(sink, ITEMS, "item_key") == [(f"k{i}",) for i in range(5)]
    assert loader.state.get("fake/items") == "2026-01-01 00:00:00"


def test_incremental_reads_only_what_changed_since_the_watermark_less_the_overlap(
    loader, source, sink
):
    sync(loader, "incremental")
    source.extracted.clear()
    source.put("u1", "2026-01-01 00:30:00", k1="2")
    source.put("u9", "2026-01-01 00:31:00", k9="1")
    plans = sync(loader, "incremental")
    assert (plans[0].mode, plans[0].since) == ("incremental", "2025-12-31 23:50:00")
    assert sorted(u for batch in source.extracted for u in batch) == [
        "u0",
        "u1",
        "u2",
        "u3",
        "u4",
        "u9",
    ]
    assert dict(stored(sink, ITEMS, "item_key", "value"))["k1"] == "2"
    assert loader.state.get("fake/items") == "2026-01-01 00:31:00"

    source.extracted.clear()
    sync(loader, "incremental")
    assert sorted(u for batch in source.extracted for u in batch) == ["u1", "u9"]


def test_an_idle_incremental_extracts_and_commits_nothing(loader, source, sink):
    sync(loader, "incremental")
    source.put("u1", "2026-01-01 01:00:00", k1="2")
    sync(loader, "incremental")
    sync(loader, "incremental")
    source.extracted.clear()
    before = version(sink, ITEMS)
    loader.state.set("fake/items", "2026-01-01 02:00:00")
    plans = sync(loader, "incremental")
    assert source.extracted == [] and version(sink, ITEMS) == before
    assert plans[0].watermark == "2026-01-01 02:00:00"


def test_rereading_the_overlap_rewrites_nothing(loader, source, sink):
    sync(loader, "incremental")
    before = version(sink, ITEMS)
    sync(loader, "incremental")
    assert version(sink, ITEMS) == before


def test_incremental_removes_a_deleted_unit(loader, source, sink):
    sync(loader, "incremental")
    source.delete("u2", "2026-01-01 00:05:00")
    sync(loader, "incremental")
    assert ("k2",) not in stored(sink, ITEMS, "item_key")
    assert len(stored(sink, ITEMS, "item_key")) == 4


def test_reconcile_repairs_what_the_change_feed_missed(loader, source, sink):
    sync(loader, "incremental")
    source.units["u1"]["items"] = {"k1": "edited without a timestamp"}
    del source.units["u3"]
    loader.state.set("fake/items", "2026-06-01 00:00:00")
    sync(loader, "incremental")
    assert dict(stored(sink, ITEMS, "item_key", "value"))["k1"] == "1"

    sync(loader, "reconcile")
    rows = dict(stored(sink, ITEMS, "item_key", "value"))
    assert (
        rows["k1"] == "edited without a timestamp"
        and "k3" not in rows
        and len(rows) == 4
    )


def test_reconcile_of_a_matching_lake_changes_nothing(loader, source, sink):
    sync(loader, "incremental")
    before = version(sink, ITEMS)
    sync(loader, "reconcile")
    assert version(sink, ITEMS) == before


def test_bulk_over_an_existing_lake_also_drops_vanished_units(loader, source, sink):
    sync(loader, "incremental")
    del source.units["u0"]
    plans = sync(loader, "bulk")
    assert plans[0].mode == "bulk"
    assert stored(sink, ITEMS, "item_key") == [(f"k{i}",) for i in range(1, 5)]


def test_an_empty_source_still_creates_the_table(sink):
    loader = Loader([FakeSource()], sink, MemoryState())
    sync(loader, "incremental")
    assert stored(sink, ITEMS, "item_key") == []
    assert loader.state.get("fake/items") is None


def test_the_watermark_is_saved_only_by_commit(loader, source):
    plan = loader.plan("incremental")[0]
    loader.load_batch(plan, None)
    assert loader.state.get("fake/items") is None


def test_the_overlap_is_reread_only_until_the_watermark_has_stood_for_that_long(
    loader, source
):
    now = [0.0]
    loader.state.clock = lambda: now[0]
    sync(loader, "incremental")

    now[0] = 9 * 60
    source.extracted.clear()
    plans = sync(loader, "incremental")
    assert plans[0].since == "2025-12-31 23:50:00" and source.extracted != []

    now[0] = 11 * 60
    source.extracted.clear()
    plans = sync(loader, "incremental")
    assert plans[0].since == "2026-01-01 00:00:00" and source.extracted == []


def test_a_change_after_the_watermark_settled_is_loaded_and_starts_a_new_overlap(
    loader, source, sink
):
    now = [0.0]
    loader.state.clock = lambda: now[0]
    sync(loader, "incremental")
    now[0] = 60 * 60
    source.put("u1", "2026-01-01 00:59:00", k1="2")
    source.extracted.clear()
    sync(loader, "incremental")
    assert source.extracted == [["u1"]]
    assert dict(stored(sink, ITEMS, "item_key", "value"))["k1"] == "2"

    now[0] = 60 * 60 + 60
    plans = sync(loader, "incremental")
    assert plans[0].since == "2026-01-01 00:49:00"
