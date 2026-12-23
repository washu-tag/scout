"""Turns a request in plain words into the Find view's filters, with the site's language model or,
without one, by keywords. Either way only values the user can already see are chosen, and
anything else is dropped, so the filters stay editable and nothing outside the user's projects is
searched."""

import json
import re
from collections.abc import Iterable
from datetime import date
from typing import Any

import httpx
from fastapi import HTTPException

from .members import ROLES
from .search import INACTIVE_ID, MAX_SCAN_TERMS, SCAN_TERM
from .settings import Settings

MAX_PROJECTS = 400
_NOTE = re.compile(r"[\r\n\t]+")


def vocabulary(projects: list[dict], modalities: Iterable[str]) -> dict[str, Any]:
    # The page shows the inactive projects as one, so the model picks that one.
    shown = [(p["id"], p["name"]) for p in projects if not p.get("inactive")]
    if any(p.get("inactive") for p in projects):
        shown.append((INACTIVE_ID, "Inactive projects"))
    return {
        "projects": shown[:MAX_PROJECTS],
        "modalities": sorted({m for m in modalities if m}),
        "years": None,
    }


def _choices(values: list[str]) -> dict:
    items = {"type": "string", "enum": values} if values else {"type": "string"}
    return {"type": "array", "items": items}


def schema(vocab: dict) -> dict:
    properties = {
        "projects": _choices([p for p, _ in vocab["projects"]]),
        "roles": _choices(ROLES),
        "modalities": _choices(vocab["modalities"]),
        "year_from": {"type": ["integer", "null"]},
        "year_to": {"type": ["integer", "null"]},
        "added_within_days": {"type": ["integer", "null"]},
        "accession": {"type": "string", "enum": ["any", "with", "without"]},
        "scan_terms": {"type": "array", "items": {"type": "string"}},
        "scan_all": {"type": "boolean"},
        "unmapped": {"type": "array", "items": {"type": "string"}},
    }
    return {"type": "object", "properties": properties, "required": list(properties)}


def prompt(vocab: dict, today: date) -> str:
    projects = (
        "\n".join(f"{pid}: {name}" for pid, name in vocab["projects"]) or "(none)"
    )
    years = (
        f"{vocab['years'][0]} to {vocab['years'][1]}" if vocab["years"] else "unknown"
    )
    return f"""You turn a request for imaging sessions into search filters for an imaging archive.
Today is {today.isoformat()}. Copy values exactly from the lists below. Leave a filter empty
unless the request asks for it.

- projects: only projects the request names or clearly describes.
- roles: "projects I own" is owner, "projects I'm a member of" is member.
- modalities: CT, MR (MRI), PT (PET), US (ultrasound), and the others listed.
- year_from, year_to: years of the exam date. "Last year" is {today.year - 1}.
- added_within_days: only when the request is about when sessions were added to the archive.
- accession: "with" or "without" only when the request mentions accession numbers, else "any".
- scan_terms: one entry per scan the request asks for, each the words that scan's type
  (usually its series description) must contain, for a body part, contrast or sequence, such
  as "t1", "flair" or "chest contrast". Lowercase, at most 3.
- scan_all: true when a session needs a scan for every entry ("T1 and FLAIR"), false when
  any one will do ("T1 or FLAIR").
- unmapped: short phrases from the request that none of these filters can express.

Projects (ID: name):
{projects}

Modalities: {", ".join(vocab["modalities"]) or "(none)"}
Exam years in the archive: {years}"""


