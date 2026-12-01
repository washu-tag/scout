import asyncio
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from scout_subject_broker import trino_client
from scout_subject_broker.config import Settings
from scout_subject_broker.trino_client import TrinoClient


def _client(**overrides) -> TrinoClient:
    values = {
        "api_token": "x",
        "trino_auth_token_url": "https://keycloak/token",
        "trino_auth_client_id": "broker@subject-broker",
        "trino_auth_client_secret": "secret",
    }
    return TrinoClient(Settings(**(values | overrides)))


@pytest.fixture
def token_endpoint(monkeypatch) -> list[dict]:
    calls: list[dict] = []

    def post(url, **kwargs):
        calls.append(kwargs)
        time.sleep(0.01)
        resp = Mock()
        resp.json.return_value = {"access_token": f"tok{len(calls)}", "expires_in": 60}
        return resp

    monkeypatch.setattr(trino_client.httpx2, "post", post)
    return calls


@pytest.fixture
def clock(monkeypatch) -> list[float]:
    now = [1000.0]
    monkeypatch.setattr(trino_client, "time", SimpleNamespace(monotonic=lambda: now[0]))
    return now


def test_token_is_cached(token_endpoint):
    client = _client()
    assert client._get_token() == "tok1"
    assert client._get_token() == "tok1"
    assert len(token_endpoint) == 1
    assert token_endpoint[0]["data"]["client_id"] == "broker@subject-broker"
    assert token_endpoint[0]["data"]["scope"] == "trino-audience"


def test_token_is_refreshed_before_it_expires(token_endpoint, clock):
    client = _client()
    assert client._get_token() == "tok1"
    clock[0] += 47
    assert client._get_token() == "tok1"
    clock[0] += 2
    assert client._get_token() == "tok2"


def test_concurrent_callers_share_one_refresh(token_endpoint):
    client = _client()
    with ThreadPoolExecutor(8) as pool:
        tokens = set(pool.map(lambda _: client._get_token(), range(8)))
    assert tokens == {"tok1"}
    assert len(token_endpoint) == 1


def test_token_fetch_trusts_the_system_store_not_trinos_ca(token_endpoint):
    _client(trino_ca_cert="/etc/scout-ca/ca.crt")._get_token()
    assert "verify" not in token_endpoint[0]


def test_missing_credentials():
    with pytest.raises(RuntimeError):
        TrinoClient(Settings(api_token="x"))._get_token()


def test_missing_client_id():
    with pytest.raises(RuntimeError):
        _client(trino_auth_client_id="")._get_token()


def test_queries_as_the_token_identity(monkeypatch, token_endpoint):
    seen: dict = {}

    def connect(**kwargs):
        seen.update(kwargs)
        conn = Mock()
        conn.cursor.return_value.fetchall.return_value = []
        return conn

    monkeypatch.setattr(trino_client, "trino_connect", connect)
    _client()._run("SELECT 1", [], [])
    assert "user" not in seen
    assert seen["http_scheme"] == "https"


async def test_cancelling_cancels_the_query_and_waits_for_its_thread(monkeypatch):
    client = _client()
    cursor = Mock()
    finished = threading.Event()

    def slow_run(sql, params, cursors):
        cursors.append(cursor)
        time.sleep(0.3)
        finished.set()
        return []

    monkeypatch.setattr(client, "_run", slow_run)
    with pytest.raises(TimeoutError):
        await asyncio.wait_for(client.query("SELECT 1", []), 0.05)
    cursor.cancel.assert_called_once()
    assert finished.is_set()
