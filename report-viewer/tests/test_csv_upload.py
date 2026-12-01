"""CSV parsing for the from-file endpoints. Pure functions plus a fake choice
store, so these run without Postgres or Trino."""

from __future__ import annotations

import asyncio

import pytest
from fastapi import HTTPException

from scout_report_viewer import csv_upload, trino_client
from scout_report_viewer.csv_upload import (
    any_id_matches,
    parse_csv_ids,
    resolve_upload,
)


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


def test_a_first_row_with_digits_is_never_named():
    parsed = parse_csv_ids(b"E12345\n123456\n234567\n", "accession_number")
    assert parsed.ids == ["123456", "234567"]
    assert parsed.id_header is None
    assert "left out" in parsed.notes[-1]
    assert "E12345" not in " ".join(parsed.notes)


_PREFIXED_ROWS = b"MRN12345,ACC999\nMRN23456,ACC888\nMRN34567,ACC777\n"


@pytest.mark.parametrize("args", [(None,), ("epic_mrn",), (None, "MRN12345")])
def test_a_multi_column_file_whose_first_row_is_ids_needs_a_header(args):
    detail = _bad(_PREFIXED_ROWS, *args)
    assert "no header row" in detail
    assert "MRN12345" not in detail


def test_an_id_header_naming_the_first_id_of_a_bare_list_keeps_it():
    parsed = parse_csv_ids(b"A1001\nA1002\n", "accession_number", "A1001")
    assert parsed.ids == ["A1001", "A1002"]
    assert parsed.id_header is None


def test_an_id_header_matching_two_columns_is_rejected():
    detail = _bad(b"MRN,mrn\nP1,M1\n", "epic_mrn", "Mrn")
    assert "2 columns are named" in detail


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


def test_an_exact_header_beats_a_partial_match_for_another_id_kind():
    parsed = parse_csv_ids(b"MRN,Accession Date\nM1,2024-01-01\n", None)
    assert parsed.id_column == "epic_mrn"
    assert parsed.ids == ["M1"]


def test_two_partial_matches_dont_hide_an_exact_header():
    raw = b"MRN,Accession Date,Accession Status\nM1,2024-01-01,final\n"
    assert parse_csv_ids(raw, None).id_column == "epic_mrn"


_HEADERLESS_ROW = b"12345678,Smith,1970-01-01\n23456789,Jones,1980-02-02\n"


def _never_quotes_the_first_row(detail: str) -> None:
    for value in ("12345678", "Smith", "1970-01-01"):
        assert value not in detail


def test_a_headerless_multi_column_file_is_not_quoted_back():
    detail = _bad(_HEADERLESS_ROW, None)
    _never_quotes_the_first_row(detail)
    assert "no header row" in detail


def test_a_headerless_multi_column_file_with_an_id_kind_is_not_quoted_back():
    detail = _bad(_HEADERLESS_ROW, "epic_mrn")
    _never_quotes_the_first_row(detail)
    assert "keep only the ID column" in detail


def test_a_missing_id_header_does_not_quote_a_data_row():
    detail = _bad(_HEADERLESS_ROW, None, "MRN")
    _never_quotes_the_first_row(detail)


def test_a_headerless_single_column_file_is_not_quoted_back():
    assert "A1001" not in _bad(b"A1001\nA1002\n", None)


def test_a_header_row_without_digits_is_still_listed():
    detail = _bad(b"Study Key,Patient Key\nS1,P1\n", None)
    assert "Study Key" in detail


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
        self.writes = 0

    async def get(self, owner, chat, digest):
        if self.fail:
            raise RuntimeError("db down")
        return self.saved.get((owner, chat, digest))

    async def remember(self, owner, chat, digest, column, header):
        if self.fail:
            raise RuntimeError("db down")
        self.writes += 1
        self.saved[(owner, chat, digest)] = (column, header)


_BOTH = b"mrn,accession_number\nP1,A1\nP2,A2\n"


def _resolve(
    raw,
    column=None,
    header=None,
    owner="u1",
    chat="c1",
    choices=None,
    save=True,
    matched=True,
):
    async def run():
        parsed, save_choice = await resolve_upload(
            raw, column, header, owner_sub=owner, chat_id=chat, choices=choices
        )
        if save:
            await save_choice(parsed.ids, matched=matched)
        return parsed

    return asyncio.run(run())