def clean(raw: Any, vocab: dict) -> dict:
    raw = raw if isinstance(raw, dict) else {}

    def pick(key: str, allowed: list[str]) -> list[str]:
        values = raw.get(key) if isinstance(raw.get(key), list) else []
        return [v for v in dict.fromkeys(values) if v in allowed][:50]

    def number(key: str, low: int, high: int) -> int | None:
        value = raw.get(key)
        return value if isinstance(value, int) and low <= value <= high else None

    terms = [
        t.strip().lower() for t in raw.get("scan_terms") or [] if isinstance(t, str)
    ]
    terms = [t for t in dict.fromkeys(terms) if SCAN_TERM.match(t)][:MAX_SCAN_TERMS]
    notes = [
        _NOTE.sub(" ", n).strip()[:80]
        for n in raw.get("unmapped") or []
        if isinstance(n, str)
    ]
    accession = raw.get("accession")
    return {
        "projects": pick("projects", [p for p, _ in vocab["projects"]]),
        "roles": pick("roles", ROLES),
        "modalities": pick("modalities", vocab["modalities"]),
        "yearFrom": number("year_from", 1900, 2100),
        "yearTo": number("year_to", 1900, 2100),
        "addedWithinDays": number("added_within_days", 1, 3650),
        "accession": accession if accession in ("with", "without") else None,
        "scanTerms": terms,
        "scanAll": raw.get("scan_all") is True and len(terms) > 1,
        "unmapped": [n for n in notes if n][:5],
    }


# Words that name a modality in any case, then abbreviations that count only in capitals, since
# "us", "pt", "mr" and "mrs" are ordinary words too.
_MODALITY_WORDS = [
    ("CT", r"\b(ct|cts|cat scans?)\b", None),
    ("MR", r"\b(mri|mris)\b", r"\bMRs?\b"),
    ("PT", r"\bpet\b", r"\bPT\b"),
    ("US", r"\bultrasounds?\b", r"\bUS\b"),
    ("XA", r"\b(xa|angiograms?)\b", None),
    ("CR", r"\b(x-?rays?|radiographs?)\b", r"\bCR\b"),
    ("DX", r"\b(x-?rays?|radiographs?)\b", r"\bDX\b"),
]
_STOP = set(
    "contrast accession report reports the and any some their that those these without"
    " follow follow-up followup prior no not or with showing scan scans from in since after"
    " before added".split()
)
_UNITS = {"day": 1, "week": 7, "month": 30, "year": 365}
_YEAR = r"((?:19|20)\d\d)"
_SCAN_WORD = r"([a-z0-9][a-z0-9-]{1,30})"
_NEXT_SCAN = re.compile(
    rf"\s*(?:scans?\b)?\s*,?\s*(and|or)?\s+(?:an?\s+|the\s+)?{_SCAN_WORD}", re.ASCII
)


def _names(word: str, caps: str | None, lower: str, original: str) -> bool:
    return bool(
        re.search(word, lower, re.ASCII)
        or (caps and re.search(caps, original, re.ASCII))
    )


