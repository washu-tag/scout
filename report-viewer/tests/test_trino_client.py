"""Tests for the svc-principal token cache backing Trino calls."""

from __future__ import annotations

import base64
import json
import time
from unittest.mock import MagicMock, patch

import pytest

from scout_report_viewer import trino_client
from scout_report_viewer.config import settings


def _make_jwt(exp_in_seconds: int = 14400) -> str:
    now = int(time.time())
    header = base64.urlsafe_b64encode(b'{"alg":"none"}').rstrip(b"=").decode()
    payload = {
        "iat": now,
        "exp": now + exp_in_seconds,
        "aud": "trino",
        "azp": "report_viewer_svc",
    }
    body = base64.urlsafe_b64encode(json.dumps(payload).encode()).rstrip(b"=").decode()
    return f"{header}.{body}."


@pytest.fixture
def configured_svc(monkeypatch):
    monkeypatch.setattr(
        settings, "trino_auth_token_url", "https://kc.example/token", raising=False
    )
    monkeypatch.setattr(
        settings, "trino_auth_client_id", "report_viewer_svc", raising=False
    )
    monkeypatch.setattr(settings, "trino_auth_client_secret", "shh", raising=False)


def test_cache_fetches_on_first_get(configured_svc):
    cache = trino_client._SvcTokenCache()
    jwt = _make_jwt()
    mock_resp = MagicMock()
    mock_resp.json.return_value = {"access_token": jwt, "expires_in": 14400}
    mock_resp.raise_for_status.return_value = None
    with patch(
        "scout_report_viewer.trino_client.httpx.post", return_value=mock_resp
    ) as mock_post:
        token = cache.get()
        assert token == jwt
        assert mock_post.call_count == 1
        kwargs = mock_post.call_args.kwargs
        assert kwargs["data"]["grant_type"] == "client_credentials"
        assert kwargs["data"]["client_id"] == "report_viewer_svc"


def test_cache_reuses_within_lifetime(configured_svc):
    cache = trino_client._SvcTokenCache()
    jwt = _make_jwt(14400)
    mock_resp = MagicMock()
    mock_resp.json.return_value = {"access_token": jwt}
    mock_resp.raise_for_status.return_value = None
    with patch(
        "scout_report_viewer.trino_client.httpx.post", return_value=mock_resp
    ) as mock_post:
        cache.get()
        cache.get()
        cache.get()
        assert mock_post.call_count == 1


def test_cache_refetches_after_invalidate(configured_svc):
    cache = trino_client._SvcTokenCache()
    jwt = _make_jwt()
    mock_resp = MagicMock()
    mock_resp.json.return_value = {"access_token": jwt}
    mock_resp.raise_for_status.return_value = None
    with patch(
        "scout_report_viewer.trino_client.httpx.post", return_value=mock_resp
    ) as mock_post:
        cache.get()
        cache.invalidate()
        cache.get()
        assert mock_post.call_count == 2


def test_cache_raises_when_unconfigured(monkeypatch):
    monkeypatch.setattr(settings, "trino_auth_token_url", "", raising=False)
    cache = trino_client._SvcTokenCache()
    with pytest.raises(RuntimeError, match="credentials not configured"):
        cache.get()


def test_token_lifetime_prefers_jwt_claims():
    assert trino_client._token_lifetime(_make_jwt(14400), expires_in=999) == 14400


def test_token_lifetime_falls_back_to_expires_in_when_jwt_unparseable():
    assert trino_client._token_lifetime("not.a.jwt", expires_in=600) == 600


def test_token_lifetime_floor_when_nothing_useful():
    assert (
        trino_client._token_lifetime("not.a.jwt", expires_in=None)
        == trino_client._FALLBACK_LIFETIME_SECONDS
    )


class _NamedError(Exception):
    def __init__(self, error_name: str | None) -> None:
        super().__init__(error_name)
        self.error_name = error_name


@pytest.mark.parametrize(
    "error_name",
    [
        "PERMISSION_DENIED",
        "USER_CANCELED",
        "ADMINISTRATIVELY_KILLED",
        "ADMINISTRATIVELY_PREEMPTED",
    ],
)
def test_denials_and_kills_are_not_retryable(error_name: str) -> None:
    assert not trino_client.is_retryable(_NamedError(error_name))