def _stub_match(monkeypatch, result):
    calls = []

    async def fake(column, ids, user_sub):
        calls.append((column, ids, user_sub))
        if isinstance(result, Exception):
            raise result
        return result

    monkeypatch.setattr(csv_upload, "any_id_matches", fake)
    return calls


def test_a_choice_that_matched_nothing_is_not_saved(monkeypatch):
    calls = _stub_match(monkeypatch, False)
    choices = _FakeChoices()
    _resolve(_BOTH, "epic_mrn", choices=choices, matched=None)
    assert calls == [("epic_mrn", ["P1", "P2"], "u1")]
    assert choices.saved == {}
    assert _resolve(_BOTH, choices=choices).id_column == "accession_number"


def test_a_choice_that_matched_is_saved_even_if_the_filters_found_nothing(
    monkeypatch,
):
    _stub_match(monkeypatch, True)
    choices = _FakeChoices()
    _resolve(_BOTH, "epic_mrn", choices=choices, matched=None)
    assert _resolve(_BOTH, choices=choices).id_column == "epic_mrn"


def test_a_known_match_skips_the_check(monkeypatch):
    calls = _stub_match(monkeypatch, RuntimeError("trino down"))
    choices = _FakeChoices()
    _resolve(_BOTH, "epic_mrn", choices=choices, matched=True)
    assert calls == []
    assert _resolve(_BOTH, choices=choices).id_column == "epic_mrn"


def test_a_known_miss_is_neither_checked_nor_saved(monkeypatch):
    calls = _stub_match(monkeypatch, True)
    choices = _FakeChoices()
    _resolve(_BOTH, "epic_mrn", choices=choices, matched=False)
    assert calls == []
    assert choices.saved == {}


def test_repeating_the_saved_choice_skips_the_check_and_the_write(monkeypatch):
    calls = _stub_match(monkeypatch, True)
    choices = _FakeChoices()
    _resolve(_BOTH, "epic_mrn", choices=choices, matched=None)
    assert (len(calls), choices.writes) == (1, 1)
    _resolve(_BOTH, "epic_mrn", choices=choices, matched=None)
    assert (len(calls), choices.writes) == (1, 1)


def test_changing_the_saved_choice_saves_the_new_one(monkeypatch):
    _stub_match(monkeypatch, True)
    choices = _FakeChoices()
    _resolve(_BOTH, "epic_mrn", choices=choices, matched=None)
    _resolve(_BOTH, "accession_number", choices=choices, matched=None)
    assert choices.writes == 2
    assert _resolve(_BOTH, choices=choices).id_column == "accession_number"


def _slow_trino(monkeypatch):
    handles = []

    async def slow_execute(sql, user=None, params=None, handle=None, **_):
        handles.append(handle)
        await asyncio.sleep(10)
        return ["hit"], [{"hit": 1}]

    monkeypatch.setattr(trino_client, "execute", slow_execute)
    monkeypatch.setattr(csv_upload, "MATCH_CHECK_TIMEOUT_S", 0.05)
    return handles


def test_a_slow_check_saves_nothing_and_cancels_the_query(monkeypatch):
    handles = _slow_trino(monkeypatch)
    choices = _FakeChoices()
    _resolve(_BOTH, "epic_mrn", choices=choices, matched=None)
    assert choices.saved == {}
    assert len(handles) == 1 and handles[0].cancelled


def test_cancelling_a_timed_query_cancels_it_at_trino(monkeypatch):
    handles = _slow_trino(monkeypatch)

    async def go():
        task = asyncio.ensure_future(trino_client.execute_with_timeout("SELECT 1", 10))
        await asyncio.sleep(0.01)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task

    asyncio.run(go())
    assert handles[0].cancelled


def test_a_saved_choice_that_no_longer_applies_falls_back_to_inference():
    import hashlib

    choices = _FakeChoices()
    digest = hashlib.sha256(_BOTH).hexdigest()
    choices.saved[("u1", "c1", digest)] = ("epic_mrn", "Gone Header")
    parsed = _resolve(_BOTH, choices=choices, save=False)
    assert parsed.id_column == "accession_number"
    assert parsed.column_inferred is True


def test_a_failed_check_saves_nothing(monkeypatch):
    _stub_match(monkeypatch, RuntimeError("trino down"))
    choices = _FakeChoices()
    _resolve(_BOTH, "epic_mrn", choices=choices, matched=None)
    assert choices.saved == {}


