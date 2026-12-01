import asyncio
import threading
from concurrent.futures import ThreadPoolExecutor

from fastapi.testclient import TestClient

from scout_subject_broker.app import create_app
from scout_subject_broker.resolver import TrinoResolver

from .conftest import AUTH, StubResolver

URL = "/v1/subject-label"
JSON = {"Content-Type": "application/json"}


def test_large_body_is_refused_before_the_token_check(client_without_db):
    resp = client_without_db.post(URL, content=b" " * 4097, headers=JSON)
    assert resp.status_code == 413


def test_large_body_is_refused(client_without_db):
    body = {"patientId": "1", "pad": "x" * 4096}
    resp = client_without_db.post(URL, json=body, headers=AUTH)
    assert resp.status_code == 413
    assert resp.json()["error"] == "invalid_request"


def test_large_body_without_a_length_is_refused(client_without_db):
    chunks = (b" " * 1024 for _ in range(5))
    resp = client_without_db.post(URL, content=chunks, headers={**AUTH, **JSON})
    assert "content-length" not in resp.request.headers
    assert resp.status_code == 413


def test_body_at_the_limit_is_read(client_without_db):
    body = '{"patientId": ""}'.ljust(4096)
    resp = client_without_db.post(URL, content=body, headers={**AUTH, **JSON})
    assert resp.status_code == 400


async def test_reading_stops_past_the_limit():
    reads = 0

    async def receive():
        nonlocal reads
        reads += 1
        assert reads <= 64, "the body was read past the limit"
        return {"type": "http.request", "body": b" " * 1024, "more_body": True}

    sent = []

    async def send(message):
        sent.append(message)

    scope = {"type": "http", "method": "POST", "path": URL, "headers": []}
    await create_app(StubResolver())(scope, receive, send)
    assert sent[0]["status"] == 413
    assert reads == 5


def test_full_lookup_queue_is_retryable(clean_db):
    started = threading.Event()
    release = threading.Event()

    async def query(sql, params):
        started.set()
        await asyncio.to_thread(release.wait, 5)
        return []

    resolver = TrinoResolver(query, max_concurrent=1, max_waiting=0)
    with (
        TestClient(create_app(resolver)) as client,
        ThreadPoolExecutor(1) as pool,
    ):
        busy = pool.submit(client.post, URL, json={"patientId": "1"}, headers=AUTH)
        assert started.wait(5)
        resp = client.post(URL, json={"patientId": "2"}, headers=AUTH)
        release.set()
        assert busy.result().status_code == 200
    assert resp.status_code == 503
    assert resp.json()["error"] == "unavailable"
    assert resp.headers["Retry-After"] == "60"
