"""The shaped reads the page takes in place of the generic XNAT proxy: a session's scans, their
resources, DICOM files and header, the session's files and extras, a project's people and the
prearchive, each parsed on the server from XNAT's answer as the user."""

import httpx
import pytest
from fakexnat import mock_xnat

SCANS = [
    {
        "ID": "10",
        "type": "T1",
        "series_description": "T1 AXIAL",
        "quality": "usable",
        "frames": "176",
        "xsiType": "xnat:mrScanData",
        "UID": "1.2",
        "note": "",
        "modality": "MR",
    },
    {
        "ID": "2",
        "type": "LOC",
        "series_description": "",
        "quality": "",
        "frames": "",
        "xsiType": "xnat:mrScanData",
    },
]
DUMP = [
    {"tag1": "(0008,0060)", "tag2": "", "vr": "CS", "value": "MR", "desc": "Modality"},
    {
        "tag1": "(0008,1140)",
        "tag2": "(0008,1140)",
        "vr": "SQ",
        "value": "",
        "desc": "Ref",
    },
    {
        "tag1": "(0008,1140)",
        "tag2": "(0008,1150)",
        "vr": "UI",
        "value": "1.2",
        "desc": "SOP",
    },
    {
        "tag1": "(0029,1010)",
        "tag2": "NumberOfImagesInMosaic",
        "vr": "",
        "value": "&lt;1&gt;",
        "desc": "CSA Image Header Info",
    },
]
FILES = [
    {
        "URI": "/data/experiments/E1/scans/10/resources/DICOM/files/b%201.dcm",
        "Size": "5",
    },
    {
        "URI": "/data/experiments/E1/scans/10/resources/DICOM/files/a.dcm",
        "Size": "7",
        "collection": "DICOM",
    },
    {"URI": "/data/experiments/E1/resources/NOTES/files/n.txt", "Size": "1"},
    {
        "URI": "/data/experiments/E1/assessors/A1/out/resources/SEG/files/s.dcm",
        "Size": "3",
    },
    {"URI": "/elsewhere/x", "Size": "1"},
]


def catalog(*entries: tuple[str, str | None]) -> str:
    """An XNAT DICOM catalog with an entry for each file path and its instance number."""
    rows = "".join(
        f'<cat:entry URI="{uri}"'
        + (f' instanceNumber="{n}"' if n else "")
        + ' format="DICOM" xsi:type="cat:dcmEntry"/>'
        for uri, n in entries
    )
    return (
        '<?xml version="1.0" encoding="UTF-8"?>'
        '<cat:DCMCatalog xmlns:cat="http://nrg.wustl.edu/catalog"'
        ' xmlns:xsi="http://www.w3.org/2001/XMLSchema-instance">'
        f"<cat:entries>{rows}</cat:entries></cat:DCMCatalog>"
    )


CATALOGS = {
    "/data/experiments/E1/scans/10/resources/DICOM": catalog(
        ("img10.dcm", "3"),
        ("b 1.dcm", "1"),
        ("notes.txt", None),
        ("x.dcm", None),
        ("img2.dcm", "2"),
    ),
    "/data/experiments/E1/scans/11/resources/DICOM": catalog(
        ("/data/archive/P1/arc001/S1/SCANS/11/DICOM/a.dcm", "1")
    ),
}


@pytest.fixture
def xnat(monkeypatch):
    asked = []

    def handle(request: httpx.Request) -> httpx.Response:
        path, params = request.url.path, dict(request.url.params)
        asked.append((path, params))
        result = {
            "/data/experiments/E1/scans": SCANS,
            "/data/experiments/E1/scans/10/resources": [
                {"label": "SNAPSHOTS", "format": "GIF", "file_count": "1"},
                {
                    "label": "DICOM",
                    "format": "DICOM",
                    "file_count": "3",
                    "file_size": "12",
                },
            ],
            "/data/experiments/E1/scans/11/resources": [
                {"label": "DICOM", "format": "DICOM"}
            ],
            "/data/experiments/E1/scans/11/resources/DICOM/files": [
                {"URI": f"/data/experiments/E1/scans/11/resources/1/files/{n}"}
                for n in ("img10.dcm", "img2.dcm", "catalog.xml", "IMG1.dcm")
            ],
            "/data/services/dicomdump": DUMP,
            "/data/experiments/E1/files": FILES,
            "/data/experiments/E1/assessors": [
                {
                    "ID": "A1",
                    "label": "seg",
                    "xsiType": "icr:roiCollectionData",
                    "insert_date": "2024-01-02",
                }
            ],
            "/data/projects/P1/users": [
                {
                    "login": "alice",
                    "firstname": "Alice",
                    "lastname": "Ng",
                    "email": "a@x",
                    "GROUP_ID": "P1_owner",
                    "displayname": "Owners",
                },
                {"login": "zed", "GROUP_ID": "P1_readers", "displayname": "Readers"},
            ],
            "/data/prearchive/projects": [
                {
                    "project": "P1",
                    "name": "S1_MR",
                    "subject": "S1",
                    "status": "_RECEIVING",
                    "lastmod": "2024-01-01 10:00",
                    "scan_date": "2023-12-31",
                    "timestamp": "20240101_100000",
                    "url": "/prearchive/projects/P1/20240101_100000/S1",
                },
            ],
            "/data/prearchive/projects/P1/20240101_100000/S1/logs": [
                {"date": "2024-01-01 10:02", "entry": " Conflict with E9 "},
                {"date": "2024-01-01 10:01", "entry": "Received"},
            ],
        }.get(path)
        if path == "/data/experiments/E1/resources":
            return httpx.Response(403)
        if path in CATALOGS and params == {"format": "xml"}:
            return httpx.Response(
                200, text=CATALOGS[path], headers={"content-type": "text/xml"}
            )
        if result is None:
            return httpx.Response(404)
        if (
            path == "/data/experiments/E1/scans"
            and "columns" in params
            and asked_columns[0]
        ):
            return httpx.Response(400)
        return httpx.Response(200, json={"ResultSet": {"Result": result}})

    asked_columns = [False]
    mock_xnat(monkeypatch, handle)
    return asked, asked_columns