def test_nothing_new_to_save_runs_no_check(monkeypatch):
    calls = _stub_match(monkeypatch, True)
    choices = _FakeChoices()
    _resolve(_BOTH, choices=choices, matched=None)
    _resolve(_BOTH, "epic_mrn", chat=None, choices=choices, matched=None)
    assert calls == []


def _stub_trino(monkeypatch, hit_on_call):
    sent = []

    async def fake_execute(sql, user=None, params=None, **_):
        sent.append((sql, params, user))
        return ["hit"], ([{"hit": 1}] if len(sent) == hit_on_call else [])

    monkeypatch.setattr(trino_client, "execute", fake_execute)
    return sent


def test_any_id_matches_checks_the_chosen_column_in_chunks(monkeypatch):
    sent = _stub_trino(monkeypatch, hit_on_call=2)
    ids = [f"P{i}" for i in range(7000)]
    assert asyncio.run(any_id_matches("epic_mrn", ids, "u1")) is True
    assert [len(params[0]) for _, params, _ in sent] == [5000, 2000]
    sql, _, user = sent[0]
    assert 'contains(?, "epic_mrn")' in sql
    assert "reports_curated" in sql
    assert sql.endswith("LIMIT 1")
    assert user == "u1"


def test_any_id_matches_is_false_when_no_chunk_hits(monkeypatch):
    sent = _stub_trino(monkeypatch, hit_on_call=0)
    assert asyncio.run(any_id_matches("epic_mrn", ["P1"], "u1")) is False
    assert len(sent) == 1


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


