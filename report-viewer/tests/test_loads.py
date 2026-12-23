"""A deferred search's shared load: chat's sample and the viewer wait on the one
load the search started, through Valkey, rather than running the search again."""

from __future__ import annotations

import asyncio
import threading
import time
from typing import Any

import pytest

from scout_report_viewer import cache, loads, progress, trino_client
from tests.conftest import _FakeTrinoError
from tests.test_cache import env  # noqa: F401 (fixture)

_SQL = (
    "SELECT primary_report_identifier, accession_number, modality FROM reports_latest"
)
_SQL_SCORED = (
    _SQL + " WHERE REGEXP_LIKE(COALESCE(report_section_impression, ''), '(?is)stroke')"
)
_COLUMNS = ["primary_report_identifier", "accession_number", "modality"]
_ROWS = [
    {
        "primary_report_identifier": f"r{i}",
        "accession_number": f"A{i}",
        "modality": "CT",
    }
    for i in range(25)
]


class _Trino:
    """Stands in for `trino_client.execute`. A query that isn't LIMIT 0 holds
    until `release`, reporting progress and its first rows as Trino would, and
    gives up if its handle is cancelled."""

    def __init__(self, rows: list[dict[str, Any]] = _ROWS) -> None:
        self.rows = rows
        self.calls: list[str] = []
        self.gate = threading.Event()
        self.fail: Exception | None = None
        # The evidence query reads these, shares its first rows, then fails.
        self.scored_rows: list[dict[str, Any]] = rows
        self.scored_fail: Exception | None = None

    def release(self) -> None:
        self.gate.set()

    async def execute(
        self,
        sql: str,
        user: str | None = None,
        params: Any = None,
        progress_key: str | None = None,
        handle: Any = None,
        max_rows: int | None = None,
        first_rows: int = 0,
    ) -> tuple[list[str], list[dict[str, Any]]]:
        self.calls.append(sql)
        if "LIMIT 0" in sql:
            return _COLUMNS, []
        scored_fails = self.scored_fail is not None and "ev_source" in sql
        rows = self.scored_rows if scored_fails else self.rows
        try:
            if progress_key:
                progress.report(progress_key, {"state": "RUNNING", "processedRows": 7})
                if first_rows and self.fail is None:
                    progress.first_rows(
                        progress_key,
                        _COLUMNS,
                        [[r[c] for c in _COLUMNS] for r in rows[:first_rows]],
                    )
            while not self.gate.is_set():
                if handle is not None and handle.cancelled:
                    raise trino_client.ClientDisconnected
                await asyncio.sleep(0.02)
            if scored_fails:
                raise self.scored_fail
            if self.fail is not None:
                raise self.fail
            if progress_key:
                progress.fetched(progress_key, len(self.rows))
            limit = None
            if " LIMIT " in sql:
                limit = int(sql.rsplit(" LIMIT ", 1)[1])
            return _COLUMNS, self.rows[:limit]
        finally:
            if progress_key:
                progress.finish(progress_key)

    def scans(self) -> int:
        return sum(1 for c in self.calls if "LIMIT 0" not in c)


@pytest.fixture
def trino(monkeypatch) -> _Trino:
    t = _Trino()
    monkeypatch.setattr(trino_client, "execute", t.execute)
    monkeypatch.setattr(loads, "_TICK_SECONDS", 0.05)
    return t


def _create(client, auth_headers, sql: str = _SQL) -> dict[str, Any]:
    r = client.post(
        "/api/searches",
        json={"sql": sql, "defer_sample": True},
        headers=auth_headers,
    )
    assert r.status_code == 201, r.text
    return r.json()


def _eventually(check, timeout: float = 5.0) -> Any:
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        value = check()
        if value:
            return value
        time.sleep(0.02)
    raise AssertionError("condition not met in time")


def _in_thread(fn) -> tuple[threading.Thread, list[Any]]:
    out: list[Any] = []
    t = threading.Thread(target=lambda: out.append(fn()))
    t.start()
    return t, out


