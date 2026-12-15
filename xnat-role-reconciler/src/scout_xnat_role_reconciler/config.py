"""The mapping list, parsed strictly from JSON.

The chart's `fail` helper checks the same rules at deploy time; both read
`tests/data/mapping-cases.json` in their tests.
"""

import json
import re

from pydantic import BaseModel, ConfigDict, StrictBool, StrictStr, ValidationError

from .model import RoleMapping

GROUP_PATH = re.compile(r"/[^/\x00-\x1f]+")
# A dot is refused because XNAT's REST API may read a role name's ending after a
# dot as a format suffix and act on another role. A semicolon is refused because
# a servlet container may read what follows a semicolon as a path parameter.
ROLE_FORBIDDEN = re.compile(r"[./\\%?#;\x00-\x1f\x7f]")


class _Entry(BaseModel):
    model_config = ConfigDict(extra="forbid")

    keycloak_group: StrictStr
    xnat_role: StrictStr
    dry_run: StrictBool = False
    retire: StrictBool = False


def _entry_problems(index: int, entry: _Entry) -> list[str]:
    problems = []
    group, role = entry.keycloak_group, entry.xnat_role
    if group != group.strip() or not GROUP_PATH.fullmatch(group):
        problems.append(f"entry {index}: keycloak_group must be a top-level group path")
    if not role or role != role.strip() or ROLE_FORBIDDEN.search(role):
        problems.append(f"entry {index}: xnat_role is not a valid XNAT site role name")
    return problems


def parse_mappings(text: str) -> tuple[tuple[RoleMapping, ...], list[str]]:
    """The mappings and an empty list, or no mappings and every problem found."""
    try:
        raw = json.loads(text)
    except json.JSONDecodeError as exc:
        return (), [f"not valid JSON: {exc.msg}"]
    if not isinstance(raw, list):
        return (), ["must be a JSON list"]
    entries: list[_Entry] = []
    problems: list[str] = []
    for index, item in enumerate(raw):
        try:
            entry = _Entry.model_validate(item)
        except ValidationError as exc:
            problems += [f"entry {index}: {_describe(err)}" for err in exc.errors()]
            continue
        problems += _entry_problems(index, entry)
        entries.append(entry)
    roles = [e.xnat_role for e in entries]
    problems += [
        f"xnat_role {r!r} appears in more than one entry"
        for r in sorted(set(roles))
        if roles.count(r) > 1
    ]
    if problems:
        return (), problems
    return (
        tuple(
            RoleMapping(e.keycloak_group, e.xnat_role, e.dry_run, e.retire)
            for e in entries
        ),
        [],
    )


def _describe(error: dict) -> str:
    where = ".".join(str(part) for part in error["loc"]) or "entry"
    return f"{where}: {error['msg']}"
