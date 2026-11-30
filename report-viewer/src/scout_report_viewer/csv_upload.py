"""Shared helpers for endpoints that ingest a researcher-supplied CSV
of identifiers - `/api/searches/from-file`, `/api/reports/query/from-file`,
and `/api/plots/from-file`.

They share the same parse + dedup + column-resolve pipeline
and the same `{{cohort}}` placeholder substitution for LLM-authored
custom SQL. The parse produces a normalized ID list; substitute_cohort
lets each endpoint plug its own bound `contains(?, col)` predicate into
the LLM's SQL, and a persisted search or chart stores the ID list so
every later read re-binds it.
"""

from __future__ import annotations

import csv
import dataclasses
import hashlib
import io
import logging
import re
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import TYPE_CHECKING

from fastapi import HTTPException, status

from .models import (
    FILE_UPLOAD_HEADER_ALIASES,
    FILE_UPLOAD_ID_COLUMNS,
)

if TYPE_CHECKING:
    from .store import UploadChoiceStore

log = logging.getLogger(__name__)

MAX_UPLOAD_BYTES = 32 * 1024 * 1024
MAX_UPLOAD_IDS = 10_000
UNMATCHED_SAMPLE_CAP = 20
COHORT_PLACEHOLDER = "{{cohort}}"

# CSV uploads default here and match the raw id columns; history / resolved
# patient IDs need explicit SQL over reports_curated / an epic view.
DEFAULT_FROM_FILE_TABLE = "reports_latest"

_DELIMITERS = ",;\t|"
_SNIFF_CHARS = 64 * 1024
_RELATED_ID_PREFIXES = ("prior_", "previous_", "prev_", "comparison_", "old_")
_RELATED_RANK = 2


@dataclass(frozen=True)
class ParsedUpload:
    ids: list[str]
    id_column: str
    id_header: str | None
    column_inferred: bool
    notes: list[str]


# Identifiers can't be param-bound in Trino; values always are.
def quote_ident(name: str) -> str:
    if not name.replace("_", "").isalnum():
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"unsafe identifier: {name!r}",
        )
    return f'"{name}"'


def guard_upload_size(raw: bytes) -> None:
    if len(raw) > MAX_UPLOAD_BYTES:
        raise HTTPException(
            status_code=status.HTTP_413_REQUEST_ENTITY_TOO_LARGE,
            detail=(
                f"upload exceeds {MAX_UPLOAD_BYTES // (1024 * 1024)} MiB; "
                f"narrow the CSV or raise the limit if storage is verified."
            ),
        )


def _bad_request(detail: str) -> HTTPException:
    return HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=detail)


def parse_csv_ids(
    raw: bytes,
    requested_column: str | None,
    requested_header: str | None = None,
) -> ParsedUpload:
    """Read the ID list out of an uploaded CSV.

    `requested_column` says which lake column the IDs match (one of
    FILE_UPLOAD_ID_COLUMNS); `requested_header` names the CSV column holding
    them. Either may be omitted and inferred from the header. Raises 400 with
    a message saying what to pass when the column can't be determined."""
    if requested_column and requested_column not in FILE_UPLOAD_ID_COLUMNS:
        raise _bad_request(
            f"id_column must be one of {list(FILE_UPLOAD_ID_COLUMNS)}; "
            f"got {requested_column!r}"
        )
    rows = _read_rows(_decode(raw))
    if not rows:
        raise _bad_request("empty file")

    cells = [c.strip() for c in rows[0]]
    header = [_normalize(c) for c in cells]
    width = max(len(_trim(r)) for r in rows)
    notes: list[str] = []

    if requested_header:
        idx = _header_position(header, requested_header)
        if idx is None:
            raise _bad_request(
                f"the file has no column named {requested_header!r}; "
                f"its columns are {cells!r}"
            )
        id_column = requested_column or _column_for_header(header[idx])
        if id_column is None:
            raise _bad_request(
                f"couldn't tell what kind of ID the column {cells[idx]!r} holds; "
                f"pass id_column (one of {list(FILE_UPLOAD_ID_COLUMNS)})"
            )
        return _finish(rows[1:], idx, id_column, cells[idx], False, notes)

    if width == 1 and _is_headerless(header[0], rows):
        if not requested_column:
            raise _bad_request(
                f"the file has no header row ({cells[0]!r} looks like an ID, not "
                f"a column name); pass id_column (one of "
                f"{list(FILE_UPLOAD_ID_COLUMNS)}) to say what kind of IDs these are"
            )
        notes.append("The file has no header row, so every row was read as an ID.")
        return _finish(rows, 0, requested_column, None, False, notes)

    if requested_column:
        idx = _pick_column(cells, header, requested_column, notes)
        if idx is None:
            if width != 1:
                raise _bad_request(
                    f"no column in {cells!r} looks like {requested_column}; pass "
                    f"id_header with the name of the column that holds them"
                )
            idx = 0
            notes.append(
                f"Read {requested_column} from the file's only column, {cells[0]!r}."
            )
        return _finish(rows[1:], idx, requested_column, cells[idx], False, notes)

    for max_rank in (_RELATED_RANK - 1, _RELATED_RANK):
        for column in FILE_UPLOAD_ID_COLUMNS:
            idx = _pick_column(cells, header, column, notes, max_rank)
            if idx is not None:
                return _finish(rows[1:], idx, column, cells[idx], True, notes)
    raise _bad_request(_no_column_detail(cells))


