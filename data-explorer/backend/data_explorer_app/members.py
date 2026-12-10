"""A project's people, changed as the signed-in user. XNAT decides who may change them (the
project's owners). Moving someone to another role is an add to the new group and a removal from
the old, the way XNAT's own approval does it, and a project always keeps an owner."""

import re

from fastapi import HTTPException

from . import xnat
from .settings import Settings

ROLES = ("owner", "member", "collaborator")
PROJECT = re.compile(r"^[A-Za-z0-9_\-][A-Za-z0-9_.\-]{0,127}$")
LOGIN = re.compile(r"^[A-Za-z0-9_@-][A-Za-z0-9_.@-]{0,127}$")


def check(project: str, login: str | None = None, role: str | None = None) -> None:
    if not PROJECT.match(project):
        raise HTTPException(404, "Not found in XNAT.")
    if login is not None and not LOGIN.match(login):
        raise HTTPException(400, "That is not a valid username.")
    if role is not None and role not in ROLES:
        raise HTTPException(400, "A project role is owner, member or collaborator.")


async def roles(settings: Settings, token: str, project: str) -> dict[str, set[str]]:
    """Each person's roles in the project, from XNAT's standard groups."""
    found: dict[str, set[str]] = {}
    for row in await xnat.rows(settings, token, f"/data/projects/{project}/users", {}):
        for role in ROLES:
            if row.get("GROUP_ID") == f"{project}_{role}" and row.get("login"):
                found.setdefault(row["login"], set()).add(role)
    return found


def _keeps_an_owner(current: dict[str, set[str]], login: str, role: str | None) -> None:
    owners = {who for who, held in current.items() if "owner" in held}
    if owners == {login} and role != "owner":
        raise HTTPException(409, "A project keeps at least one owner.")


async def set_role(
    settings: Settings, token: str, project: str, login: str, role: str, current: dict
) -> None:
    held = current.get(login, set())
    _keeps_an_owner(current, login, role)
    if role not in held:
        await xnat.change_member(
            settings, token, "PUT", project, f"{project}_{role}", login
        )
        if role not in (await roles(settings, token, project)).get(login, set()):
            raise HTTPException(502, "XNAT did not add this person to the project.")
    for old in held - {role}:
        await xnat.change_member(
            settings, token, "DELETE", project, f"{project}_{old}", login
        )


async def remove(
    settings: Settings, token: str, project: str, login: str, current: dict
) -> None:
    held = current.get(login)
    if not held:
        raise HTTPException(404, "This person is not in the project.")
    _keeps_an_owner(current, login, None)
    for old in held:
        await xnat.change_member(
            settings, token, "DELETE", project, f"{project}_{old}", login
        )
