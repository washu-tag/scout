"""How the backend reads XNAT's and Trino's answers: session modalities, error statuses, the
openid plugin's no-account page and scan types."""

import asyncio

import pytest
import trino
from data_explorer_app import index, report, xnat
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
def test_a_session_without_a_modality_takes_its_types(monkeypatch, xsi, modality):
    async def rows(settings, token, path, params):
        return [{"ID": "E1", "label": "E1", "project": "P1", "xsiType": xsi}]

    monkeypatch.setattr(xnat, "rows", rows)
    found = asyncio.run(index.sessions(Settings(), "t"))
    at = found["fields"].index("modality")
    if xsi.endswith("SessionData"):
        assert [r[at] for r in found["rows"]] == [modality]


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