def _finish(
    data: list[list[str]],
    idx: int,
    id_column: str,
    id_header: str | None,
    inferred: bool,
    notes: list[str],
) -> ParsedUpload:
    ids = [r[idx].strip() for r in data if idx < len(r) and r[idx].strip()]
    return ParsedUpload(ids, id_column, id_header, inferred, notes)


def _decode(raw: bytes) -> str:
    # utf-8-sig strips a leading BOM (Excel exports include one).
    try:
        return raw.decode("utf-8-sig")
    except UnicodeDecodeError:
        return raw.decode("latin-1", errors="replace")


def _read_rows(text: str) -> list[list[str]]:
    """Rows with at least one non-blank cell, split on the delimiter the file
    uses: European-locale spreadsheet exports use `;`, TSVs a tab."""
    try:
        delimiter = (
            csv.Sniffer().sniff(text[:_SNIFF_CHARS], delimiters=_DELIMITERS).delimiter
        )
    except csv.Error:
        delimiter = ","
    reader = csv.reader(io.StringIO(text), delimiter=delimiter)
    return [r for r in reader if any(c.strip() for c in r)]


def _trim(row: list[str]) -> list[str]:
    end = len(row)
    while end and not row[end - 1].strip():
        end -= 1
    return row[:end]


def _normalize(header: str) -> str:
    return re.sub(r"[^a-z0-9]+", "_", header.strip().lower()).strip("_")


def _match_rank(header: str, column: str) -> int | None:
    """0 for an exact name, 1 for a partial match, _RELATED_RANK for a
    related-study column such as prior_accession."""
    aliases = FILE_UPLOAD_HEADER_ALIASES.get(column, (column,))
    if header == column or header in aliases:
        return 0
    if any(a in header for a in aliases):
        return _RELATED_RANK if header.startswith(_RELATED_ID_PREFIXES) else 1
    return None


def _pick_column(
    cells: list[str],
    header: list[str],
    column: str,
    notes: list[str],
    max_rank: int = _RELATED_RANK,
) -> int | None:
    ranked = sorted(
        (rank, i)
        for i, h in enumerate(header)
        if (rank := _match_rank(h, column)) is not None
    )
    if not ranked or ranked[0][0] > max_rank:
        return None
    best = [i for rank, i in ranked if rank == ranked[0][0]]
    if len(best) > 1:
        raise _bad_request(
            f"several columns could hold {column}: {[cells[i] for i in best]!r}; "
            f"pass id_header with the one to use"
        )
    idx = best[0]
    others = [cells[i] for _rank, i in ranked if i != idx]
    if others:
        notes.append(
            f"Read {column} from the column {cells[idx]!r} and ignored {others!r}; "
            f"pass id_header to use one of those instead."
        )
    return idx


def _header_position(header: list[str], requested: str) -> int | None:
    wanted = _normalize(requested)
    return next((i for i, h in enumerate(header) if h == wanted), None)


def _column_for_header(header: str) -> str | None:
    return next(
        (c for c in FILE_UPLOAD_ID_COLUMNS if _match_rank(header, c) is not None),
        None,
    )


def _shape(value: str) -> str:
    return re.sub(r"(.)\1+", r"\1", re.sub(r"[A-Za-z]", "A", re.sub(r"\d", "9", value)))


