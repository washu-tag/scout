"""Postgres-backed tests need SUBJECT_BROKER_TEST_DATABASE_URL and are skipped
without it. The lake is always stubbed."""

import asyncio
import os

os.environ.setdefault("SUBJECT_BROKER_API_TOKEN", "test-token")
os.environ.setdefault("SUBJECT_BROKER_DATABASE_URL", "postgresql:///unused")

from collections.abc import Iterable

import psycopg
import pytest
import pytest_asyncio
from fastapi.testclient import TestClient

from scout_subject_broker import db
from scout_subject_broker.app import create_app
from scout_subject_broker.config import settings
from scout_subject_broker.resolver import LakeUnavailable

TEST_DB_URL = os.environ.get("SUBJECT_BROKER_TEST_DATABASE_URL", "")
AUTH = {"Authorization": "Bearer test-token"}
UNREACHABLE_DB_URL = "postgresql://nobody:nothing@127.0.0.1:1/none?connect_timeout=1"


class StubResolver:
    """Answers from linked-ID groups; a PatientID in no group is unknown to the lake."""

    def __init__(
        self, groups: Iterable[Iterable[str]] = (), delay: float = 0.0
    ) -> None:
        self.answers: dict[str, frozenset[str] | Exception] = {}
        for group in groups:
            for pid in group:
                self.answers[pid] = frozenset(group)
        self.delay = delay
        self.down = False
        self.calls: list[str] = []

    async def linked_ids(self, patient_id: str) -> frozenset[str]:
        self.calls.append(patient_id)
        if self.delay:
            await asyncio.sleep(self.delay)
        if self.down:
            raise LakeUnavailable
        answer = self.answers.get(patient_id, frozenset())
        if isinstance(answer, Exception):
            raise answer
        return answer


@pytest.fixture
def clean_db(monkeypatch):
    if not TEST_DB_URL:
        pytest.skip("SUBJECT_BROKER_TEST_DATABASE_URL not set")
    monkeypatch.setattr(settings, "database_url", TEST_DB_URL)
    with psycopg.connect(TEST_DB_URL, autocommit=True) as conn:
        for table in (
            "patient_identifier",
            "subject_label",
            "_yoyo_migration",
            "_yoyo_log",
            "_yoyo_version",
            "yoyo_lock",
        ):
            conn.execute(f"DROP TABLE IF EXISTS {table} CASCADE")
    db.apply_migrations(TEST_DB_URL)


@pytest_asyncio.fixture
async def pool(clean_db):
    p = await db.create_pool()
    yield p
    await p.close()


@pytest.fixture
def resolver() -> StubResolver:
    return StubResolver()


@pytest.fixture
def client(clean_db, resolver):
    with TestClient(create_app(resolver)) as c:
        yield c


@pytest.fixture
def client_without_db(resolver):
    """A client of an app that hasn't started, for requests refused before any
    lookup."""
    return TestClient(create_app(resolver))


@pytest.fixture
def client_with_db_down(client):
    client.portal.call(client.app.state.pool.close)
    return client


def label_counts(url: str = "") -> tuple[int, int]:
    """(subject_label rows, patient_identifier rows)."""
    with psycopg.connect(url or TEST_DB_URL) as conn:
        labels = conn.execute("SELECT count(*) FROM subject_label").fetchone()[0]
        ids = conn.execute("SELECT count(*) FROM patient_identifier").fetchone()[0]
    return labels, ids
