import asyncio
import json
import logging

import pytest

from scout_subject_broker.app import build_resolver
from scout_subject_broker.config import settings
from scout_subject_broker.resolver import (
    LINKED_IDS_SQL,
    AmbiguousPatient,
    FixtureResolver,
    LakeUnavailable,
    TrinoResolver,
)


def _resolver(rows=None, error=None) -> tuple[TrinoResolver, list]:
    calls: list = []

    async def query(sql, params):
        calls.append((sql, params))
        if error:
            raise error
        return rows or []

    return TrinoResolver(query), calls


class TestTrinoResolver:
    async def test_one_patient(self):
        resolver, calls = _resolver([("sp1", True, "1234567", "123456789")])
        assert await resolver.linked_ids("1234567") == {"1234567", "123456789"}
        assert calls == [(LINKED_IDS_SQL, ["1234567", "1234567"])]

    async def test_missing_id_type_is_skipped(self):
        resolver, _ = _resolver([("sp1", True, "1234567", None)])
        assert await resolver.linked_ids("1234567") == {"1234567"}

    async def test_unknown_patient(self):
        resolver, _ = _resolver([])
        assert await resolver.linked_ids("1234567") == frozenset()

    async def test_inconsistent_patient_links_nothing(self):
        resolver, _ = _resolver([("sp1", False, "1234567", "123456789")])
        assert await resolver.linked_ids("1234567") == frozenset()

    async def test_two_patients_are_ambiguous(self):
        resolver, _ = _resolver([("sp1", True, "1", "2"), ("sp2", False, "3", "1")])
        with pytest.raises(AmbiguousPatient):
            await resolver.linked_ids("1")

    async def test_query_failure_is_unavailable(self):
        resolver, _ = _resolver(error=TimeoutError())
        with pytest.raises(LakeUnavailable):
            await resolver.linked_ids("1")

    async def test_concurrent_lookups_are_capped(self):
        running = peak = 0

        async def query(sql, params):
            nonlocal running, peak
            running += 1
            peak = max(peak, running)
            await asyncio.sleep(0.02)
            running -= 1
            return []

        resolver = TrinoResolver(query, max_concurrent=2)
        await asyncio.gather(*(resolver.linked_ids(str(i)) for i in range(6)))
        assert peak == 2

    async def test_lookups_beyond_the_queue_are_turned_away(self):
        release = asyncio.Event()

        async def query(sql, params):
            await release.wait()
            return []

        resolver = TrinoResolver(query, max_concurrent=1, max_waiting=1)
        running = asyncio.create_task(resolver.linked_ids("1"))
        waiting = asyncio.create_task(resolver.linked_ids("2"))
        await asyncio.sleep(0.01)
        with pytest.raises(LakeUnavailable):
            await resolver.linked_ids("3")
        release.set()
        assert await running == frozenset()
        assert await waiting == frozenset()

    async def test_timeout_includes_waiting_for_a_turn(self):
        async def query(sql, params):
            await asyncio.sleep(10)

        resolver = TrinoResolver(query, max_concurrent=1, lookup_timeout=0.05)
        running = asyncio.create_task(resolver.linked_ids("1"))
        await asyncio.sleep(0.01)
        with pytest.raises(LakeUnavailable):
            await resolver.linked_ids("2")
        with pytest.raises(LakeUnavailable):
            await running

    async def test_timed_out_lookup_keeps_its_turn_until_its_query_stops(self):
        stopped = asyncio.Event()
        running = peak = 0

        async def query(sql, params):
            nonlocal running, peak
            running += 1
            peak = max(peak, running)
            try:
                if params[0] == "slow":
                    try:
                        await asyncio.sleep(10)
                    except asyncio.CancelledError:
                        await stopped.wait()
                        raise
                return []
            finally:
                running -= 1

        resolver = TrinoResolver(query, max_concurrent=1, lookup_timeout=0.2)
        with pytest.raises(LakeUnavailable):
            await resolver.linked_ids("slow")
        second = asyncio.create_task(resolver.linked_ids("fast"))
        await asyncio.sleep(0.05)
        assert running == 1 and not second.done()
        stopped.set()
        assert await second == frozenset()
        assert peak == 1


class TestFixtureResolver:
    def _write(self, tmp_path, data) -> FixtureResolver:
        path = tmp_path / "patients.json"
        path.write_text(json.dumps(data))
        return FixtureResolver(path)

    async def test_linked_group(self, tmp_path):
        resolver = self._write(tmp_path, {"patients": [["1234567", " 123456789 "]]})
        assert await resolver.linked_ids("123456789") == {"1234567", "123456789"}

    async def test_unknown(self, tmp_path):
        resolver = self._write(tmp_path, {"patients": [["1"]]})
        assert await resolver.linked_ids("2") == frozenset()

    async def test_ambiguous(self, tmp_path):
        resolver = self._write(tmp_path, {"patients": [["1", "2"], ["2", "3"]]})
        with pytest.raises(AmbiguousPatient):
            await resolver.linked_ids("2")

    async def test_unavailable(self, tmp_path):
        resolver = self._write(tmp_path, {"patients": [["1"]], "unavailable": True})
        with pytest.raises(LakeUnavailable):
            await resolver.linked_ids("1")

    async def test_edits_apply_without_restart(self, tmp_path):
        resolver = self._write(tmp_path, {"patients": []})
        assert await resolver.linked_ids("1") == frozenset()
        self._write(tmp_path, {"patients": [["1", "2"]]})
        assert await resolver.linked_ids("1") == {"1", "2"}

    @pytest.mark.parametrize("content", [None, "not json", "[]"])
    async def test_unreadable_file_is_unavailable(self, tmp_path, content):
        path = tmp_path / "patients.json"
        if content is not None:
            path.write_text(content)
        with pytest.raises(LakeUnavailable):
            await FixtureResolver(path).linked_ids("1")

    def test_startup_warns_that_links_come_from_the_file(
        self, tmp_path, monkeypatch, caplog
    ):
        path = str(tmp_path / "patients.json")
        monkeypatch.setattr(settings, "resolver", "fixture")
        monkeypatch.setattr(settings, "fixture_path", path)
        assert isinstance(build_resolver(), FixtureResolver)
        [warning] = [r for r in caplog.records if r.levelno == logging.WARNING]
        assert warning.fixture_path == path
