"""A chat works in one Trino zone, fixed by its first successful request.

The `/api/reports` tests swap the chat-zone store for an in-memory one and run
without Postgres. The rest use the real schema and are skipped unless
`REPORT_VIEWER_TEST_DATABASE_URL` is set; see test_searches.py.
"""

from __future__ import annotations

import json

import pytest
from fastapi.testclient import TestClient

from scout_report_viewer.app import create_app
from scout_report_viewer.store import get_chat_zone_store

_RESEARCH_CHAT = (
    "This conversation works with research data. Start a new conversation to "
    "work with clinical data."
)
_CLINICAL_CHAT = (
    "This conversation works with clinical data. Start a new conversation to "
    "work with research data."
)
_REPORT_SQL = "SELECT primary_report_identifier, accession_number FROM reports_latest"
_REPORT_ROW = {"primary_report_identifier": "s3://b/1", "accession_number": "A1"}
_BAR = {
    "mark": "bar",
    "encoding": {
        "x": {"field": "modality", "type": "nominal"},
        "y": {"field": "n", "type": "quantitative"},
    },
}
_CSV = ("cohort.csv", b"accession_number\nA1\n", "text/csv")


class _FakeChats:
    def __init__(self) -> None:
        self.pinned: dict[tuple[str, str], str] = {}

    async def get(self, owner_sub: str, chat_id: str) -> str | None:
        return self.pinned.get((owner_sub, chat_id))

    async def pin(self, owner_sub: str, chat_id: str, zone: str) -> str:
        return self.pinned.setdefault((owner_sub, chat_id), zone)


@pytest.fixture
def chats() -> _FakeChats:
    return _FakeChats()


@pytest.fixture
def api(chats):
    app = create_app()
    app.dependency_overrides[get_chat_zone_store] = lambda: chats
    with TestClient(app) as c:
        yield c


def _query(client, headers, zone=None, chat=None, sql="SELECT 1 AS n"):
    body = {"sql": sql}
    if zone:
        body["zone"] = zone
    if chat:
        body["owui_chat_id"] = chat
    return client.post("/api/reports/query", json=body, headers=headers)


def test_a_query_runs_in_the_zone_it_names(api, auth_headers, fake_trino):
    fake_trino(["n"], [{"n": 1}])
    fake_trino(["n"], [{"n": 1}])
    assert _query(api, auth_headers, zone="research").status_code == 200
    assert _query(api, auth_headers).status_code == 200
    assert fake_trino.zones == ["research", "clinical"]


def test_an_unknown_zone_is_refused(api, auth_headers, fake_trino):
    assert _query(api, auth_headers, zone="imaging").status_code == 422
    assert fake_trino.calls == []


def test_a_research_query_fixes_the_chat_and_clinical_calls_are_refused(
    api, auth_headers, fake_trino, chats
):
    fake_trino(["n"], [{"n": 1}])
    assert _query(api, auth_headers, zone="research", chat="c1").status_code == 200
    assert chats.pinned == {("alice", "c1"): "research"}

    fake_trino(["n"], [{"n": 1}])
    assert _query(api, auth_headers, chat="c1").status_code == 200
    assert fake_trino.zones[-1] == "research", "naming no zone follows the chat"

    refused = _query(api, auth_headers, zone="clinical", chat="c1")
    assert refused.status_code == 409
    assert refused.json()["detail"] == _RESEARCH_CHAT
    read = api.post(
        "/api/reports/read",
        json={"ids": ["A1"], "owui_chat_id": "c1"},
        headers=auth_headers,
    )
    assert read.status_code == 409
    assert len(fake_trino.calls) == 2, "a refused call runs nothing"


def test_a_failed_first_query_leaves_the_chat_free(
    api, auth_headers, fake_trino, chats
):
    fake_trino.error("PERMISSION_DENIED", "USER_ERROR")
    assert _query(api, auth_headers, chat="c1").status_code == 400
    assert chats.pinned == {}

    fake_trino(["n"], [{"n": 1}])
    assert _query(api, auth_headers, zone="research", chat="c1").status_code == 200
    assert chats.pinned == {("alice", "c1"): "research"}


def test_a_report_read_fixes_the_chat_to_clinical(api, auth_headers, fake_trino, chats):
    fake_trino(["accession_number"], [{"accession_number": "A1"}])
    read = api.post(
        "/api/reports/read",
        json={"ids": ["A1"], "id_column": "accession_number", "owui_chat_id": "c1"},
        headers=auth_headers,
    )
    assert read.status_code == 200, read.text
    refused = _query(api, auth_headers, zone="research", chat="c1")
    assert refused.status_code == 409
    assert refused.json()["detail"] == _CLINICAL_CHAT


def test_a_zone_holds_for_one_users_one_chat(
    api, auth_headers, other_auth_headers, fake_trino, chats
):
    for _ in range(4):
        fake_trino(["n"], [{"n": 1}])
    assert _query(api, auth_headers, zone="research", chat="c1").status_code == 200
    assert _query(api, auth_headers, chat="c2").status_code == 200
    assert _query(api, other_auth_headers, chat="c1").status_code == 200
    assert _query(api, auth_headers).status_code == 200
    assert chats.pinned == {
        ("alice", "c1"): "research",
        ("alice", "c2"): "clinical",
        ("bob", "c1"): "clinical",
    }