def test_a_deferred_search_returns_before_its_rows_load(
    client, auth_headers, trino, env
):
    created = _create(client, auth_headers)

    assert created["sample_pending"] is True
    assert created["sample"] == []
    assert created["view_url"].endswith(created["id"])
    assert trino.calls[0].endswith("LIMIT 0")
    _eventually(lambda: trino.scans() == 1)
    trino.release()


def test_chat_gets_its_sample_while_the_rest_still_loads(
    client, auth_headers, trino, env
):
    sid = _create(client, auth_headers)["id"]

    r = client.get(f"/api/searches/{sid}/sample", headers=auth_headers)

    assert r.status_code == 200, r.text
    assert [s["primary_report_identifier"] for s in r.json()["sample"]] == [
        f"r{i}" for i in range(10)
    ]
    assert not trino.gate.is_set(), "the load is still running"
    trino.release()


def test_the_viewer_waits_on_the_load_instead_of_searching_again(
    client, auth_headers, trino, env
):
    sid = _create(client, auth_headers)["id"]
    # In flight before the load finishes, so it can't be a cache hit.
    thread, out = _in_thread(
        lambda: client.get(
            f"/api/searches/{sid}/rows?progress_id=v1", headers=auth_headers
        )
    )
    shared = _eventually(
        lambda: client.get(
            f"/api/searches/{sid}/progress?progress_id=v1", headers=auth_headers
        ).json()
    )
    assert shared["state"] == "RUNNING"

    trino.release()
    thread.join(10)

    assert out[0].status_code == 200, out[0].text
    assert len(out[0].json()["rows"]) == 25
    assert trino.scans() == 1


def test_leaving_the_viewer_stops_the_load(client, auth_headers, trino, env):
    sid = _create(client, auth_headers)["id"]

    async def leave() -> Any:
        async def receive() -> dict[str, str]:
            await asyncio.sleep(0.1)
            return {"type": "http.disconnect"}

        with pytest.raises(trino_client.ClientDisconnected):
            await loads.wait_rows(sid, "alice", receive)

    client.portal.call(leave)

    r = client.get(f"/api/searches/{sid}/sample", headers=auth_headers)
    assert r.status_code == 409, r.text
    _eventually(
        lambda: b"cancelled"
        in str(env.valkey.data.get(f"rv:v1:load:{sid}:state")).encode()
    )
    assert not trino.gate.is_set(), "stopped by the cancel, not by finishing"


def test_a_load_whose_pod_is_gone_leaves_the_viewer_to_search(
    client, auth_headers, trino, env
):
    sid = _create(client, auth_headers)["id"]
    _eventually(lambda: trino.scans() == 1)

    async def lose_the_pod() -> None:
        for task in list(cache._pending):
            task.cancel()
        await cache.wait_pending()

    client.portal.call(lose_the_pod)
    # Its lease lapses.
    del env.valkey.data[f"rv:v1:load:{sid}:state"]
    trino.release()

    r = client.get(f"/api/searches/{sid}/rows", headers=auth_headers)
    assert r.status_code == 200, r.text
    assert len(r.json()["rows"]) == 25
    assert trino.scans() == 2


def test_a_load_stopped_by_its_pod_shutting_down_hands_over_at_once(
    client, auth_headers, trino, env
):
    sid = _create(client, auth_headers)["id"]
    _eventually(lambda: trino.scans() == 1)

    async def shut_down() -> None:
        for task in list(cache._pending):
            task.cancel()
        await cache.wait_pending()

    client.portal.call(shut_down)
    trino.release()

    r = client.get(f"/api/searches/{sid}/rows", headers=auth_headers)
    assert r.status_code == 200, r.text
    assert trino.scans() == 2
    sample = client.get(f"/api/searches/{sid}/sample", headers=auth_headers)
    assert sample.status_code == 200 and len(sample.json()["sample"]) == 10