def by_keywords(question: str, vocab: dict, today: date) -> dict:
    """The filters a request names by keywords, as `clean` gives the language model's."""
    text = " " + re.sub("[“”]", '"', question.lower()) + " "
    original = f" {question} "
    raw: dict[str, Any] = {
        "modalities": [
            m
            for m, word, caps in _MODALITY_WORDS
            if _names(word, caps, text, original) and m in vocab["modalities"]
        ],
        "roles": [],
    }
    if re.search(
        r"\b(i own|i'm an owner|projects i own|my own projects|as owner)\b", text
    ):
        raw["roles"].append("owner")
    if re.search(r"\b(i'm a member|i am a member|member of)\b", text):
        raw["roles"].append("member")
    if m := re.search(
        rf"\b(?:(?:from|between)\s+{_YEAR}\s*(?:to|and|-|–|through|until)|{_YEAR}\s*(?:-|–|to))"
        rf"\s*{_YEAR}\b",
        text,
    ):
        raw["year_from"], raw["year_to"] = int(m[1] or m[2]), int(m[3])
    elif m := re.search(rf"\b(since|after|before)\s+{_YEAR}\b", text):
        if m[1] == "before":
            raw["year_to"] = int(m[2]) - 1
        else:
            raw["year_from"] = int(m[2]) + (m[1] == "after")
    elif m := re.search(rf"\b{_YEAR}\b", text):
        raw["year_from"] = raw["year_to"] = int(m[1])
    elif re.search(r"\blast year\b", text):
        raw["year_from"] = raw["year_to"] = today.year - 1
    elif re.search(r"\bthis year\b", text):
        raw["year_from"] = raw["year_to"] = today.year
    if m := re.search(
        r"\badded (?:in )?(?:the )?(?:last|past) (\d+ )?(day|week|month|year)s?\b", text
    ):
        raw["added_within_days"] = int(m[1] or 1) * _UNITS[m[2]]
    elif re.search(r"\b(newly added|recently added|new sessions)\b", text):
        raw["added_within_days"] = 30
    if re.search(r"\b(without|no|missing) (an )?accession", text):
        raw["accession"] = "without"
    elif re.search(r"\bwith (an )?accession", text):
        raw["accession"] = "with"
    raw["projects"] = [
        pid
        for pid, name in vocab["projects"]
        if f" {pid.lower()} " in text or (len(name) > 5 and name.lower() in text)
    ]
    terms = [t.strip() for t in re.findall(r'"([^"]{2,40})"', text)]

    def scan_word(w: str) -> None:
        if w not in _STOP and not any(
            _names(word, caps, f" {w} ", f" {w} ") for _, word, caps in _MODALITY_WORDS
        ):
            terms.append(w)

    joins = set()
    for m in re.finditer(
        rf"\b(?:with|showing)\s+(?:an?\s+|the\s+)?{_SCAN_WORD}", text, re.ASCII
    ):
        scan_word(m[1])
        at = m.end()
        while (n := _NEXT_SCAN.match(text, at)) and (n[1] or "," in n[0]):
            if n[1]:
                joins.add(n[1])
            scan_word(n[2])
            at = n.end()
    raw["scan_terms"] = list(dict.fromkeys(terms))[:3]
    raw["scan_all"] = "and" in joins and "or" not in joins
    return clean(raw, vocab)


async def interpret(settings: Settings, question: str, vocab: dict) -> dict:
    if not settings.llm_url or not settings.llm_model:
        return {"filter": by_keywords(question, vocab, date.today()), "model": None}
    messages = [
        {"role": "system", "content": prompt(vocab, date.today())},
        {"role": "user", "content": question},
    ]
    base, headers = settings.llm_url.rstrip("/"), {}
    if settings.llm_api == "openai":
        url = base + "/chat/completions"
        request = {
            "model": settings.llm_model,
            "temperature": 0,
            "messages": messages,
            "response_format": {
                "type": "json_schema",
                "json_schema": {"name": "filter", "schema": schema(vocab)},
            },
        }
        if settings.llm_api_key:
            headers["authorization"] = (
                f"Bearer {settings.llm_api_key.get_secret_value()}"
            )
    else:
        url = base + "/api/chat"
        request = {
            "model": settings.llm_model,
            "stream": False,
            "think": False,
            "format": schema(vocab),
            "options": {"temperature": 0},
            "messages": messages,
        }
    try:
        async with httpx.AsyncClient(
            timeout=settings.llm_timeout_seconds, trust_env=False
        ) as client:
            response = await client.post(url, json=request, headers=headers)
    except httpx.RequestError:
        raise HTTPException(
            503, "The language model is not reachable right now."
        ) from None
    if response.status_code != 200:
        raise HTTPException(502, f"The language model answered {response.status_code}.")
    try:
        body = response.json()
        content = (
            body["choices"][0]["message"]["content"]
            if settings.llm_api == "openai"
            else body["message"]["content"]
        )
        raw = json.loads(content)
    except (ValueError, KeyError, TypeError):
        raise HTTPException(
            502, "The language model's answer could not be used."
        ) from None
    return {"filter": clean(raw, vocab), "model": settings.llm_model}