def test_a_chat_fixed_by_a_concurrent_request_refuses_this_one(
    api, auth_headers, fake_trino, chats
):
    async def nothing_yet(owner_sub: str, chat_id: str) -> None:
        return None

    chats.pinned[("alice", "c1")] = "clinical"
    chats.get = nothing_yet  # type: ignore[method-assign]
    fake_trino(["n"], [{"n": 1}])
    refused = _query(api, auth_headers, zone="research", chat="c1")
    assert refused.status_code == 409
    assert refused.json()["detail"] == _CLINICAL_CHAT


# --- Postgres-backed -----------------------------------------------------------


def _chart(client, headers, zone=None, chat="", sql="SELECT modality, 1 n FROM t"):
    body = {"sql": sql, "vega_lite_spec": _BAR, "owui_chat_id": chat}
    if zone:
        body["zone"] = zone
    return client.post("/api/plots", json=body, headers=headers)


def test_a_chart_re_runs_in_the_zone_it_was_saved_in(client, auth_headers, fake_trino):
    for zone in ("research", None):
        fake_trino(["modality", "n"], [])
        created = _chart(client, auth_headers, zone=zone)
        assert created.status_code == 200, created.text
        fake_trino(["modality", "n"], [{"modality": "MR", "n": 9}])
        viewed = client.get(f"/api/plots/{created.json()['id']}", headers=auth_headers)
        assert viewed.status_code == 200, viewed.text
    assert fake_trino.zones == ["research", "research", "clinical", "clinical"]


def test_a_chat_cannot_read_back_a_chart_from_the_other_zone(
    client, auth_headers, fake_trino
):
    fake_trino(["modality", "n"], [])
    research = _chart(client, auth_headers, zone="research", chat="c1").json()["id"]
    fake_trino(["modality", "n"], [])
    assert _chart(client, auth_headers, zone="clinical", chat="c2").status_code == 200

    refused = client.get(
        f"/api/plots/{research}", params={"owui_chat_id": "c2"}, headers=auth_headers
    )
    assert refused.status_code == 409
    fake_trino(["modality", "n"], [{"modality": "MR", "n": 9}])
    same_chat = client.get(
        f"/api/plots/{research}", params={"owui_chat_id": "c1"}, headers=auth_headers
    )
    assert same_chat.status_code == 200, same_chat.text


def test_a_research_chart_fixes_the_chat_for_every_report_route(
    client, auth_headers, fake_trino
):
    fake_trino(["modality", "n"], [])
    assert _chart(client, auth_headers, zone="research", chat="c1").status_code == 200

    form = {"owui_chat_id": "c1", "sql": _REPORT_SQL + " WHERE {{cohort}}"}
    refused = [
        _chart(client, auth_headers, zone="clinical", chat="c1"),
        _query(client, auth_headers, zone="clinical", chat="c1"),
        client.post(
            "/api/searches",
            json={"sql": _REPORT_SQL, "owui_chat_id": "c1"},
            headers=auth_headers,
        ),
        client.post(
            "/api/searches/from-file",
            files={"file": _CSV},
            data=form,
            headers=auth_headers,
        ),
        client.post(
            "/api/reports/query/from-file",
            files={"file": _CSV},
            data=form,
            headers=auth_headers,
        ),
        client.post(
            "/api/plots/from-file",
            files={"file": _CSV},
            data={**form, "vega_lite_spec": json.dumps(_BAR)},
            headers=auth_headers,
        ),
    ]
    assert [r.status_code for r in refused] == [409] * len(refused)
    assert {r.json()["detail"] for r in refused} == {_RESEARCH_CHAT}
    assert len(fake_trino.calls) == 1, "a refused call runs nothing"

    fake_trino(["modality", "n"], [])
    assert _chart(client, auth_headers, zone="research", chat="c1").status_code == 200


def test_a_search_fixes_the_chat_to_clinical(client, auth_headers, fake_trino):
    fake_trino(list(_REPORT_ROW), [_REPORT_ROW])
    created = client.post(
        "/api/searches",
        json={"sql": _REPORT_SQL, "owui_chat_id": "c1"},
        headers=auth_headers,
    )
    assert created.status_code == 201, created.text
    refused = _chart(client, auth_headers, zone="research", chat="c1")
    assert refused.status_code == 409
    assert refused.json()["detail"] == _CLINICAL_CHAT


def test_a_chart_whose_query_fails_leaves_the_chat_free(
    client, auth_headers, fake_trino
):
    fake_trino.error("PERMISSION_DENIED", "USER_ERROR")
    assert _chart(client, auth_headers, chat="c1").status_code == 400
    fake_trino(["modality", "n"], [])
    assert _chart(client, auth_headers, zone="research", chat="c1").status_code == 200
