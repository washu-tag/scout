"""How the backend reads XNAT's and Trino's answers: session modalities, error statuses, the
openid plugin's no-account page, scan types, search columns and counts."""

import pytest
import trino
from data_explorer_app import report, search, views, xnat
from data_explorer_app.app import SCAN_XSI
from data_explorer_app.settings import Settings
from fastapi import HTTPException


@pytest.mark.parametrize(
    ("xsi", "modality"),
    [
        ("xnat:petSessionData", "PT"),
        ("xnat:petmrSessionData", "PT\\MR"),
        ("xnat:mrSessionData", "MR"),
        ("xnat:ecgSessionData", ""),
    ],
)
def test_a_session_without_a_modality_takes_its_types(xsi, modality):
    part = search.Part(xsi, "S", 1, {"id": "c1", "modality": "c2"})
    assert search.session({"key": "E1", "c2": ""}, part)["modality"] == modality
    assert search.session({"key": "E1", "c2": "OT"}, part)["modality"] == "OT"
    rest = views.rest_session({"ID": "E1", "label": "E1", "xsiType": xsi})
    assert rest["modality"] == modality


@pytest.mark.parametrize(
    ("message", "status"),
    [
        ("error 403: denied", 403),
        ("error 401: sign in", 403),
        ("error 500: id 00403_ab", 502),
    ],
)
def test_trinos_status_comes_from_its_status_not_its_body(monkeypatch, message, status):
    class Cursor:
        def execute(self, sql, params):
            raise trino.exceptions.HttpError(message)

    class Connection:
        def cursor(self):
            return Cursor()

        def close(self):
            pass

    monkeypatch.setattr(trino.dbapi, "connect", lambda **kwargs: Connection())
    with pytest.raises(HTTPException) as exc:
        report.lookup(Settings(trino_host="trino"), "t", "A1", 2020)
    assert exc.value.status_code == status


def test_the_openid_plugins_no_account_page_is_read_in_any_case():
    page = b"<p><b>Message</b> No XNAT account is mapped to this OpenID identity</p>"
    assert xnat._refused(401, page).status_code == 409


@pytest.mark.parametrize(
    "xsi", ["xnat:ctScanData", "xnat:xa3DScanData", "xnat:dx3DCraniofacialScanData"]
)
def test_scan_types_may_hold_digits(xsi):
    assert SCAN_XSI.match(xsi)


def test_a_search_column_without_a_header_or_key_is_left_out():
    found = {
        "Columns": [{"header": "id", "key": "a_id"}, {"key": "b"}, {"header": "c"}, 1]
    }
    assert xnat.columns(found) == {"id": "a_id"}


@pytest.mark.parametrize(
    ("value", "number"), [(7, 7), ("12", 12), (" 3 ", 3), (None, 0), ("x", 0), (-2, 0)]
)
def test_xnats_counts_are_read_leniently(value, number):
    assert xnat.count(value) == number


def test_a_listing_that_is_not_json_is_xnats_fault(monkeypatch):
    import asyncio

    async def fetch(settings, token, path, query, limit):
        return b"{not json", "application/json"

    monkeypatch.setattr(xnat, "fetch", fetch)
    with pytest.raises(HTTPException) as exc:
        asyncio.run(xnat.rows(Settings(), "t", "/data/projects", {}))
    assert (exc.value.status_code, exc.value.detail) == (502, xnat.NOT_JSON)
