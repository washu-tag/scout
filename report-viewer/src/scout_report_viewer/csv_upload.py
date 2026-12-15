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

import asyncio
import csv
import dataclasses
import hashlib
import io
import logging
import re
from collections.abc import AsyncIterator
from dataclasses import dataclass
from typing import TYPE_CHECKING, Protocol

from fastapi import HTTPException, status

from . import metrics, trino_client
from .config import settings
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
# Every version of every report, so an ID custom SQL can find is found here.
ID_CHECK_TABLE = "reports_curated"

_DELIMITERS = ",;\t|"
_SNIFF_CHARS = 64 * 1024
_RELATED_ID_PREFIXES = ("prior_", "previous_", "prev_", "comparison_", "old_")
_MENTION_RANK = 2
_RELATED_RANK = 3
# Words that may follow an alias in a header that still names the ID itself.
_ID_WORDS = frozenset({"number", "num", "no", "nbr", "nr", "id", "ids"})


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

    # A first row of IDs must never become a column name.
    if width > 1 and any(
        _column_for_header(h) is not None and _first_cell_is_data(rows, i)
        for i, h in enumerate(header)
    ):
        raise _bad_request(_NO_HEADER_ROW_DETAIL)
    bare_list = width == 1 and _first_cell_is_data(rows, 0, alone=True)

    def finish(idx: int, column: str, inferred: bool) -> ParsedUpload:
        name: str | None = cells[idx]
        if width == 1 and _may_be_data(cells):
            name = None
            notes.append(
                "The first row was taken as the column name and left out (not "
                "shown: it has digits). If that row is an ID, add a header row "
                "and upload the file again."
            )
        return _finish(rows[1:], idx, column, name, inferred, notes)

    if requested_header and not bare_list:
        idx = _header_position(cells, header, requested_header)
        if idx is None:
            raise _bad_request(
                f"the file has no column named {requested_header!r}; "
                f"see {_first_row(cells)}"
            )
        if _first_cell_is_data(rows, idx):
            raise _bad_request(_NO_HEADER_ROW_DETAIL)
        id_column = requested_column or _column_for_header(header[idx])
        if id_column is None:
            raise _bad_request(
                f"couldn't tell what kind of ID the column {cells[idx]!r} holds; "
                f"pass id_column (one of {list(FILE_UPLOAD_ID_COLUMNS)})"
            )
        return finish(idx, id_column, False)

    if bare_list:
        if not requested_column:
            raise _bad_request(
                f"the file has no header row (its first row looks like an ID, not "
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
                    f"no column looks like {requested_column} "
                    f"({_first_row(cells)}); pass id_header with the name of the "
                    f"column that holds them"
                    + (
                        ", or if the file has no header row, add one or keep "
                        "only the ID column"
                        if _may_be_data(cells)
                        else ""
                    )
                )
            idx = 0
            if not _may_be_data(cells):
                notes.append(
                    f"Read {requested_column} from the file's only column, "
                    f"{cells[0]!r}."
                )
        return finish(idx, requested_column, False)

    # Best match across every ID kind first; column order only breaks ties. An
    # ID kind with two equally good columns is passed over, with a note, when
    # another kind is usable.
    ambiguous: _AmbiguousColumn | None = None
    for max_rank in range(_RELATED_RANK + 1):
        for column in FILE_UPLOAD_ID_COLUMNS:
            try:
                idx = _pick_column(cells, header, column, notes, max_rank)
            except _AmbiguousColumn as exc:
                ambiguous = ambiguous or exc
                continue
            if idx is not None:
                if ambiguous:
                    notes.append(
                        f"The columns {ambiguous.headers!r} could each hold "
                        f"{ambiguous.column}, so {column} was used instead; pass "
                        f"id_column and id_header to use one of those."
                    )
                return finish(idx, column, True)
    raise ambiguous or _bad_request(_no_column_detail(cells))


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
    """Lowercase snake_case, splitting run-together words: AccessionNo and
    Accession No both become accession_no. Letters and digits stay together,
    so MRN12345 is one word."""
    split = re.sub(r"(?<=[a-z])(?=[A-Z])|(?<=[A-Z])(?=[A-Z][a-z])", "_", header.strip())
    return re.sub(r"[^a-z0-9]+", "_", split.lower()).strip("_")


