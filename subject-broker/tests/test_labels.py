import asyncio
import itertools

import pytest

from scout_subject_broker import labels
from scout_subject_broker.labels import Outcome, assign
from scout_subject_broker.resolver import AmbiguousPatient, LakeUnavailable

from .conftest import StubResolver, label_counts


async def _seed(pool, patient_id: str, label: str) -> None:
    async with pool.connection() as conn:
        await conn.execute(
            "INSERT INTO subject_label (label) VALUES (%s) ON CONFLICT DO NOTHING",
            (label,),
        )
        await conn.execute(
            "INSERT INTO patient_identifier (patient_id, subject_label) VALUES (%s, %s)",
            (patient_id, label),
        )


async def test_new_then_known(pool):
    resolver = StubResolver()
    first = await assign(pool, resolver, "123", "M")
    assert first.outcome is Outcome.NEW
    second = await assign(pool, resolver, "123", "M")
    assert second == labels.Assignment(first.label, Outcome.KNOWN)
    assert resolver.calls == ["123"]


async def test_linked(pool):
    resolver = StubResolver([{"A", "B"}])
    a = await assign(pool, resolver, "A", "M")
    b = await assign(pool, resolver, "B", "M")
    assert b == labels.Assignment(a.label, Outcome.LINKED)
    assert label_counts() == (1, 2)


async def test_split_takes_earliest_label(pool):
    await _seed(pool, "A", "M00000001")
    await asyncio.sleep(0.01)
    await _seed(pool, "B", "M00000002")
    resolver = StubResolver([{"A", "B", "C"}])
    result = await assign(pool, resolver, "C", "M")
    assert result == labels.Assignment("M00000001", Outcome.SPLIT)


async def test_lake_ids_are_normalized(pool):
    await _seed(pool, "123456789", "M00000001")
    resolver = StubResolver()
    resolver.answers["1234567"] = frozenset({"1234567", " 123456789 "})
    result = await assign(pool, resolver, "1234567", "M")
    assert result.label == "M00000001"


async def test_label_collision_is_retried(pool, monkeypatch):
    digits = itertools.chain([1, 1, 2])
    monkeypatch.setattr(labels, "_random_digits", lambda: next(digits))
    resolver = StubResolver()
    assert (await assign(pool, resolver, "A", "M")).label == "M00000001"
    assert (await assign(pool, resolver, "B", "M")).label == "M00000002"


async def test_label_space_exhausted(pool, monkeypatch):
    monkeypatch.setattr(labels, "_random_digits", lambda: 7)
    resolver = StubResolver()
    await assign(pool, resolver, "A", "M")
    with pytest.raises(RuntimeError):
        await assign(pool, resolver, "B", "M")
    assert label_counts() == (1, 1)


async def test_ambiguous_creates_nothing(pool):
    resolver = StubResolver()
    resolver.answers["A"] = AmbiguousPatient()
    with pytest.raises(AmbiguousPatient):
        await assign(pool, resolver, "A", "M")
    assert label_counts() == (0, 0)


async def test_lake_unavailable_creates_nothing(pool):
    resolver = StubResolver()
    resolver.down = True
    with pytest.raises(LakeUnavailable):
        await assign(pool, resolver, "A", "M")
    assert label_counts() == (0, 0)


async def test_parallel_requests_for_linked_ids_get_one_label(pool):
    resolver = StubResolver([{"A", "B"}], delay=0.05)
    results = await asyncio.gather(
        *(assign(pool, resolver, pid, "M") for pid in ["A", "B"] * 8)
    )
    assert len({r.label for r in results}) == 1
    assert label_counts() == (1, 2)


async def test_parallel_requests_for_one_unknown_id_get_one_label(pool):
    resolver = StubResolver(delay=0.05)
    results = await asyncio.gather(
        *(assign(pool, resolver, "A", "M") for _ in range(16))
    )
    assert len({r.label for r in results}) == 1
    assert label_counts() == (1, 1)
