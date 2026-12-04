"""The lake tables the loader writes, and their keys.

A fact row describes one stored copy of a DICOM study or series. Its DICOM UIDs say what it is and are
how sources join. Its key says which copy it is: `<source>:<the source's id for the copy>`. For XNAT a
copy is an image session (`xnat:XNAT_E00001`) or a scan in it (`xnat:XNAT_E00001/4`), because XNAT can
hold one UID in several sessions, several scans, or none.

Every fact row carries `access_scope` (the project that owns the copy) and `access_type` (the data type
access is granted by), so one row filter covers every table. Shares into other projects are rows of
access.scope_items that point at the row's key.

A writer owns whole tables, or its slice of a shared table (`owner`).
"""

from dataclasses import dataclass


@dataclass(frozen=True)
class TableSpec:
    # <schema>/<table> under the lake root
    name: str
    keys: tuple[str, ...]
    # The column naming the change unit; a unit's rows are replaced together.
    unit: str | None = None
    # (column, value) selecting the rows this writer owns.
    owner: tuple[str, str] | None = None

    @property
    def schema(self) -> str:
        return self.name.split("/")[0]

    @property
    def table(self) -> str:
        return self.name.split("/")[1]


SUBJECTS = TableSpec("research/subjects", ("subject_key",), "subject_key")
STUDIES = TableSpec("research/studies", ("study_key",), "study_key")
SERIES = TableSpec("research/series", ("series_key",), "study_key")
SERIES_HEADERS = TableSpec(
    "research/series_headers",
    ("series_key", "header_source"),
    "study_key",
    owner=("header_source", "dicom"),
)
SESSION_SHARES = TableSpec(
    "access/scope_items",
    ("scope_id", "item_kind", "item_key"),
    "item_key",
    owner=("item_kind", "study"),
)
SUBJECT_SHARES = TableSpec(
    "access/scope_items",
    ("scope_id", "item_kind", "item_key"),
    "item_key",
    owner=("item_kind", "subject"),
)
SCOPES = TableSpec("access/scopes", ("scope_id",))
SCOPE_MEMBERS = TableSpec("access/scope_members", ("scope_id", "username", "data_type"))

ALL = (SUBJECTS, STUDIES, SERIES, SERIES_HEADERS, SESSION_SHARES, SCOPES, SCOPE_MEMBERS)
