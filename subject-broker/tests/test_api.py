import json
import re
from pathlib import Path

import psycopg
import pytest
from fastapi.testclient import TestClient

from scout_subject_broker.app import create_app
from scout_subject_broker.config import settings
from scout_subject_broker.resolver import AmbiguousPatient

from .conftest import AUTH, UNREACHABLE_DB_URL, label_counts

URL = "/v1/subject-label"


def _error(resp) -> str:
    return resp.json()["error"]


class TestWithoutDatabase:
    def test_missing_token(self, client_without_db):
        resp = client_without_db.post(URL, json={"patientId": "123"})
        assert resp.status_code == 401
        assert _error(resp) == "unauthorized"
        assert resp.headers["WWW-Authenticate"] == "Bearer"

    def test_wrong_token(self, client_without_db):
        resp = client_without_db.post(
            URL, json={"patientId": "123"}, headers={"Authorization": "Bearer nope"}
        )
        assert resp.status_code == 401

    def test_token_checked_before_body(self, client_without_db):
        resp = client_without_db.post(URL, json={})
        assert resp.status_code == 401

    @pytest.mark.parametrize(
        "body",
        [{}, {"patientId": None}, {"patientId": 123}, {"patient_id": "123"}, []],
    )
    def test_invalid_body(self, client_without_db, body):
        resp = client_without_db.post(URL, json=body, headers=AUTH)
        assert resp.status_code == 400
        assert _error(resp) == "invalid_request"

    def test_malformed_json(self, client_without_db):
        resp = client_without_db.post(
            URL,
            content=b"{not json",
            headers={**AUTH, "Content-Type": "application/json"},
        )
        assert resp.status_code == 400
        assert _error(resp) == "invalid_request"

    @pytest.mark.parametrize(
        "patient_id", ["", " \t ", "x" * 65, "12\x003", "12\t3", "12\x7f3"]
    )
    def test_invalid_patient_id(self, client_without_db, patient_id):
        resp = client_without_db.post(URL, json={"patientId": patient_id}, headers=AUTH)
        assert resp.status_code == 400
        assert _error(resp) == "invalid_request"

    def test_startup_fails_without_database(self, resolver, monkeypatch):
        monkeypatch.setattr(settings, "database_url", UNREACHABLE_DB_URL)
        with pytest.raises(psycopg.OperationalError), TestClient(create_app(resolver)):
            pass

    def test_openapi_lists_contract_statuses(self, client_without_db):
        spec = client_without_db.get("/openapi.json").json()
        responses = spec["paths"][URL]["post"]["responses"]
        assert set(responses) == {"200", "400", "401", "409", "413", "503"}
        assert "HTTPValidationError" not in spec["components"]["schemas"]

    def test_committed_openapi_matches_the_service(self, client_without_db):
        committed = json.loads((Path(__file__).parents[1] / "openapi.json").read_text())
        assert client_without_db.get("/openapi.json").json() == committed, (
            "Regenerate openapi.json: SUBJECT_BROKER_API_TOKEN=x "
            "SUBJECT_BROKER_DATABASE_URL=x python -c "
            "'import json; from scout_subject_broker.app import app; "
            "print(json.dumps(app.openapi(), indent=2))' > openapi.json"
        )

    def test_healthz(self, client_without_db):
        assert client_without_db.get("/healthz").json() == {"status": "ok"}


class TestWithDatabase:
    def test_new_label_is_stable(self, client, resolver):
        first = client.post(URL, json={"patientId": "123"}, headers=AUTH)
        assert first.status_code == 200
        label = first.json()["subjectLabel"]
        assert re.fullmatch(r"M\d{8}", label)

        second = client.post(URL, json={"patientId": "123"}, headers=AUTH)
        assert second.json() == {"subjectLabel": label}
        assert resolver.calls == ["123"]

    def test_edge_whitespace_is_trimmed(self, client):
        a = client.post(URL, json={"patientId": " 123 \n"}, headers=AUTH).json()
        b = client.post(URL, json={"patientId": "123"}, headers=AUTH).json()
        assert a == b

    def test_inner_whitespace_is_kept(self, client):
        a = client.post(URL, json={"patientId": "12 3"}, headers=AUTH).json()
        b = client.post(URL, json={"patientId": "123"}, headers=AUTH).json()
        assert a != b

    def test_length_is_checked_after_trimming(self, client):
        resp = client.post(URL, json={"patientId": f" {'x' * 64} "}, headers=AUTH)
        assert resp.status_code == 200

    def test_unknown_request_fields_are_ignored(self, client):
        resp = client.post(URL, json={"patientId": "123", "issuer": "X"}, headers=AUTH)
        assert resp.status_code == 200

    def test_known_patient_id_works_while_lake_is_down(self, client, resolver):
        label = client.post(URL, json={"patientId": "123"}, headers=AUTH).json()
        resolver.down = True
        assert client.post(URL, json={"patientId": "123"}, headers=AUTH).json() == label

    def test_linked_patient_ids_share_a_label(self, client, resolver):
        resolver.answers.update(
            {
                "1234567": frozenset({"1234567", "123456789"}),
                "123456789": frozenset({"1234567", "123456789"}),
            }
        )
        a = client.post(URL, json={"patientId": "1234567"}, headers=AUTH).json()
        b = client.post(URL, json={"patientId": "123456789"}, headers=AUTH).json()
        assert a == b

    def test_ambiguous_patient(self, client, resolver):
        resolver.answers["123"] = AmbiguousPatient()
        resp = client.post(URL, json={"patientId": "123"}, headers=AUTH)
        assert resp.status_code == 409
        assert _error(resp) == "ambiguous_patient"
        assert label_counts() == (0, 0)

    def test_lake_down_creates_no_label(self, client, resolver):
        resolver.down = True
        resp = client.post(URL, json={"patientId": "123"}, headers=AUTH)
        assert resp.status_code == 503
        assert _error(resp) == "unavailable"
        assert "Retry-After" in resp.headers
        assert label_counts() == (0, 0)

    def test_label_prefix(self, client, monkeypatch):
        monkeypatch.setattr(settings, "label_prefix", "XNAT1")
        label = client.post(URL, json={"patientId": "123"}, headers=AUTH).json()
        assert re.fullmatch(r"XNAT1\d{8}", label["subjectLabel"])

    def test_readyz(self, client):
        assert client.get("/readyz").json() == {"status": "ok"}

    def test_readyz_fails_while_database_is_down(self, client_with_db_down):
        assert client_with_db_down.get("/readyz").status_code == 503

    def test_database_down_is_retryable(self, client_with_db_down):
        resp = client_with_db_down.post(URL, json={"patientId": "123"}, headers=AUTH)
        assert resp.status_code == 503
        assert _error(resp) == "unavailable"
        assert resp.headers["Retry-After"] == "60"

    def test_error_bodies_omit_patient_id(self, client_with_db_down):
        resp = client_with_db_down.post(
            URL, json={"patientId": "PHI-987654"}, headers=AUTH
        )
        assert "PHI-987654" not in resp.text

    def test_metrics_count_outcomes(self, client):
        client.post(URL, json={"patientId": "123"}, headers=AUTH)
        text = client.get("/metrics").text
        assert re.search(
            r'scout_subject_broker_requests_total\{outcome="new"\} [1-9]', text
        )
        assert 'scout_subject_broker_requests_total{outcome="error"}' in text
