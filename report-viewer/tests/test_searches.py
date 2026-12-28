"""End-to-end tests for the /api/searches routes.

Skipped unless `REPORT_VIEWER_TEST_DATABASE_URL` is exported - they exercise
the real Postgres schema with a mocked Trino. Run locally with:

    docker run --rm -d -p 55432:5432 -e POSTGRES_PASSWORD=test \\
        -e POSTGRES_DB=searches_test postgres:16
    REPORT_VIEWER_TEST_DATABASE_URL=postgresql://postgres:test@localhost:55432/searches_test \\
        pytest tests/test_searches.py -v
"""

from __future__ import annotations


_SQL_HAPPY = (
    "SELECT primary_report_identifier, accession_number, modality FROM reports_latest"
)


def _sample_columns() -> list[str]:
    return ["primary_report_identifier", "accession_number", "modality"]


def _sample_rows() -> list[dict]:
    return [
        {
            "primary_report_identifier": "s3://bucket/1",
            "accession_number": "ACC1",
            "modality": "CT",
        },
        {
            "primary_report_identifier": "s3://bucket/2",
            "accession_number": "ACC2",
            "modality": "MR",
        },
        {
            "primary_report_identifier": "s3://bucket/3",
            "accession_number": "ACC3",
            "modality": "CT",
        },
    ]


def test_create_search_happy_path(client, auth_headers, fake_trino):
    fake_trino(_sample_columns(), _sample_rows())
    r = client.post(
        "/api/searches",
        json={"sql": _SQL_HAPPY},
        headers=auth_headers,
    )
    assert r.status_code == 201, r.text
    body = r.json()
    assert "count" not in body
    assert not any("COUNT(*)" in sql for sql, _ in fake_trino.calls)
    assert body["id_column"] == "primary_report_identifier"
    assert body["id"].startswith("s_")
    assert body["columns"] == _sample_columns()
    assert len(body["sample"]) == 3
    assert len(body["evidence"]) == 3
    for ev in body["evidence"]:
        # No text predicate, so nothing explains these rows.
        assert ev["matched_on"] is None
        assert ev["positive_evidence"] is None
        assert ev["matched_diagnoses"] == []
        assert "primary_report_identifier" in ev
    assert "summary" not in body
    assert body["view_url"].endswith(f"/spa/searches/{body['id']}")


def test_create_search_without_the_cache_reads_only_a_sample(
    client, auth_headers, fake_trino
):
    fake_trino(_sample_columns(), _sample_rows())
    r = client.post("/api/searches", json={"sql": _SQL_HAPPY}, headers=auth_headers)
    assert r.status_code == 201, r.text
    ((sql, _),) = fake_trino.calls
    assert sql.endswith("LIMIT 10")


def test_create_search_empty_result_is_201(client, auth_headers, fake_trino):
    fake_trino(_sample_columns(), [])
    r = client.post(
        "/api/searches",
        json={"sql": _SQL_HAPPY + " WHERE 1=0"},
        headers=auth_headers,
    )
    assert r.status_code == 201, r.text
    body = r.json()
    assert body["sample"] == []
    assert body["evidence"] == []
    assert body["columns"] == _sample_columns()


def test_create_search_missing_primary_report_identifier_is_400(
    client, auth_headers, fake_trino
):
    fake_trino(
        ["accession_number", "modality"],
        [{"accession_number": "ACC1", "modality": "CT"}],
    )
    r = client.post(
        "/api/searches",
        json={"sql": "SELECT accession_number, modality FROM reports_latest"},
        headers=auth_headers,
    )
    assert r.status_code == 400
    assert "primary_report_identifier" in r.text


def test_create_search_cancels_its_query_when_the_caller_goes_away(
    client, auth_headers, fake_trino, monkeypatch
):
    from scout_report_viewer import trino_client

    handles = []

    async def disconnected(receive, work, handle):
        work.close()
        handles.append(handle)
        raise trino_client.ClientDisconnected

    monkeypatch.setattr(trino_client, "cancel_on_disconnect", disconnected)
    r = client.post("/api/searches", json={"sql": _SQL_HAPPY}, headers=auth_headers)

    assert r.status_code == 499
    assert len(handles) == 1, "a disconnect does not retry without evidence"
    assert isinstance(handles[0], trino_client.QueryHandle)
    assert client.get("/api/searches", headers=auth_headers).json() == []


