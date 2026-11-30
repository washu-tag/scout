"""CSV parsing for the from-file endpoints. Pure functions plus a fake choice
store, so these run without Postgres or Trino."""

from __future__ import annotations

import asyncio

import pytest
from fastapi import HTTPException

from scout_report_viewer.csv_upload import parse_csv_ids, resolve_upload


def _bad(raw: bytes, *args) -> str:
    with pytest.raises(HTTPException) as exc:
        parse_csv_ids(raw, *args)
    assert exc.value.status_code == 400
    return exc.value.detail


@pytest.mark.parametrize(
    "header, column",
    [
        ("mrn", "epic_mrn"),
        ("Epic MRN", "epic_mrn"),
        ("Medical Record Number", "epic_mrn"),
        ("Patient ID", "epic_mrn"),
        ("Accession #", "accession_number"),
        ("EMPI", "patient_mpi"),
    ],
)
def test_infers_column_from_normalized_header(header, column):
    parsed = parse_csv_ids(f"{header}\nA1\nA2\n".encode(), None)
    assert parsed.id_column == column
    assert parsed.id_header == header
    assert parsed.column_inferred is True
    assert parsed.ids == ["A1", "A2"]


def test_explicit_column_reads_an_unrecognized_single_column():
    parsed = parse_csv_ids(b"Study List\n1001\n1002\n", "accession_number")
    assert parsed.ids == ["1001", "1002"]
    assert parsed.id_header == "Study List"
    assert parsed.column_inferred is False
    assert parsed.notes


def test_explicit_column_with_several_unrecognized_columns_asks_for_header():
    assert "id_header" in _bad(b"a,b\n1,2\n", "epic_mrn")


def test_id_header_picks_the_named_column():
    parsed = parse_csv_ids(b"Study,Who\nS1,P1\nS2,P2\n", "epic_mrn", "who")
    assert parsed.ids == ["P1", "P2"]
    assert parsed.id_header == "Who"


def test_id_header_alone_infers_the_column_kind():
    parsed = parse_csv_ids(b"notes,Patient MRN\nx,P1\n", None, "Patient MRN")
    assert parsed.id_column == "epic_mrn"
    assert parsed.ids == ["P1"]
    assert parsed.column_inferred is False


def test_unknown_id_header_lists_the_columns():
    assert "'a', 'b'" in _bad(b"a,b\n1,2\n", "epic_mrn", "c")


@pytest.mark.parametrize("delimiter", [";", "\t", "|"])
def test_detects_the_delimiter(delimiter):
    raw = f"mrn{delimiter}accession\nP1{delimiter}A1\nP2{delimiter}A2\n".encode()
    parsed = parse_csv_ids(raw, "epic_mrn")
    assert parsed.ids == ["P1", "P2"]


def test_quoted_commas_and_ragged_rows():
    raw = b'date,notes,accession\n2024,"a, b",A1\n\n,,\n2024,x,A2,extra\n2024\n'
    assert parse_csv_ids(raw, None).ids == ["A1", "A2"]


def test_headerless_file_needs_the_id_kind():
    detail = _bad(b"A1001\nA1002\nA1003\n", None)
    assert "no header row" in detail


def test_headerless_file_keeps_the_first_row():
    parsed = parse_csv_ids(b"A1001\nA1002\nA1003\n", "accession_number")
    assert parsed.ids == ["A1001", "A1002", "A1003"]
    assert parsed.id_header is None


def test_a_header_with_digits_is_still_a_header():
    parsed = parse_csv_ids(b"Accession 2024\nA1001\n", None)
    assert parsed.ids == ["A1001"]


def test_exact_header_beats_a_prior_study_column():
    parsed = parse_csv_ids(b"prior_accession,accession_number\nOLD1,NEW1\n", None)
    assert parsed.ids == ["NEW1"]
    assert parsed.id_header == "accession_number"
    assert "prior_accession" in parsed.notes[0]


def test_another_id_kind_beats_a_prior_study_column():
    parsed = parse_csv_ids(b"prior_accession,MRN\nA1,M1\n", None)
    assert parsed.id_column == "epic_mrn"
    assert parsed.ids == ["M1"]