def test_scans_come_parsed_in_id_order(xnat, signed_in):
    asked, refuse_columns = xnat
    scans = signed_in().get("/api/sessions/E1/scans").json()["scans"]
    assert [s["id"] for s in scans] == ["2", "10"]
    assert scans[1] == {
        "id": "10",
        "desc": "T1 AXIAL",
        "type": "T1",
        "quality": "usable",
        "frames": 176,
        "modality": "MR",
        "note": "",
        "uid": "1.2",
        "xsiType": "xnat:mrScanData",
    }
    assert scans[0]["desc"] == "LOC" and scans[0]["frames"] is None
    refuse_columns[0] = True
    assert len(signed_in().get("/api/sessions/E1/scans").json()["scans"]) == 2
    assert "columns" not in asked[-1][1]


def test_a_scans_resources_and_dicom_files_in_instance_order(xnat, signed_in):
    client = signed_in()
    resources = client.get("/api/sessions/E1/scans/10/resources").json()["resources"]
    assert resources[1] == {"label": "DICOM", "format": "DICOM", "count": 3, "size": 12}
    assert resources[0]["size"] is None
    urls = client.get("/api/sessions/E1/scans/10/images").json()["urls"]
    base = "/api/download/data/experiments/E1/scans/10/resources/DICOM/files/"
    assert urls == [base + n for n in ("b%201.dcm", "img2.dcm", "img10.dcm", "x.dcm")]
    urls = client.get("/api/sessions/E1/scans/11/images").json()["urls"]
    base = "/api/download/data/experiments/E1/scans/11/resources/DICOM/files/"
    assert urls == [base + n for n in ("IMG1.dcm", "img2.dcm", "img10.dcm")]


def test_the_dicom_header_comes_as_tags_with_sequences_and_csa_fields(xnat, signed_in):
    tags = signed_in().get("/api/sessions/E1/scans/10/dicom", params={"project": "P1"})
    assert tags.json()["tags"] == [
        {"tag": "(0008,0060)", "vr": "CS", "value": "MR", "name": "Modality"},
        {
            "tag": "(0008,1140)",
            "vr": "SQ",
            "value": "",
            "name": "Ref",
            "items": [
                [{"tag": "(0008,1150)", "vr": "UI", "value": "1.2", "name": "SOP"}]
            ],
        },
        {
            "tag": "(0029,1010)",
            "vr": "",
            "value": "",
            "name": "CSA Image Header Info",
            "fields": [
                {"tag": "", "vr": "", "value": "<1>", "name": "NumberOfImagesInMosaic"}
            ],
        },
    ]
    asked, _ = xnat
    assert asked[-1][1]["src"] == "/archive/projects/P1/experiments/E1/scans/10"
    bad = signed_in().get("/api/sessions/E1/scans/10/dicom", params={"project": "P/1"})
    assert bad.status_code == 404


def test_a_sessions_files_come_grouped_by_resource(xnat, signed_in):
    groups = signed_in().get("/api/sessions/E1/files").json()["groups"]
    assert [(g["kind"], g["owner"], g["label"], g["size"]) for g in groups] == [
        ("scan", "10", "DICOM", 12),
        ("session", "", "NOTES", 1),
        ("assessor", "A1", "SEG", 3),
    ]
    assert groups[0]["files"][0] == {
        "name": "b 1.dcm",
        "size": 5,
        "path": "/data/experiments/E1/scans/10/resources/DICOM/files/b%201.dcm",
    }


def test_extras_leave_out_what_xnat_refuses(xnat, signed_in):
    extras = signed_in().get("/api/sessions/E1/extras").json()
    assert extras == {
        "assessors": [
            {
                "id": "A1",
                "label": "seg",
                "type": "roi Collection",
                "detail": "icr:roiCollectionData",
                "date": "2024-01-02",
            }
        ],
        "resources": [],
    }


def test_a_projects_people_with_their_roles(xnat, signed_in):
    people = signed_in().get("/api/projects/P1/people").json()["people"]
    assert people == [
        {
            "login": "alice",
            "name": "Alice Ng",
            "email": "a@x",
            "role": "owner",
            "group": "Owners",
        },
        {
            "login": "zed",
            "name": "zed",
            "email": "",
            "role": "viewer",
            "group": "Readers",
        },
    ]


def test_the_prearchive_and_why_a_session_waits(xnat, signed_in):
    client = signed_in()
    [waiting] = client.get("/api/incoming").json()["sessions"]
    assert waiting == {
        "project": "P1",
        "name": "S1_MR",
        "subject": "S1",
        "status": "RECEIVING",
        "uploaded": "2024-01-01 10:00",
        "scanDate": "2023-12-31",
        "timestamp": "20240101_100000",
        "folder": "S1",
    }
    reason = client.get("/api/incoming/P1/20240101_100000/S1/log").json()
    assert reason == {"reason": "Conflict with E9"}


@pytest.mark.parametrize(
    "path",
    [
        "/api/sessions/..%2FE1/scans",
        "/api/sessions/E1/scans/..%2F..%2Fx/resources",
        "/api/projects/P%2F1/people",
        "/api/incoming/P1/2024%2F01/S1/log",
    ],
)
def test_shaped_reads_check_what_goes_into_xnats_path(xnat, signed_in, path):
    assert signed_in().get(path).status_code in (400, 404)
