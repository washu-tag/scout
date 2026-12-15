"""What the routes share: who is asking, as XNAT shows them, and the app's stores."""

import asyncio
from typing import Annotated

from fastapi import Depends, Request

from .. import projects, search
from ..auth import CurrentUser, User, read_session
from ..delivery import LaunchIds, RunNotices
from ..downloadlog import DownloadLog
from ..people import AccessRequests, People
from ..settings import Settings
from ..worklists import Visible, Worklists


def _settings(request: Request) -> Settings:
    return request.app.state.settings


Config = Annotated[Settings, Depends(_settings)]


async def user_projects(
    request: Request, user: User, renew: bool = False
) -> list[dict]:
    """The projects the user can open or ask to join, reused while fresh."""
    state = request.app.state
    return await state.projects.get(
        user.username, lambda: projects.projects(state.settings, user.token), renew
    )


async def _user_projects(request: Request, user: CurrentUser) -> list[dict]:
    return await user_projects(request, user)


UserProjects = Annotated[list[dict], Depends(_user_projects)]


async def session_types(request: Request, user: User) -> list[str]:
    state = request.app.state
    return await state.types.get(
        user.username, lambda: search.session_types(state.settings, user.token)
    )


async def _viewer(request: Request, user: CurrentUser) -> search.Viewer:
    found, types = await asyncio.gather(
        user_projects(request, user), session_types(request, user)
    )
    readable = [p for p in found if p["role"] != "none"]
    return search.Viewer(
        settings=request.app.state.settings,
        username=user.username,
        token=user.token,
        types=tuple(types),
        readable=tuple(p["id"] for p in readable),
        inactive=tuple(p["id"] for p in readable if p.get("inactive")),
    )


AsViewer = Annotated[search.Viewer, Depends(_viewer)]


async def projects_of(viewer: search.Viewer, sessions) -> dict[str, str]:
    """The XNAT project of each of these sessions the user can read."""
    if not isinstance(sessions, list) or not all(isinstance(s, str) for s in sessions):
        return {}
    return {
        sid: s["project"] for sid, s in (await search.placed(viewer, sessions)).items()
    }


def visibility(viewer: search.Viewer) -> Visible:
    async def check(ids: list[str]) -> set[str]:
        return set(await search.placed(viewer, ids))

    return check


def display_name(request: Request, user: User) -> str:
    return (read_session(request) or {}).get("name") or user.username


def _worklists(request: Request) -> Worklists:
    return request.app.state.worklists


def _people(request: Request) -> People:
    return request.app.state.people


def _requests(request: Request) -> AccessRequests:
    return request.app.state.requests


def _notices(request: Request) -> RunNotices:
    return request.app.state.notices


def _launch_ids(request: Request) -> LaunchIds:
    return request.app.state.launch_ids


def _download_log(request: Request) -> DownloadLog:
    return request.app.state.download_log


Lists = Annotated[Worklists, Depends(_worklists)]
Directory = Annotated[People, Depends(_people)]
Requests = Annotated[AccessRequests, Depends(_requests)]
Notices = Annotated[RunNotices, Depends(_notices)]
Launches = Annotated[LaunchIds, Depends(_launch_ids)]
Downloads = Annotated[DownloadLog, Depends(_download_log)]
