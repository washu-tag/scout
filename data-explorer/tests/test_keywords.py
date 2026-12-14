"""Reading a Find request by keywords, where the site has no language model: the same words and
filters as the language model's path, from the same vocabulary."""

import asyncio
from datetime import date

import pytest
from data_explorer_app import llm
from data_explorer_app.settings import Settings

PROJECTS = [
    {"id": "PULM_NODULE", "name": "Pulmonary Nodule Cohort"},
    {"id": "OLD", "name": "Old", "inactive": True},
]
VOCAB = llm.vocabulary(PROJECTS, ["CT", "MR"])
WIDE = llm.vocabulary(PROJECTS, ["CT", "MR", "PT", "US", "CR", "DX"])
TODAY = date(2026, 6, 1)


def read(question, vocab=VOCAB):
    return llm.by_keywords(question, vocab, TODAY)


def test_without_a_model_interpret_reads_by_keywords():
    found = asyncio.run(llm.interpret(Settings(), "chest CTs from 2024", VOCAB))
    assert found["model"] is None
    assert found["filter"]["modalities"] == ["CT"]
    assert found["filter"]["yearFrom"] == found["filter"]["yearTo"] == 2024


def test_modality_years_project_and_scan_type_words():
    f = read(
        'chest CTs from 2023 to 2024 in the pulmonary nodule cohort, "axial", with a t1 scan'
    )
    assert f["modalities"] == ["CT"]
    assert (f["yearFrom"], f["yearTo"]) == (2023, 2024)
    assert f["projects"] == ["PULM_NODULE"]
    assert f["scanTerms"] == ["axial", "t1"]
    assert read("everything in inactive projects")["projects"] == ["~inactive"]


def test_accession_and_recency():
    f = read("sessions without an accession added in the last 2 weeks")
    assert (f["accession"], f["addedWithinDays"]) == ("without", 14)
    assert read("newly added CTs")["addedWithinDays"] == 30


def test_only_the_sites_modalities_and_short_ones_only_in_capitals():
    assert read("ultrasounds")["modalities"] == []
    assert read("show us the brain MRIs from 2024", WIDE)["modalities"] == ["MR"]
    assert read("pt with nodules on CT", WIDE)["modalities"] == ["CT"]
    assert read("Mrs Smith CT", WIDE)["modalities"] == ["CT"]
    assert sorted(read("US and PT exams", WIDE)["modalities"]) == ["PT", "US"]
    assert sorted(read("chest x-rays", WIDE)["modalities"]) == ["CR", "DX"]


@pytest.mark.parametrize(
    "question, years",
    [
        ("CT chest 2020-2023", (2020, 2023)),
        ("CTs since 2021", (2021, None)),
        ("CTs after 2021", (2022, None)),
        ("CTs before 2021", (None, 2020)),
        ("CTs from last year", (2025, 2025)),
        ("CTs this year", (2026, 2026)),
    ],
)
def test_years(question, years):
    f = read(question)
    assert (f["yearFrom"], f["yearTo"]) == years


def test_roles():
    assert read("CTs in projects I own")["roles"] == ["owner"]
    assert read("MRIs where I am a member")["roles"] == ["member"]


def test_and_between_scan_types_is_all_of_them_and_or_any():
    both = read("brain MRI with T1 and FLAIR from 2024")
    assert (both["scanTerms"], both["scanAll"], both["yearFrom"]) == (
        ["t1", "flair"],
        True,
        2024,
    )
    either = read("MRI with a T1 or a FLAIR scan")
    assert (either["scanTerms"], either["scanAll"]) == (["t1", "flair"], False)
    listed = read("MRI with a T1 scan, DWI and SWI")
    assert (listed["scanTerms"], listed["scanAll"]) == (["t1", "dwi", "swi"], True)
    one = read("CT with contrast and no accession")
    assert (one["scanTerms"], one["scanAll"], one["accession"]) == (
        [],
        False,
        "without",
    )
    assert read("MRI with T1 and in 2024")["scanTerms"] == ["t1"]
    assert read("CTs with follow-up")["scanTerms"] == []


def test_a_quoted_term_xnat_couldnt_search_is_left_out():
    assert read('"t1 <axial>" CT')["scanTerms"] == []