def test_a_prior_study_column_is_used_when_nothing_else_matches():
    parsed = parse_csv_ids(b"prior_accession,notes\nA1,x\n", None)
    assert parsed.id_column == "accession_number"
    assert parsed.ids == ["A1"]


@pytest.mark.parametrize("first", [b"MPI1001", b"MRN12345"])
def test_headerless_ids_with_an_alias_prefix_keep_the_first_row(first):
    rest = b"\n".join(first[:-1] + bytes([d]) for d in b"789")
    detail = _bad(first + b"\n" + rest + b"\n", None)
    assert "no header row" in detail
    parsed = parse_csv_ids(first + b"\n" + rest + b"\n", "patient_mpi")
    assert parsed.ids[0] == first.decode()
    assert parsed.id_header is None


def test_two_equally_good_headers_are_ambiguous():
    detail = _bad(b"accession,accession_number\nA1,A2\n", None)
    assert "several columns" in detail


def test_unrecognized_header_says_what_to_pass():
    detail = _bad(b"Study List\n1001x\n", None)
    assert "id_column" in detail


def test_bad_column_name_is_rejected():
    assert "id_column must be one of" in _bad(b"mrn\nP1\n", "nope")


class _FakeChoices:
    def __init__(self, fail: bool = False) -> None:
        self.saved: dict[tuple[str, str, str], tuple[str, str | None]] = {}
        self.fail = fail

    async def get(self, owner, chat, digest):
        if self.fail:
            raise RuntimeError("db down")
        return self.saved.get((owner, chat, digest))

    async def remember(self, owner, chat, digest, column, header):
        if self.fail:
            raise RuntimeError("db down")
        self.saved[(owner, chat, digest)] = (column, header)


_BOTH = b"mrn,accession_number\nP1,A1\nP2,A2\n"


def _resolve(
    raw, column=None, header=None, owner="u1", chat="c1", choices=None, save=True
):
    async def run():
        parsed, save_choice = await resolve_upload(
            raw, column, header, owner_sub=owner, chat_id=chat, choices=choices
        )
        if save:
            await save_choice()
        return parsed

    return asyncio.run(run())


def test_a_choice_is_kept_only_once_the_request_succeeds():
    choices = _FakeChoices()
    _resolve(_BOTH, "epic_mrn", choices=choices, save=False)
    assert choices.saved == {}
    assert _resolve(_BOTH, choices=choices).id_column == "accession_number"


def test_an_explicit_choice_is_reused_for_the_same_file_in_the_same_chat():
    choices = _FakeChoices()
    assert _resolve(_BOTH, choices=choices).id_column == "accession_number"
    assert _resolve(_BOTH, "epic_mrn", choices=choices).ids == ["P1", "P2"]

    later = _resolve(_BOTH, choices=choices)
    assert later.id_column == "epic_mrn"
    assert later.ids == ["P1", "P2"]
    assert later.column_inferred is False
    assert "earlier in this chat" in later.notes[0]


def test_a_choice_is_per_user_chat_and_file():
    choices = _FakeChoices()
    _resolve(_BOTH, "epic_mrn", choices=choices)
    assert _resolve(_BOTH, owner="u2", choices=choices).id_column == "accession_number"
    assert _resolve(_BOTH, chat="c2", choices=choices).id_column == "accession_number"
    other = _BOTH + b"P3,A3\n"
    assert _resolve(other, choices=choices).id_column == "accession_number"


def test_nothing_is_remembered_without_a_chat():
    choices = _FakeChoices()
    _resolve(_BOTH, "epic_mrn", chat=None, choices=choices)
    assert choices.saved == {}
    assert _resolve(_BOTH, chat=None, choices=choices).id_column == "accession_number"


def test_inference_is_not_remembered():
    choices = _FakeChoices()
    _resolve(_BOTH, choices=choices)
    assert choices.saved == {}


def test_a_database_outage_falls_back_to_inference():
    choices = _FakeChoices(fail=True)
    assert _resolve(_BOTH, "epic_mrn", choices=choices).id_column == "epic_mrn"
    assert _resolve(_BOTH, choices=choices).id_column == "accession_number"