def test_create_search_missing_accession_number_is_400(
    client, auth_headers, fake_trino
):
    fake_trino(
        ["primary_report_identifier", "modality"],
        [{"primary_report_identifier": "s3://bucket/1", "modality": "CT"}],
    )
    r = client.post(
        "/api/searches",
        json={"sql": "SELECT primary_report_identifier, modality FROM reports_latest"},
        headers=auth_headers,
    )
    assert r.status_code == 400
    assert "accession_number" in r.text


def test_get_meta_returns_404_for_other_user(
    client, auth_headers, other_auth_headers, fake_trino
):
    fake_trino(_sample_columns(), _sample_rows())
    r = client.post(
        "/api/searches",
        json={"sql": _SQL_HAPPY},
        headers=auth_headers,
    )
    dsid = r.json()["id"]
    r1 = client.get(f"/api/searches/{dsid}", headers=auth_headers)
    assert r1.status_code == 200

    r2 = client.get(f"/api/searches/{dsid}", headers=other_auth_headers)
    assert r2.status_code == 404


def test_delete_by_non_owner_is_404_and_leaves_row_intact(
    client, auth_headers, other_auth_headers, fake_trino
):
    fake_trino(_sample_columns(), _sample_rows())
    dsid = client.post(
        "/api/searches",
        json={"sql": _SQL_HAPPY},
        headers=auth_headers,
    ).json()["id"]

    r = client.delete(f"/api/searches/{dsid}", headers=other_auth_headers)
    assert r.status_code == 404

    # Owner can still read it - the failed delete did not touch the row.
    r_owner = client.get(f"/api/searches/{dsid}", headers=auth_headers)
    assert r_owner.status_code == 200


_SAMPLE_COLS = ["primary_report_identifier", "accession_number", "epic_mrn"]
_SAMPLE_ROW = {
    "primary_report_identifier": "s3://bucket/1",
    "accession_number": "ACC1",
    "epic_mrn": "EPIC1",
}


def test_from_file_epic_mrn_uses_reports_latest_raw(client, auth_headers, fake_trino):
    # CSV uploads default to reports_latest and match the RAW epic_mrn column
    # (not the epic view's resolved_epic_mrn) - consistent with the chat default.
    fake_trino(["id"], [{"id": "EPIC1"}, {"id": "EPIC2"}])
    fake_trino(_SAMPLE_COLS, [_SAMPLE_ROW])
    fake_trino(["n"], [{"n": 27}])
    csv = b"epic_mrn,extra\nEPIC1,x\nEPIC2,y\nEPIC1,z\n"
    r = client.post(
        "/api/searches/from-file",
        files={"file": ("cohort.csv", csv, "text/csv")},
        data={"id_column": "epic_mrn"},
        headers=auth_headers,
    )
    assert r.status_code == 201, r.text
    body = r.json()
    assert body["id_column"] == "epic_mrn"
    assert body["column_inferred"] is False
    assert body["count"] == 27
    assert body["columns"] == _SAMPLE_COLS
    assert body["sample"] == [_SAMPLE_ROW]
    assert body["unmatched"] == []
    assert body["unmatched_count"] == 0

    meta = client.get(f"/api/searches/{body['id']}", headers=auth_headers).json()
    assert "reports_latest_epic_view" not in meta["sql"]
    assert 'contains(?, "epic_mrn")' in meta["sql"]
    assert "resolved_epic_mrn" not in meta["sql"]


def test_from_file_infers_column_from_header_alias(client, auth_headers, fake_trino):
    fake_trino(["id"], [{"id": "EPIC1"}])
    fake_trino(_SAMPLE_COLS, [_SAMPLE_ROW])
    fake_trino(["n"], [{"n": 5}])
    csv = b"MRN,Study Date\nEPIC1,2024-01-01\n"
    r = client.post(
        "/api/searches/from-file",
        files={"file": ("cohort.csv", csv, "text/csv")},
        data={},
        headers=auth_headers,
    )
    assert r.status_code == 201, r.text
    body = r.json()
    assert body["id_column"] == "epic_mrn"
    assert body["column_inferred"] is True


