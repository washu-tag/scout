import json

import pyarrow as pa
import pytest
from pydicom.dataset import FileDataset, FileMetaDataset
from pydicom.uid import ExplicitVRLittleEndian, generate_uid

from xnatlake.sources import dicom_files
from xnatlake.sources.base import Feed
from xnatlake.sources.dicom_files import DicomFileSource, parse_dir
from xnatlake.sources.header_fields import HEADER_SCHEMA
from xnatlake.tables import SERIES, SERIES_HEADERS

CT = "1.2.840.10008.5.1.4.1.1.2"


def write_dicom(folder, name="1.dcm", **attrs):
    folder.mkdir(parents=True, exist_ok=True)
    meta = FileMetaDataset()
    meta.MediaStorageSOPClassUID, meta.MediaStorageSOPInstanceUID = CT, generate_uid()
    meta.TransferSyntaxUID = ExplicitVRLittleEndian
    ds = FileDataset(str(folder / name), {}, file_meta=meta, preamble=b"\0" * 128)
    ds.SOPClassUID, ds.SOPInstanceUID = CT, meta.MediaStorageSOPInstanceUID
    ds.Modality, ds.Rows, ds.Columns, ds.SliceThickness = "CT", 512, 512, "2.5"
    ds.ImageType = ["ORIGINAL", "PRIMARY"]
    ds.PixelData = b"\0" * 2048
    for k, v in attrs.items():
        setattr(ds, k, v)
    ds.save_as(str(folder / name))
    return str(folder)


def series_rows(*rows):
    cols = [
        "series_key",
        "study_key",
        "access_scope",
        "access_type",
        "files_location",
        "files_revision",
    ]
    return pa.table(
        {c: pa.array([r[i] for r in rows], pa.string()) for i, c in enumerate(cols)}
    )


def headers(source, units):
    return {
        r["series_key"]: r
        for r in source.extract(units)[SERIES_HEADERS.name].to_pylist()
    }


@pytest.fixture
def source(sink):
    sessions = Feed(
        "sessions", [], lambda *a: [], lambda u: {}, lambda s: None, lambda: None
    )
    return DicomFileSource(sink, sessions, workers=1)


def test_parse_dir_reads_typed_fields_and_the_whole_header_without_pixels(tmp_path):
    out = parse_dir(write_dicom(tmp_path / "s1", SeriesDescription="AX T1"))
    assert out["parse_status"] == "ok" and out["source_file"].endswith("s1/1.dcm")
    assert (
        out["modality"],
        out["rows"],
        out["slice_thickness"],
        out["image_type"],
    ) == ("CT", 512, 2.5, ["ORIGINAL", "PRIMARY"])
    assert out["transfer_syntax_uid"] == ExplicitVRLittleEndian
    header = json.loads(out["header_json"])
    assert header["0008103E"]["Value"] == ["AX T1"] and "7FE00010" not in header


def test_parse_dir_reports_what_it_could_not_read(tmp_path):
    assert (
        parse_dir(str(tmp_path / "missing"))["parse_status"]
        == "unreadable: FileNotFoundError"
    )
    (tmp_path / "empty").mkdir()
    assert parse_dir(str(tmp_path / "empty"))["parse_status"] == "no files"
    (tmp_path / "junk").mkdir()
    (tmp_path / "junk" / "a.dcm").write_bytes(b"not dicom")
    assert parse_dir(str(tmp_path / "junk"))["parse_status"].startswith("invalid: ")


def test_the_first_file_by_name_is_parsed_and_catalog_xml_is_skipped(tmp_path):
    folder = tmp_path / "s1"
    write_dicom(folder, "b.dcm", SeriesDescription="second")
    write_dicom(folder, "a.dcm", SeriesDescription="first")
    (folder / "0_catalog.xml").write_text("<cat/>")
    assert parse_dir(str(folder))["series_description"] == "first"


def test_new_series_are_parsed_and_series_without_dicom_are_left_out(
    source, sink, tmp_path
):
    d = write_dicom(tmp_path / "s1")
    sink.replace_units(
        SERIES,
        ["xnat:E1"],
        series_rows(
            ("xnat:E1/1", "xnat:E1", "P1", "xnat:ctSessionData", d, "r1"),
            ("xnat:E1/2", "xnat:E1", "P1", "xnat:ctSessionData", None, None),
        ),
    )
    out = headers(source, ["xnat:E1"])
    assert list(out) == ["xnat:E1/1"]
    row = out["xnat:E1/1"]
    assert (
        row["header_source"],
        row["access_scope"],
        row["files_revision"],
        row["parse_status"],
    ) == ("dicom", "P1", "r1", "ok")


