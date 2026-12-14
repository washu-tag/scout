"""Sessions waiting in XNAT's prearchive, archived or deleted as the signed-in user: XNAT decides
who may."""

import re

from fastapi import APIRouter, Body, HTTPException, Request

from .. import details, members, xnat
from ..auth import CurrentUser
from .deps import Config

TIMESTAMP = re.compile(r"^[0-9_]{1,40}$")
SUBJECT = re.compile(r"^[A-Za-z0-9_\-]{1,64}$")

router = APIRouter(prefix="/api/incoming")
WAITING = "/{project}/{timestamp}/{name}"


def _waiting(project: str, timestamp: str, name: str) -> None:
    members.check(project)
    if not TIMESTAMP.match(timestamp) or not xnat.XNAT_ID.match(name):
        raise HTTPException(404, "This session is not waiting in XNAT.")


@router.get("")
async def waiting(user: CurrentUser, settings: Config):
    return {"sessions": await details.prearchive(settings, user.token)}


@router.get(WAITING + "/log")
async def why_waiting(
    project: str, timestamp: str, name: str, user: CurrentUser, settings: Config
):
    _waiting(project, timestamp, name)
    reason = await details.waiting_reason(
        settings, user.token, project, timestamp, name
    )
    return {"reason": reason}


@router.post(WAITING + "/archive")
async def archive(
    project: str,
    timestamp: str,
    name: str,
    request: Request,
    user: CurrentUser,
    settings: Config,
    body: dict = Body(),
):
    _waiting(project, timestamp, name)
    subject = body.get("subject") or None
    if subject is not None and (
        not isinstance(subject, str) or not SUBJECT.match(subject)
    ):
        raise HTTPException(400, "A subject label is letters, digits, - and _.")
    merge = body.get("merge") is True
    await xnat.archive(settings, user.token, project, timestamp, name, merge, subject)
    request.app.state.searches.drop_user(user.username)
    return {"archived": name}


@router.delete(WAITING)
async def delete(
    project: str, timestamp: str, name: str, user: CurrentUser, settings: Config
):
    _waiting(project, timestamp, name)
    await xnat.delete_incoming(settings, user.token, project, timestamp, name)
    return {"deleted": name}
