"""DICOM header source: parses one file per series in place, from the XNAT archive mount.

Headers follow the sessions feed: the units to look at are the sessions that feed reports. For those
units, the work is worked out from what is stored. A series is parsed when it has no header row, its
DICOM files changed (`files_revision`), or its last read failed. When only the access scope or the
folder changed (a move or relabel), the stored header row is re-scoped and re-pointed without reading
files.

One representative file (the first by name) gives the series-level header; instance count and size come
from XNAT's resource rows.
"""

import json
import multiprocessing
import os
import warnings
from concurrent.futures import ProcessPoolExecutor

import pyarrow as pa
import pydicom

from .. import scratch
from ..sink import Sink
from ..tables import SERIES, SERIES_HEADERS
from .base import Feed
from .header_fields import HEADER_SCHEMA, to_table, typed_fields

BULK_BYTES = 1024
POOL_MIN_SERIES = 64
SERIES_COLUMNS = [
    "series_key",
    "study_key",
    "access_scope",
    "access_type",
    "files_location",
    "files_revision",
]


def _configure_pydicom():
    pydicom.config.convert_wrong_length_to_UN = True
    pydicom.config.settings.reading_validation_mode = pydicom.config.IGNORE
    warnings.filterwarnings("ignore", module="pydicom")


def header_dict(ds) -> tuple[dict, int]:
    """The header in DICOM's JSON model, binary values over 1 KB left out. An element whose value doesn't
    match its VR is kept as a marker rather than failing the series."""
    out, bad = {}, 0
    for tag in list(ds.keys()):
        try:
            out[f"{tag:08X}"] = ds[tag].to_json_dict(lambda e: "", BULK_BYTES)
        except Exception:  # noqa: BLE001
            out[f"{tag:08X}"] = {"invalid": True}
            bad += 1
    return out, bad


def parse_dir(dicom_dir: str) -> dict:
    """Parse the first DICOM file in a series folder. A folder or file that can't be read is an outcome
    recorded in `parse_status`, not an error."""
    _configure_pydicom()
    try:
        names = sorted(
            e.name
            for e in os.scandir(dicom_dir)
            if e.is_file() and not e.name.endswith(".xml")
        )
    except OSError as e:
        return {"parse_status": f"unreadable: {e.__class__.__name__}"}
    if not names:
        return {"parse_status": "no files"}
    path = os.path.join(dicom_dir, names[0])
    try:
        ds = pydicom.dcmread(path, stop_before_pixels=True)
    except OSError as e:
        return {
            "parse_status": f"unreadable: {e.__class__.__name__}",
            "source_file": path,
        }
    except Exception as e:  # noqa: BLE001
        return {"parse_status": f"invalid: {e.__class__.__name__}", "source_file": path}
    header, bad = header_dict(ds)
    return {
        "parse_status": "ok",
        "source_file": path,
        **typed_fields(header),
        "transfer_syntax_uid": str(getattr(ds.file_meta, "TransferSyntaxUID", "") or "")
        or None,
        "header_json": json.dumps(header),
        "header_elements": len(header),
        "invalid_elements": bad,
    }


class DicomFileSource:
    name = "dicom"

    def __init__(self, sink: Sink, sessions: Feed, workers: int = 4):
        self.sink, self.sessions, self.workers = sink, sessions, workers

    def _parse(self, dirs: list[str]) -> list[dict]:
        if len(dirs) < POOL_MIN_SERIES or self.workers < 2:
            return [parse_dir(d) for d in dirs]
        with ProcessPoolExecutor(
            self.workers, mp_context=multiprocessing.get_context("spawn")
        ) as pool:
            return list(pool.map(parse_dir, dirs, chunksize=16))

    def extract(self, units: list[str]) -> dict[str, pa.Table]:
        series = self.sink.read(SERIES, units, SERIES_COLUMNS) if units else None
        if series is None or series.num_rows == 0:
            return {SERIES_HEADERS.name: HEADER_SCHEMA.empty_table()}
        stored = self.sink.read(SERIES_HEADERS, units, HEADER_SCHEMA.names)
        con = scratch.connect()
        con.register("series", series)
        con.register(
            "headers", stored if stored is not None else HEADER_SCHEMA.empty_table()
        )
        work = (
            con.sql(
                """
            SELECT s.series_key, s.study_key, s.access_scope, s.access_type, s.files_location, s.files_revision,
                   h.series_key IS NOT NULL AND h.files_revision IS NOT DISTINCT FROM s.files_revision
                       AND NOT starts_with(h.parse_status, 'unreadable') AS keep
            FROM series s LEFT JOIN headers h USING (series_key)
            WHERE s.files_location IS NOT NULL"""
            )
            .to_arrow_table()
            .to_pylist()
        )
        parse = [w for w in work if not w["keep"]]
        keep = [w for w in work if w["keep"]]
        rows = [
            {**w, "header_source": "dicom", **p}
            for w, p in zip(parse, self._parse([w["files_location"] for w in parse]))
        ]
        out = to_table(rows)
        if keep:
            con.register("keep", pa.Table.from_pylist(keep))
            moved = {
                "source_file": "k.files_location || '/' || regexp_extract(h.source_file, '[^/]*$') AS source_file"
            }
            cols = ", ".join(
                moved.get(c)
                or ("k." if c in ("access_scope", "access_type", "study_key") else "h.")
                + c
                for c in HEADER_SCHEMA.names
            )
            kept = con.sql(
                f"SELECT {cols} FROM headers h JOIN keep k USING (series_key)"
            ).to_arrow_table()
            out = pa.concat_tables([out, kept.cast(HEADER_SCHEMA)])
        return {SERIES_HEADERS.name: out}

    def feeds(self) -> list[Feed]:
        return [
            Feed(
                "headers",
                [SERIES_HEADERS],
                self.sessions.changed_units,
                self.extract,
                self.sessions.watermark,
                self.sessions.all_units,
            )
        ]

    def snapshots(self):
        return {}

    def close(self):
        pass