def test_from_file_reports_unmatched_ids(client, auth_headers, fake_trino):
    fake_trino(["id"], [{"id": "ACC1"}])
    fake_trino(_SAMPLE_COLS, [_SAMPLE_ROW])
    fake_trino(["n"], [{"n": 3}])
    csv = b"accession_number\nACC1\nACC2\nACC3\n"
    r = client.post(
        "/api/searches/from-file",
        files={"file": ("cohort.csv", csv, "text/csv")},
        data={"id_column": "accession_number"},
        headers=auth_headers,
    )
    assert r.status_code == 201, r.text
    body = r.json()
    assert body["id_column"] == "accession_number"
    assert body["unmatched_count"] == 2
    assert set(body["unmatched"]) == {"ACC2", "ACC3"}
    assert body["id_count"] == 3
    assert body["matched_id_count"] == 1


def test_from_file_multiple_candidates_prefers_accession(
    client, auth_headers, fake_trino
):
    fake_trino(["id"], [{"id": "ACC1"}])
    fake_trino(_SAMPLE_COLS, [_SAMPLE_ROW])
    fake_trino(["n"], [{"n": 1}])
    csv = b"epic_mrn,accession_number\nEPIC1,ACC1\n"
    r = client.post(
        "/api/searches/from-file",
        files={"file": ("cohort.csv", csv, "text/csv")},
        data={},
        headers=auth_headers,
    )
    assert r.status_code == 201, r.text
    body = r.json()
    assert body["id_column"] == "accession_number"
    assert body["column_inferred"] is True


def test_from_file_custom_sql_substitutes_cohort(client, auth_headers, fake_trino):
    fake_trino(["id"], [{"id": "EPIC1"}], when="SELECT DISTINCT")
    fake_trino(
        ["primary_report_identifier", "accession_number"],
        [{"primary_report_identifier": "r1", "accession_number": "A1"}],
    )
    fake_trino(["n"], [{"n": 12}])
    csv = b"epic_mrn\nEPIC1\n"
    sql = (
        "SELECT primary_report_identifier, accession_number "
        "FROM reports_latest_epic_view "
        "WHERE {{cohort}} AND modality = 'CT'"
    )
    r = client.post(
        "/api/searches/from-file",
        files={"file": ("cohort.csv", csv, "text/csv")},
        data={"id_column": "epic_mrn", "sql": sql},
        headers=auth_headers,
    )
    assert r.status_code == 201, r.text
    body = r.json()
    assert body["count"] == 12
    assert body["id_count"] == 1
    assert body["matched_id_count"] == 1
    check = [sql for sql, _ in fake_trino.calls if "SELECT DISTINCT" in sql]
    assert len(check) == 1 and "reports_curated" in check[0]

    meta = client.get(f"/api/searches/{body['id']}", headers=auth_headers).json()
    assert "{{cohort}}" not in meta["sql"]
    # The injected predicate matches the RAW id column even when the caller's
    # custom SQL targets an epic view (literal match, no resolved mapping).
    assert 'contains(?, "epic_mrn")' in meta["sql"]
    assert "resolved_epic_mrn" not in meta["sql"]
    assert "modality = 'CT'" in meta["sql"]


def test_from_file_custom_sql_with_no_matching_ids_is_201_and_says_so(
    client, auth_headers, fake_trino
):
    fake_trino(["id"], [], when="SELECT DISTINCT")
    fake_trino(["primary_report_identifier", "accession_number"], [])
    fake_trino(["n"], [{"n": 0}])
    csv = b"epic_mrn\nEPIC1\nEPIC2\n"
    sql = (
        "SELECT primary_report_identifier, accession_number FROM reports_latest "
        "WHERE {{cohort}} AND year <= 1990"
    )
    r = client.post(
        "/api/searches/from-file",
        files={"file": ("cohort.csv", csv, "text/csv")},
        data={"id_column": "epic_mrn", "sql": sql},
        headers=auth_headers,
    )
    assert r.status_code == 201, r.text
    body = r.json()
    assert body["count"] == 0
    assert body["id_count"] == 2
    assert body["matched_id_count"] == 0
    assert body["unmatched_count"] == 2