def test_a_move_rescopes_and_repoints_the_header_without_reading_files(
    source, sink, tmp_path, monkeypatch
):
    d = write_dicom(tmp_path / "P1" / "s1")
    sink.replace_units(
        SERIES,
        ["xnat:E1"],
        series_rows(("xnat:E1/1", "xnat:E1", "P1", "xnat:ctSessionData", d, "r1")),
    )
    sink.replace_units(
        SERIES_HEADERS, ["xnat:E1"], source.extract(["xnat:E1"])[SERIES_HEADERS.name]
    )

    moved = str(tmp_path / "P2" / "s1")
    sink.replace_units(
        SERIES,
        ["xnat:E1"],
        series_rows(("xnat:E1/1", "xnat:E1", "P2", "xnat:ctSessionData", moved, "r1")),
    )
    monkeypatch.setattr(dicom_files, "parse_dir", lambda d: pytest.fail("read files"))
    row = headers(source, ["xnat:E1"])["xnat:E1/1"]
    assert (row["access_scope"], row["source_file"], row["modality"]) == (
        "P2",
        moved + "/1.dcm",
        "CT",
    )


def test_changed_files_are_parsed_again(source, sink, tmp_path):
    d = write_dicom(tmp_path / "s1", SeriesDescription="before")
    sink.replace_units(
        SERIES, ["xnat:E1"], series_rows(("xnat:E1/1", "xnat:E1", "P1", "t", d, "r1"))
    )
    sink.replace_units(
        SERIES_HEADERS, ["xnat:E1"], source.extract(["xnat:E1"])[SERIES_HEADERS.name]
    )
    write_dicom(tmp_path / "s1", SeriesDescription="after")
    sink.replace_units(
        SERIES, ["xnat:E1"], series_rows(("xnat:E1/1", "xnat:E1", "P1", "t", d, "r2"))
    )
    row = headers(source, ["xnat:E1"])["xnat:E1/1"]
    assert (row["series_description"], row["files_revision"]) == ("after", "r2")


def test_an_unreadable_folder_is_recorded_and_tried_again(source, sink, tmp_path):
    d = str(tmp_path / "s1")
    sink.replace_units(
        SERIES, ["xnat:E1"], series_rows(("xnat:E1/1", "xnat:E1", "P1", "t", d, "r1"))
    )
    first = source.extract(["xnat:E1"])[SERIES_HEADERS.name]
    assert first.column("parse_status").to_pylist() == ["unreadable: FileNotFoundError"]
    sink.replace_units(SERIES_HEADERS, ["xnat:E1"], first)
    write_dicom(tmp_path / "s1")
    assert headers(source, ["xnat:E1"])["xnat:E1/1"]["parse_status"] == "ok"


def test_a_removed_series_gets_no_row_so_its_header_is_deleted(source, sink, tmp_path):
    d1, d2 = write_dicom(tmp_path / "s1"), write_dicom(tmp_path / "s2")
    sink.replace_units(
        SERIES,
        ["xnat:E1"],
        series_rows(
            ("xnat:E1/1", "xnat:E1", "P1", "t", d1, "r1"),
            ("xnat:E1/2", "xnat:E1", "P1", "t", d2, "r1"),
        ),
    )
    sink.replace_units(
        SERIES_HEADERS, ["xnat:E1"], source.extract(["xnat:E1"])[SERIES_HEADERS.name]
    )
    sink.replace_units(
        SERIES, ["xnat:E1"], series_rows(("xnat:E1/1", "xnat:E1", "P1", "t", d1, "r1"))
    )
    out = sink.replace_units(
        SERIES_HEADERS, ["xnat:E1"], source.extract(["xnat:E1"])[SERIES_HEADERS.name]
    )
    assert out["deleted"] == 1
    assert pa.table(sink.table(SERIES_HEADERS).scan(columns=["series_key"])).column(
        0
    ).to_pylist() == ["xnat:E1/1"]


def test_no_units_or_no_series_give_an_empty_table_with_the_header_columns(source):
    for units in ([], ["xnat:nothing"]):
        out = source.extract(units)[SERIES_HEADERS.name]
        assert out.num_rows == 0 and out.schema == HEADER_SCHEMA


def test_many_series_are_parsed_in_worker_processes(sink, tmp_path, monkeypatch):
    monkeypatch.setattr(dicom_files, "POOL_MIN_SERIES", 2)
    sessions = Feed(
        "sessions", [], lambda *a: [], lambda u: {}, lambda s: None, lambda: None
    )
    source = DicomFileSource(sink, sessions, workers=2)
    rows = [
        (
            f"xnat:E1/{i}",
            "xnat:E1",
            "P1",
            "t",
            write_dicom(tmp_path / f"s{i}", SeriesNumber=i),
            "r1",
        )
        for i in range(4)
    ]
    sink.replace_units(SERIES, ["xnat:E1"], series_rows(*rows))
    out = headers(source, ["xnat:E1"])
    assert {k: v["series_number"] for k, v in out.items()} == {
        f"xnat:E1/{i}": i for i in range(4)
    }
