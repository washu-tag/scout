"""Turns a request in plain words into the Find view's filters with the site's language model.
The model only chooses among values the user can already see, and anything else it returns is
dropped, so the filters stay editable and nothing outside the user's projects is searched."""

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


async def interpret(settings: Settings, question: str, vocab: dict) -> dict:
    if not settings.llm_url or not settings.llm_model:
        raise HTTPException(404, "No language model is set up for Data Explorer.")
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