def test_from_file_custom_sql_survives_a_failed_id_check(
    client, auth_headers, fake_trino
):
    fake_trino.error(when="SELECT DISTINCT")
    fake_trino(
        ["primary_report_identifier", "accession_number"],
        [{"primary_report_identifier": "r1", "accession_number": "A1"}],
    )
    fake_trino(["n"], [{"n": 1}])
    csv = b"epic_mrn\nEPIC1\n"
    sql = (
        "SELECT primary_report_identifier, accession_number FROM reports_latest "
        "WHERE {{cohort}}"
    )
    r = client.post(
        "/api/searches/from-file",
        files={"file": ("cohort.csv", csv, "text/csv")},
        data={"id_column": "epic_mrn", "sql": sql},
        headers=auth_headers,
    )
    assert r.status_code == 201, r.text
    body = r.json()
    assert body["count"] == 1
    assert body["matched_id_count"] is None
    assert body["unmatched_count"] == 0


def test_from_file_missing_cohort_placeholder_is_400(client, auth_headers, fake_trino):
    csv = b"epic_mrn\nEPIC1\n"
    r = client.post(
        "/api/searches/from-file",
        files={"file": ("cohort.csv", csv, "text/csv")},
        data={
            "id_column": "epic_mrn",
            "sql": "SELECT primary_report_identifier FROM reports_latest_epic_view",
        },
        headers=auth_headers,
    )
    assert r.status_code == 400
    assert "{{cohort}}" in r.text


def test_query_from_file_returns_rows_and_substitutes_cohort(
    client, auth_headers, fake_trino
):
    fake_trino(
        ["modality", "n"],
        [{"modality": "CT", "n": 5}, {"modality": "MR", "n": 3}],
    )
    csv = b"epic_mrn\nEPIC1\n"
    sql = (
        "SELECT modality, COUNT(*) AS n FROM reports_latest_epic_view "
        "WHERE {{cohort}} GROUP BY modality"
    )
    r = client.post(
        "/api/reports/query/from-file",
        files={"file": ("cohort.csv", csv, "text/csv")},
        data={"id_column": "epic_mrn", "sql": sql},
        headers=auth_headers,
    )
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["id_column"] == "epic_mrn"
    assert body["column_inferred"] is False
    assert body["rows"] == [
        {"modality": "CT", "n": 5},
        {"modality": "MR", "n": 3},
    ]


def test_search_meta_exposes_the_executed_sql() -> None:
    """The rewrite happens server-side, so the viewer cannot show what really
    ran unless the metadata carries it."""
    from datetime import datetime, timezone

    from scout_report_viewer.routes.searches import _meta_from_row

    row = {
        "id": "s1",
        "sql": (
            "SELECT primary_report_identifier FROM reports_latest "
            "WHERE REGEXP_LIKE(COALESCE(report_section_impression, ''), '(?is)stroke')"
        ),
        "owner_sub": "u1",
        "created_at": datetime(2026, 1, 1, tzinfo=timezone.utc),
    }
    assert _meta_from_row(row).executed_sql == ""
    executed = _meta_from_row(row, with_executed=True).executed_sql
    assert "ev_positive_span" in executed
    assert row["sql"][row["sql"].index("FROM reports_latest") :] in executed


def test_search_meta_executed_sql_is_empty_when_nothing_to_explain() -> None:
    from datetime import datetime, timezone

    row = {
        "id": "s2",
        "sql": "SELECT primary_report_identifier FROM reports_latest WHERE modality = 'MR'",
        "owner_sub": "u1",
        "created_at": datetime(2026, 1, 1, tzinfo=timezone.utc),
    }
    from scout_report_viewer.routes.searches import _meta_from_row

    assert _meta_from_row(row, with_executed=True).executed_sql == ""


_SQL_SCORED = (
    "SELECT primary_report_identifier, accession_number, modality FROM reports_latest "
    "WHERE REGEXP_LIKE(COALESCE(report_section_impression, ''), '(?is)stroke')"
)


