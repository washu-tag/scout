"""Radiology reports from Scout, matched to sessions by accession number. Queries run in Trino as
the signed-in user, so the same row filters and column masks apply as everywhere else in Scout."""

import re

import requests
import trino
from fastapi import HTTPException
from trino.auth import JWTAuthentication

from .settings import Settings

# Any text DICOM allows in an accession number (VR SH); the query binds it as a parameter.
ACCESSION = re.compile(r"^[^\x00-\x1f\x7f\\]{1,64}$")
# The client scope that makes a user's token one Trino accepts, by token exchange.
SCOPE = "trino-audience"
NOT_SET_UP = "Scout reports are not set up for Data Explorer."
REFUSED = "Scout did not allow the report lookup."
# The report's text and its sections, and nothing else: the rest of a report row identifies
# the patient or the exam, while the images beside it are de-identified.
COLUMNS = ("report_text", "report_section_findings", "report_section_impression")


def _run(settings: Settings, token: str, sql: str, params: list, many: bool = False):
    if not settings.trino_host:
        raise HTTPException(404, NOT_SET_UP)
    session = requests.Session()
    session.verify = str(settings.trino_ca_file) if settings.trino_ca_file else True
    conn = trino.dbapi.connect(
        host=settings.trino_host,
        port=settings.trino_port,
        http_scheme="https",
        auth=JWTAuthentication(token),
        catalog=settings.trino_catalog,
        schema=settings.trino_schema,
        source="scout-data-explorer",
        http_session=session,
        request_timeout=settings.timeout_seconds,
    )
    try:
        cursor = conn.cursor()
        cursor.execute(sql, params)
        return cursor.fetchall() if many else cursor.fetchone()
    except trino.exceptions.HttpError as exc:
        # trino's client words these "error <status>: <body>".
        answered = re.match(r"error (\d{3})\b", str(exc))
        status = 403 if answered and answered[1] in ("401", "403") else 502
        raise HTTPException(status, REFUSED) from None
    except trino.exceptions.TrinoQueryError as exc:
        raise HTTPException(
            502, f"The report lookup failed: {exc.error_name}."
        ) from None
    except (trino.exceptions.TrinoConnectionError, requests.RequestException):
        raise HTTPException(
            503, "Scout's query engine is not reachable right now."
        ) from None
    finally:
        conn.close()


def lookup(
    settings: Settings, token: str, accession: str, year: int | None
) -> dict | None:
    if not ACCESSION.match(accession):
        raise HTTPException(400, "That is not an accession number.")
    sql = f"SELECT {', '.join(COLUMNS)} FROM reports_latest WHERE accession_number = ?"
    params: list = [accession]
    if year:
        sql += " AND year BETWEEN ? AND ?"
        params += [year - 1, year + 1]
    sql += " ORDER BY message_dt DESC LIMIT 1"
    row = _run(settings, token, sql, params)
    return None if row is None else dict(zip(COLUMNS, row, strict=True))