def test_a_load_read_under_other_permissions_is_not_reused(
    client, auth_headers, trino, env
):
    sid = _create(client, auth_headers)["id"]
    trino.release()
    client.portal.call(cache.wait_pending)

    env.fingerprints["alice"] = "fp-a2"
    r = client.get(f"/api/searches/{sid}/rows", headers=auth_headers)

    assert r.status_code == 200, r.text
    assert trino.scans() == 2


def test_the_viewer_reads_its_own_load_not_an_older_cached_result(
    client, auth_headers, trino, env
):
    first = _create(client, auth_headers)["id"]
    trino.release()
    client.portal.call(cache.wait_pending)
    trino.gate.clear()
    trino.rows = _ROWS[:5]
    second = _create(client, auth_headers)["id"]
    thread, out = _in_thread(
        lambda: client.get(f"/api/searches/{second}/rows", headers=auth_headers)
    )
    _eventually(lambda: trino.scans() == 2)

    trino.release()
    thread.join(10)

    assert first != second
    assert len(out[0].json()["rows"]) == 5, "the second load's rows, not the first's"


def test_a_load_whose_sql_fails_fails_chat_and_the_viewer(
    client, auth_headers, trino, env
):
    trino.fail = _FakeTrinoError("SYNTAX_ERROR", "USER_ERROR")
    sid = _create(client, auth_headers)["id"]
    trino.release()
    client.portal.call(cache.wait_pending)

    sample = client.get(f"/api/searches/{sid}/sample", headers=auth_headers)
    rows = client.get(f"/api/searches/{sid}/rows", headers=auth_headers)

    assert sample.status_code == 400 and "SYNTAX_ERROR" in sample.text
    assert rows.status_code == 502 and "SYNTAX_ERROR" in rows.text
    assert trino.scans() == 1


def test_a_load_that_fails_for_another_reason_leaves_readers_to_rerun(
    client, auth_headers, trino, env
):
    trino.fail = _FakeTrinoError("EXCEEDED_TIME_LIMIT", "INSUFFICIENT_RESOURCES")
    sid = _create(client, auth_headers)["id"]
    trino.release()
    client.portal.call(cache.wait_pending)

    sample = client.get(f"/api/searches/{sid}/sample", headers=auth_headers)
    assert sample.status_code == 502, "not an error the model can fix"

    trino.fail = None
    rows = client.get(f"/api/searches/{sid}/rows", headers=auth_headers)
    sample = client.get(f"/api/searches/{sid}/sample", headers=auth_headers)
    assert rows.status_code == 200 and len(rows.json()["rows"]) == 25
    assert sample.status_code == 200 and len(sample.json()["sample"]) == 10


def test_a_load_whose_result_cannot_be_shared_leaves_readers_to_rerun(
    client, auth_headers, trino, env, monkeypatch
):
    sid = _create(client, auth_headers)["id"]

    def boom(value: Any) -> bytes:
        raise ConnectionError("valkey write failed")

    monkeypatch.setattr(cache, "_encode", boom)
    trino.release()
    client.portal.call(cache.wait_pending)

    rows = client.get(f"/api/searches/{sid}/rows", headers=auth_headers)
    assert rows.status_code == 200 and len(rows.json()["rows"]) == 25
    assert trino.scans() == 2


def test_chat_sample_follows_a_permission_change(client, auth_headers, trino, env):
    sid = _create(client, auth_headers)["id"]
    trino.release()
    client.portal.call(cache.wait_pending)

    env.fingerprints["alice"] = "fp-a2"
    sample = client.get(f"/api/searches/{sid}/sample", headers=auth_headers)

    assert sample.status_code == 200, sample.text
    assert trino.calls[-1].endswith("LIMIT 10"), "read again under the new permissions"


def test_a_load_read_before_permissions_settled_is_not_shared(
    client, auth_headers, trino, env
):
    env.published_ms = int(time.time() * 1000)
    sid = _create(client, auth_headers)["id"]
    trino.release()
    client.portal.call(cache.wait_pending)

    sample = client.get(f"/api/searches/{sid}/sample", headers=auth_headers)
    rows = client.get(f"/api/searches/{sid}/rows", headers=auth_headers)

    assert sample.status_code == 200 and trino.calls[-2].endswith("LIMIT 10")
    assert rows.status_code == 200 and trino.scans() == 3