def test_rows_fall_back_when_the_rewrite_raises(
    client, auth_headers, fake_trino, monkeypatch
):
    """The plan reads model-written SQL, so a shape it cannot handle must cost
    the evidence and not the cohort."""
    fake_trino(_sample_columns(), _sample_rows())
    created = client.post(
        "/api/searches", json={"sql": _SQL_SCORED}, headers=auth_headers
    )
    assert created.status_code == 201, created.text

    import scout_report_viewer.evidence as evidence

    def boom(_sql: str):
        raise RuntimeError("unhandled sql shape")

    # The plan itself, not with_evidence: the guard lives inside it.
    monkeypatch.setattr(evidence, "build_plan", boom)
    before = len(fake_trino.calls)
    fake_trino(_sample_columns(), _sample_rows())
    r = client.get(f"/api/searches/{created.json()['id']}/rows", headers=auth_headers)
    assert r.status_code == 200, r.text
    assert len(r.json()["rows"]) == 3
    # One attempt only: the rewrite never ran, so there was nothing to retry.
    sent = [sql for sql, _ in fake_trino.calls[before:]]
    assert len(sent) == 1
    assert "ev_source" not in sent[0]


def test_rows_fall_back_when_trino_rejects_the_rewrite(
    client, auth_headers, fake_trino
):
    """Projection-only, but it can still name a column the outer query does
    not expose."""
    fake_trino(_sample_columns(), _sample_rows())
    created = client.post(
        "/api/searches", json={"sql": _SQL_SCORED}, headers=auth_headers
    )
    assert created.status_code == 201, created.text

    before = len(fake_trino.calls)
    fake_trino.error()
    fake_trino(_sample_columns(), _sample_rows())
    r = client.get(f"/api/searches/{created.json()['id']}/rows", headers=auth_headers)
    assert r.status_code == 200, r.text
    assert len(r.json()["rows"]) == 3
    sent = [sql for sql, _ in fake_trino.calls[before:]]
    # Scored first, then the model's own sql once Trino rejected it.
    assert len(sent) == 2
    assert "ev_source" in sent[0]
    assert "ev_source" not in sent[1]


def test_rows_do_not_retry_a_permission_denial(client, auth_headers, fake_trino):
    fake_trino(_sample_columns(), _sample_rows())
    created = client.post(
        "/api/searches", json={"sql": _SQL_SCORED}, headers=auth_headers
    )
    assert created.status_code == 201, created.text

    before = len(fake_trino.calls)
    fake_trino.error("PERMISSION_DENIED")
    r = client.get(f"/api/searches/{created.json()['id']}/rows", headers=auth_headers)
    assert r.status_code == 502, r.text
    sent = [sql for sql, _ in fake_trino.calls[before:]]
    assert len(sent) == 1
    assert "ev_source" in sent[0]


def test_create_falls_back_when_the_rewrite_raises(
    client, auth_headers, fake_trino, monkeypatch
):
    """The sample query takes the same path as /rows, so it needs the same
    guarantee: no evidence rather than no search."""
    import scout_report_viewer.evidence as evidence

    def boom(_sql: str):
        raise RuntimeError("unhandled sql shape")

    monkeypatch.setattr(evidence, "build_plan", boom)
    fake_trino(_sample_columns(), _sample_rows())
    r = client.post("/api/searches", json={"sql": _SQL_SCORED}, headers=auth_headers)
    assert r.status_code == 201, r.text
    assert len(r.json()["sample"]) == 3
    sent = [sql for sql, _ in fake_trino.calls]
    assert len(sent) == 1
    assert "ev_source" not in sent[0]
    for ev in r.json()["evidence"]:
        assert ev["matched_on"] is None


def test_create_falls_back_when_trino_rejects_the_rewrite(
    client, auth_headers, fake_trino
):
    """Same guarantee as /rows: the sample query retries what the model wrote."""
    fake_trino.error()
    fake_trino(_sample_columns(), _sample_rows())
    r = client.post("/api/searches", json={"sql": _SQL_SCORED}, headers=auth_headers)
    assert r.status_code == 201, r.text
    assert len(r.json()["sample"]) == 3
    sent = [sql for sql, _ in fake_trino.calls]
    # Scored first, then the model's own sql once Trino rejected it.
    assert len(sent) == 2
    assert "ev_source" in sent[0]
    assert "ev_source" not in sent[1]
    for ev in r.json()["evidence"]:
        assert ev["matched_on"] is None