# How column guessing behaves, one case per situation the reviews raised, so a
# change can't quietly break one. Each row: file, id_column, id_header, then
# either (column, header, ids) or a phrase the 400 must contain.
_HEADER_CASES = [
    # Exact ID names, including common and run-together spellings; between
    # equally exact names, accession wins.
    (
        b"MRN,AccessionNumber\nM1,A1\n",
        None,
        None,
        ("accession_number", "AccessionNumber", ["A1"]),
    ),
    (
        b"MRN,Accession No\nM1,A1\n",
        None,
        None,
        ("accession_number", "Accession No", ["A1"]),
    ),
    (
        b"epic_mrn,accession_number\nE1,A1\n",
        None,
        None,
        ("accession_number", "accession_number", ["A1"]),
    ),
    (
        b"Medical Record Number\nM1\n",
        None,
        None,
        ("epic_mrn", "Medical Record Number", ["M1"]),
    ),
    (
        b"MedicalRecordNumber\nM1\n",
        None,
        None,
        ("epic_mrn", "MedicalRecordNumber", ["M1"]),
    ),
    (b"AccessionNo\nA1\n", None, None, ("accession_number", "AccessionNo", ["A1"])),
    (b"PatientMRN,Notes\nM1,x\n", None, None, ("epic_mrn", "PatientMRN", ["M1"])),
    # An ID name with qualifiers before it, or ID words after it, names the ID.
    (b"ExamAccession\nA1\n", None, None, ("accession_number", "ExamAccession", ["A1"])),
    (b"AccNumber,Notes\nA1,x\n", None, None, ("accession_number", "AccNumber", ["A1"])),
    # A column about an ID (a date, a status, an issuer) loses to one naming an ID.
    (b"MRN,Accession Date\nM1,2024-01-01\n", None, None, ("epic_mrn", "MRN", ["M1"])),
    (
        b"MRN,Accession Date,Accession Status\nM1,2024-01-01,final\n",
        None,
        None,
        ("epic_mrn", "MRN", ["M1"]),
    ),
    (
        b"Patient MRN Number,Accession Date\nM1,2024-01-01\n",
        None,
        None,
        ("epic_mrn", "Patient MRN Number", ["M1"]),
    ),
    (
        b"MRN Issuer,Accession\nEpic,A1\n",
        None,
        None,
        ("accession_number", "Accession", ["A1"]),
    ),
    (
        b"Accession 2024,Notes\nA1001,x\n",
        None,
        None,
        ("accession_number", "Accession 2024", ["A1001"]),
    ),
    # Related-study columns are a last resort.
    (
        b"prior_accession,accession_number\nOLD1,NEW1\n",
        None,
        None,
        ("accession_number", "accession_number", ["NEW1"]),
    ),
    (b"prior_accession,MRN\nA1,M1\n", None, None, ("epic_mrn", "MRN", ["M1"])),
    (
        b"prior_accession,notes\nA1,x\n",
        None,
        None,
        ("accession_number", "prior_accession", ["A1"]),
    ),
    # Whole words only: Impingement isn't an MPI.
    (b"Name,Impingement\nBob,yes\n", None, None, "couldn't tell"),
    # Single column: a first row shaped like the values below is an ID and kept.
    (
        b"MRN1\nMRN12345\nMRN23456\n",
        "epic_mrn",
        None,
        ("epic_mrn", None, ["MRN1", "MRN12345", "MRN23456"]),
    ),
    (
        b"ACC1\nACC123\nACC456\n",
        "accession_number",
        None,
        ("accession_number", None, ["ACC1", "ACC123", "ACC456"]),
    ),
    (
        b"MRN 123\nMRN 456\n",
        "epic_mrn",
        None,
        ("epic_mrn", None, ["MRN 123", "MRN 456"]),
    ),
    (
        b"A1001\nA1002\n",
        "accession_number",
        "A1001",
        ("accession_number", None, ["A1001", "A1002"]),
    ),
    (b"ACC1\nACC123\nACC456\n", None, None, "no header row"),
    # Single column: any other first row with digits is left out and never named.
    (
        b"E12345\n123456\n234567\n",
        "accession_number",
        None,
        ("accession_number", None, ["123456", "234567"]),
    ),
    (
        b"MRN12345\n1234567\n2345678\n",
        "epic_mrn",
        None,
        ("epic_mrn", None, ["1234567", "2345678"]),
    ),
    (
        b"12 345\n23456\n34567\n",
        "epic_mrn",
        None,
        ("epic_mrn", None, ["23456", "34567"]),
    ),
    (
        b"List_2024\nA123\nA456\n",
        "accession_number",
        None,
        ("accession_number", None, ["A123", "A456"]),
    ),
    (
        b"Cohort 2024\n12345\n23456\n",
        "epic_mrn",
        None,
        ("epic_mrn", None, ["12345", "23456"]),
    ),
    (b"Accession 2024\nA1001\n", None, None, ("accession_number", None, ["A1001"])),
    (b"MRN12345\n1234567\n2345678\n", None, None, "not shown"),
    # Several columns with no header row need one.
    (b"MRN12345,ACC999\nMRN23456,ACC888\n", None, None, "no header row"),
    (b"MRN12345,ACC999\nMRN23456,ACC888\n", "epic_mrn", None, "no header row"),
    (b"MRN12345,ACC999\nMRN23456,ACC888\n", None, "MRN12345", "no header row"),
    (b"MRN 12345,Smith\nMRN 23456,Jones\n", None, None, "no header row"),
    (
        b"12345678,Smith,1970-01-01\n23456789,Jones,1980-02-02\n",
        None,
        None,
        "no header row",
    ),
    # Ambiguity is asked about, unless another ID kind is usable (with a note).
    (
        b"MRN,Patient ID,Exam Accession\nM1,P1,A1\n",
        None,
        None,
        ("accession_number", "Exam Accession", ["A1"]),
    ),
    (b"Patient ID,MRN\nP1,M1\n", None, None, "several columns"),
    (b"accession,accession_number\nA1,A2\n", None, None, "several columns"),
    # An exact header name picks its column even when another normalizes alike.
    (b"MRN,MRN #\nM1,M2\n", "epic_mrn", "MRN #", ("epic_mrn", "MRN #", ["M2"])),
    (b"MRN,mrn\nP1,M1\n", "epic_mrn", "Mrn", "2 columns are named"),
]


def test_passing_over_an_ambiguous_id_kind_says_so():
    parsed = parse_csv_ids(b"MRN,Patient ID,Exam Accession\nM1,P1,A1\n", None)
    assert "could each hold epic_mrn" in parsed.notes[-1]


@pytest.mark.parametrize("raw, column, header, expected", _HEADER_CASES)
def test_header_cases(raw, column, header, expected):
    first_row = raw.split(b"\n")[0].decode().split(",")
    if isinstance(expected, str):
        detail = _bad(raw, column, header)
        assert expected in detail
        if expected in ("no header row", "not shown"):
            for value in first_row:
                assert value not in detail
        return
    parsed = parse_csv_ids(raw, column, header)
    assert (parsed.id_column, parsed.id_header, parsed.ids) == expected
    if expected[1] is None:
        assert not any(v in " ".join(parsed.notes) for v in first_row)