def _match_rank(header: str, column: str) -> int | None:
    """How well a normalized header names `column`, lower is better:

    0  an exact alias (MRN, Accession #, AccessionNumber)
    1  an alias as whole words, followed only by ID words (Exam Accession,
       Patient MRN Number)
    _MENTION_RANK  an alias followed by other words, so the column is about
       the ID rather than the ID itself (Accession Date, MRN Issuer)
    _RELATED_RANK  a related study's ID (prior_accession)

    Whole words only: Impingement doesn't match mpi, nor MRN12345 mrn."""
    aliases = FILE_UPLOAD_HEADER_ALIASES.get(column, (column,))
    if header == column or header in aliases:
        return 0
    words = header.split("_")
    best: int | None = None
    for alias in aliases:
        run = alias.split("_")
        for i in range(len(words) - len(run) + 1):
            if words[i : i + len(run)] != run:
                continue
            after = words[i + len(run) :]
            rank = 1 if all(w in _ID_WORDS for w in after) else _MENTION_RANK
            best = rank if best is None else min(best, rank)
    if best is not None and header.startswith(_RELATED_ID_PREFIXES):
        return _RELATED_RANK
    return best


class _AmbiguousColumn(HTTPException):
    def __init__(self, column: str, headers: list[str]) -> None:
        super().__init__(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=(
                f"several columns could hold {column}: {headers!r}; pass "
                f"id_header with the one to use"
            ),
        )
        self.column = column
        self.headers = headers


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
        raise _AmbiguousColumn(column, [cells[i] for i in best])
    idx = best[0]
    others = [cells[i] for _rank, i in ranked if i != idx]
    if others:
        notes.append(
            f"Read {column} from the column {cells[idx]!r} and ignored {others!r}; "
            f"pass id_header to use one of those instead."
        )
    return idx


def _header_position(cells: list[str], header: list[str], requested: str) -> int | None:
    exact = [i for i, c in enumerate(cells) if c == requested.strip()]
    if len(exact) == 1:
        return exact[0]
    wanted = _normalize(requested)
    hits = [i for i, h in enumerate(header) if h == wanted]
    if len(hits) > 1:
        raise _bad_request(
            f"{len(hits)} columns are named like {requested!r}; rename one so "
            f"each column name is distinct, and upload the file again"
        )
    return hits[0] if hits else None


def _column_for_header(header: str) -> str | None:
    return next(
        (c for c in FILE_UPLOAD_ID_COLUMNS if _match_rank(header, c) is not None),
        None,
    )


def _shape(value: str) -> str:
    return re.sub(r"(.)\1+", r"\1", re.sub(r"[A-Za-z]", "A", re.sub(r"\d", "9", value)))


def _first_cell_is_data(
    rows: list[list[str]], idx: int, *, alone: bool = False
) -> bool:
    """Whether the first row's cell in column `idx` is a value rather than a
    column name: it has digits and the shape of the values below it. MRN12345
    over MRN23456 is a value (so is MRN1, and MRN 123 over MRN 456); Accession
    2024 over A1001 is a name. `alone` decides a file with no rows below,
    where a cell with a space counts as a name."""
    value = rows[0][idx].strip() if idx < len(rows[0]) else ""
    if not any(ch.isdigit() for ch in value):
        return False
    below = {
        _shape(r[idx].strip()) for r in rows[1:51] if idx < len(r) and r[idx].strip()
    }
    if not below:
        return alone and not any(ch.isspace() for ch in value)
    return _shape(value) in below


_NO_HEADER_ROW_DETAIL = (
    "the file seems to have no header row: its first row looks like IDs, not "
    "column names (not shown). Add a header row, or keep only the ID column, "
    "and upload the file again."
)


def _may_be_data(cells: list[str]) -> bool:
    """Whether a first row could be IDs or other patient data rather than
    column names. Messages reach the model, so such a row is never quoted."""
    return any(ch.isdigit() for c in cells for ch in c)


def _first_row(cells: list[str]) -> str:
    if _may_be_data(cells):
        return f"its first row ({len(cells)} columns, not shown: it may be data)"
    return f"columns {cells!r}"