def test_a_load_that_outlives_its_lease_stops_without_publishing(
    client, auth_headers, trino, env
):
    sid = _create(client, auth_headers)["id"]
    _eventually(lambda: trino.scans() == 1)

    # The lease lapses while the load still runs, as after a long stall.
    del env.valkey.data[f"rv:v1:load:{sid}:state"]
    client.portal.call(cache.wait_pending)

    assert f"rv:v1:load:{sid}:state" not in env.valkey.data
    trino.release()
    rows = client.get(f"/api/searches/{sid}/rows", headers=auth_headers)
    assert rows.status_code == 200 and trino.scans() == 2


def test_chat_samples_the_attempt_that_loaded_the_rows(
    client, auth_headers, trino, env
):
    trino.scored_rows = [
        dict(r, primary_report_identifier=f"x{i}") for i, r in enumerate(_ROWS)
    ]
    trino.scored_fail = _FakeTrinoError("FUNCTION_NOT_FOUND", "USER_ERROR")
    sid = _create(client, auth_headers, _SQL_SCORED)["id"]
    _eventually(
        lambda: f"rv:v1:load:{sid}:first" in env.valkey.data
        and b"x0" in str(env.valkey.data[f"rv:v1:load:{sid}:first"]).encode()
    )
    trino.release()
    client.portal.call(cache.wait_pending)

    sample = client.get(f"/api/searches/{sid}/sample", headers=auth_headers)
    rows = client.get(f"/api/searches/{sid}/rows", headers=auth_headers)

    shown = {r["primary_report_identifier"] for r in rows.json()["rows"]}
    sampled = [r["primary_report_identifier"] for r in sample.json()["sample"]]
    assert sampled == [f"r{i}" for i in range(10)]
    assert set(sampled) <= shown


def test_a_cancel_reaches_trino_off_the_event_loop(env):
    class Recording(loads.Attempt):
        thread: threading.Thread | None = None

        def cancel(self) -> None:
            self.thread = threading.current_thread()
            super().cancel()

    async def go() -> Recording:
        await loads._put(
            loads._key("s1", "state"), {"status": loads.RUNNING, "user": "alice"}, 30
        )
        await loads._put(loads._key("s1", "cancel"), True, 30)
        attempt = Recording()
        await loads._tick("s1", "alice", "load:s1", attempt, None)
        return attempt

    attempt = asyncio.run(go())
    assert attempt.cancelled
    assert attempt.thread is not threading.main_thread()


def test_a_cancelled_wait_leaves_nothing_running():
    async def go() -> list[asyncio.Task]:
        async def never() -> None:
            return None

        async def receive() -> dict:
            await asyncio.sleep(3600)
            return {}

        waiting = asyncio.ensure_future(loads._until(never, receive))
        await asyncio.sleep(0.05)
        waiting.cancel()
        await asyncio.gather(waiting, return_exceptions=True)
        await asyncio.sleep(0)
        return [t for t in asyncio.all_tasks() if t is not asyncio.current_task()]

    assert asyncio.run(go()) == []


def test_without_the_cache_a_deferred_search_samples_on_its_own(
    client, auth_headers, trino
):
    trino.release()
    sid = _create(client, auth_headers)["id"]

    r = client.get(f"/api/searches/{sid}/sample", headers=auth_headers)

    assert r.status_code == 200, r.text
    assert len(r.json()["sample"]) == 10
    assert trino.calls[-1].endswith("LIMIT 10")


def test_another_users_load_is_neither_joined_nor_shown(
    client, auth_headers, trino, env
):
    sid = _create(client, auth_headers)["id"]

    async def as_bob() -> tuple[Any, Any]:
        return (
            await loads.get_progress(sid, "bob"),
            await loads.wait_first(sid, "bob", None),
        )

    assert client.portal.call(as_bob) == (None, None)
    trino.release()