def _is_headerless(first: str, rows: list[list[str]]) -> bool:
    """A single-column file whose first value is shaped like the values below
    it (digits, no spaces) is a bare ID list, even when the IDs carry an alias
    prefix such as MRN12345."""
    if not any(ch.isdigit() for ch in first):
        return False
    value = rows[0][0].strip()
    if any(ch.isspace() for ch in value):
        return False
    below = {_shape(r[0].strip()) for r in rows[1:51] if r and r[0].strip()}
    return not below or _shape(value) in below


def _no_column_detail(cells: list[str]) -> str:
    detail = f"couldn't tell which column holds the IDs (columns: {cells!r}). "
    if len(cells) == 1 and any(d in cells[0] for d in ";\t|"):
        detail += (
            "The file doesn't look comma-separated; save it as a CSV with one "
            "delimiter throughout. "
        )
    return detail + (
        f"Pass id_column (one of {list(FILE_UPLOAD_ID_COLUMNS)}) to say what kind "
        f"of IDs they are, and id_header with the column's name if the file has "
        f"more than one column."
    )


async def resolve_upload(
    raw: bytes,
    id_column: str | None,
    id_header: str | None,
    *,
    owner_sub: str,
    chat_id: str | None,
    choices: UploadChoiceStore,
) -> tuple[ParsedUpload, Callable[[], Awaitable[None]]]:
    """parse_csv_ids, reusing an explicit column choice made earlier for the
    same file in the same chat. Returns the parsed upload and a callback that
    saves an explicit choice; call it once the request has succeeded, so a
    choice that matched nothing isn't kept. Without a chat id nothing is
    reused or saved."""
    if not chat_id:
        return parse_csv_ids(raw, id_column, id_header), _nothing_to_save
    digest = hashlib.sha256(raw).hexdigest()
    explicit = bool(id_column or id_header)
    remembered = None
    if not explicit:
        try:
            remembered = await choices.get(owner_sub, chat_id, digest)
        except Exception:
            log.warning("could not read the remembered upload column", exc_info=True)
    if remembered:
        id_column, id_header = remembered

    parsed = parse_csv_ids(raw, id_column, id_header)

    if remembered:
        where = f"the column {parsed.id_header!r}" if parsed.id_header else "every row"
        reused = dataclasses.replace(
            parsed,
            column_inferred=False,
            notes=[
                f"Read {parsed.id_column} from {where}, the choice made earlier in "
                f"this chat.",
                *parsed.notes,
            ],
        )
        return reused, _nothing_to_save
    if not explicit:
        return parsed, _nothing_to_save

    async def save() -> None:
        try:
            await choices.remember(
                owner_sub, chat_id, digest, parsed.id_column, parsed.id_header
            )
        except Exception:
            log.warning("could not remember the upload column", exc_info=True)

    return parsed, save


async def _nothing_to_save() -> None:
    return None


def dedup_ids(ids: list[str], id_column: str = "ID") -> list[str]:
    seen: set[str] = set()
    cleaned: list[str] = []
    for s in ids:
        if s in seen:
            continue
        seen.add(s)
        cleaned.append(s)
    if len(cleaned) > MAX_UPLOAD_IDS:
        raise HTTPException(
            status_code=status.HTTP_413_REQUEST_ENTITY_TOO_LARGE,
            detail=(
                f"CSV holds {len(cleaned):,} unique {id_column} values, over "
                f"the {MAX_UPLOAD_IDS:,} cap. Filter it to fewer rows and "
                f"upload it again."
            ),
        )
    if not cleaned:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="no usable IDs in file",
        )
    return cleaned


def assert_cohort_placeholder(sql: str) -> None:
    """Raise 400 unless `{{cohort}}` appears in `sql` exactly once."""
    count = sql.count(COHORT_PLACEHOLDER)
    if count == 0:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=(
                f"sql must include the {COHORT_PLACEHOLDER} placeholder "
                f"exactly once (would otherwise return the whole table)."
            ),
        )
    if count > 1:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=(
                f"sql includes {COHORT_PLACEHOLDER} {count} times; must appear "
                f"exactly once."
            ),
        )


def substitute_cohort(sql: str, predicate: str) -> str:
    """Replace the single `{{cohort}}` placeholder in `sql` with
    `predicate`. Assumes assert_cohort_placeholder passed."""
    assert_cohort_placeholder(sql)
    return sql.replace(COHORT_PLACEHOLDER, predicate)