def _no_column_detail(cells: list[str]) -> str:
    detail = f"couldn't tell which column holds the IDs ({_first_row(cells)}). "
    if len(cells) == 1 and any(d in cells[0] for d in ";\t|"):
        detail += (
            "The file doesn't look comma-separated; save it as a CSV with one "
            "delimiter throughout. "
        )
    if len(cells) > 1 and _may_be_data(cells):
        detail += "If the file has no header row, add one, or keep only the ID column. "
    return detail + (
        f"Pass id_column (one of {list(FILE_UPLOAD_ID_COLUMNS)}) to say what kind "
        f"of IDs they are, and id_header with the column's name if the file has "
        f"more than one column."
    )


class SaveChoice(Protocol):
    async def __call__(
        self, ids: list[str], *, matched: bool | None = None
    ) -> None: ...


async def resolve_upload(
    raw: bytes,
    id_column: str | None,
    id_header: str | None,
    *,
    owner_sub: str,
    chat_id: str | None,
    choices: UploadChoiceStore,
) -> tuple[ParsedUpload, SaveChoice]:
    """parse_csv_ids, reusing an explicit column choice made earlier for the
    same file in the same chat. Returns the parsed upload and a callback that
    saves an explicit choice; call it with the deduped IDs once the request has
    succeeded. It saves only if at least one ID is in the chosen column of
    ID_CHECK_TABLE: pass matched when the caller already knows,
    otherwise it checks. So a choice that matched nothing isn't kept, while one
    whose request filters returned no rows is. Without a chat id nothing is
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
    parsed = None
    if remembered:
        try:
            parsed = parse_csv_ids(raw, *remembered)
        except HTTPException:
            log.warning("the remembered upload column no longer applies; inferring")
            remembered = None
    if parsed is None:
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

    async def save(ids: list[str], *, matched: bool | None = None) -> None:
        choice = (parsed.id_column, parsed.id_header)
        try:
            if await choices.get(owner_sub, chat_id, digest) == choice:
                return
        except Exception:
            log.warning("could not read the remembered upload column", exc_info=True)
        try:
            if matched is None:
                matched = await any_id_matches(parsed.id_column, ids, owner_sub)
            if not matched:
                return
            await choices.remember(owner_sub, chat_id, digest, *choice)
        except Exception:
            log.warning("could not remember the upload column", exc_info=True)

    return parsed, save


async def _nothing_to_save(ids: list[str], *, matched: bool | None = None) -> None:
    return None


MATCH_CHUNK = 5000
MATCH_CHECK_TIMEOUT_S = 5.0


async def run_in_chunks(
    sql: str,
    ids: list[str],
    user_sub: str,
    op: str,
    timeout_s: float | None = None,
) -> AsyncIterator[list[dict]]:
    """Run `sql` once per chunk of `ids` (bound as its one `?`), yielding each
    chunk's rows. With `timeout_s`, the whole run shares that budget and a
    query still running when it ends is cancelled at Trino (TimeoutError)."""
    loop = asyncio.get_running_loop()
    deadline = loop.time() + timeout_s if timeout_s is not None else None
    for start in range(0, len(ids), MATCH_CHUNK):
        params = [ids[start : start + MATCH_CHUNK]]
        with metrics.time_trino(op):
            # safe: callers build `sql` from quote_ident identifiers; IDs bind via ?
            # nosemgrep: python.sqlalchemy.security.sqlalchemy-execute-raw-query.sqlalchemy-execute-raw-query
            if deadline is None:
                _cols, rows = await trino_client.execute(
                    sql, user=user_sub, params=params
                )
            else:
                _cols, rows = await trino_client.execute_with_timeout(
                    sql, max(deadline - loop.time(), 0), user=user_sub, params=params
                )
        yield rows


async def any_id_matches(column: str, ids: list[str], user_sub: str) -> bool:
    """Whether any of `ids` is in `column` of ID_CHECK_TABLE."""
    view = f"{settings.trino_catalog}.{settings.trino_schema}.{ID_CHECK_TABLE}"
    col_q = quote_ident(column)
    sql = f"SELECT 1 AS hit FROM {view} WHERE contains(?, {col_q}) LIMIT 1"
    async for rows in run_in_chunks(
        sql, ids, user_sub, "upload_choice_check", MATCH_CHECK_TIMEOUT_S
    ):
        if rows:
            return True
    return False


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