@pytest.mark.parametrize(
    "error_name", ["COLUMN_NOT_FOUND", "EXCEEDED_TIME_LIMIT", None]
)
def test_other_failures_are_retryable(error_name: str | None) -> None:
    assert trino_client.is_retryable(_NamedError(error_name))


class _RowsCursor:
    """A cursor over `total` one-column rows that records fetches and cancels."""

    def __init__(self, total: int) -> None:
        self.description = [("n",)]
        self._rows = [[i] for i in range(total)]
        self.fetched: list[str] = []
        self.cancelled = False

    def execute(self, sql, params=None):
        pass

    def fetchall(self):
        self.fetched.append("all")
        return self._rows

    def fetchmany(self, size):
        self.fetched.append(f"many:{size}")
        return self._rows[:size]

    def cancel(self):
        self.cancelled = True


def _run_with_cursor(monkeypatch, cursor: _RowsCursor, **kwargs):
    import asyncio

    conn = MagicMock()
    conn.cursor.return_value = cursor
    monkeypatch.setattr(trino_client, "_new_conn", lambda user, zone: conn)
    return asyncio.run(trino_client.execute("SELECT n", user="alice", **kwargs))


def test_turning_trino_values_into_rows_is_timed(monkeypatch) -> None:
    from prometheus_client import REGISTRY

    def count() -> float:
        return (
            REGISTRY.get_sample_value(
                "scout_report_viewer_step_duration_seconds_count", {"step": "to_rows"}
            )
            or 0.0
        )

    before = count()
    _run_with_cursor(monkeypatch, _RowsCursor(3))
    assert count() == before + 1


def test_turning_a_large_result_into_rows_leaves_the_event_loop_free(
    monkeypatch,
) -> None:
    """Other requests are served while a large result is converted."""
    import asyncio
    import time as _t

    real = trino_client._normalize

    def slow(value):
        _t.sleep(0.05)
        return real(value)

    monkeypatch.setattr(trino_client, "_normalize", slow)
    conn = MagicMock()
    conn.cursor.return_value = _RowsCursor(6)
    monkeypatch.setattr(trino_client, "_new_conn", lambda user, zone: conn)

    async def scenario():
        ticks = 0
        query = asyncio.ensure_future(trino_client.execute("SELECT n", user="alice"))
        while not query.done():
            ticks += 1
            await asyncio.sleep(0.01)
        return ticks, await query

    ticks, (_, rows) = asyncio.run(scenario())
    assert len(rows) == 6
    assert ticks > 10


def test_the_first_rows_are_shared_from_a_small_first_read(monkeypatch) -> None:
    from scout_report_viewer import progress

    class _Consuming(_RowsCursor):
        def fetchmany(self, size):
            self.fetched.append(f"many:{size}")
            batch, self._rows = self._rows[:size], self._rows[size:]
            return batch

    cursor = _Consuming(2500)
    _, rows = _run_with_cursor(monkeypatch, cursor, progress_key="first", first_rows=3)

    assert len(rows) == 2500
    assert cursor.fetched[0] == "many:3"
    assert progress.first("first") == (["n"], [[0], [1], [2]])
    progress.drop_first("first")


def test_max_rows_reads_only_that_many_and_cancels_the_rest(monkeypatch) -> None:
    cursor = _RowsCursor(10)
    _, rows = _run_with_cursor(monkeypatch, cursor, max_rows=4)
    assert rows == [{"n": 0}, {"n": 1}, {"n": 2}, {"n": 3}]
    assert cursor.fetched == ["many:4"]
    assert cursor.cancelled


def test_max_rows_above_the_result_reads_it_all_without_a_cancel(monkeypatch) -> None:
    cursor = _RowsCursor(3)
    _, rows = _run_with_cursor(monkeypatch, cursor, max_rows=4)
    assert len(rows) == 3
    assert not cursor.cancelled


def test_without_max_rows_every_row_is_read(monkeypatch) -> None:
    cursor = _RowsCursor(10)
    _, rows = _run_with_cursor(monkeypatch, cursor)
    assert len(rows) == 10
    assert cursor.fetched == ["all"]
    assert not cursor.cancelled
