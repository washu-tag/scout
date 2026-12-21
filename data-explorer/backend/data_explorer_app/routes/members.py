"""A project's people, changed as the signed-in user, and the requests to join it that wait for
its owners. XNAT decides who may change a project's people."""

from fastapi import APIRouter, BackgroundTasks, Body, HTTPException, Request

from .. import details, members, notices, xnat
from ..auth import CurrentUser, User
from .deps import Config, Directory, Requests, UserProjects, display_name

router = APIRouter(prefix="/api/projects/{project}")


def _role_in(found: list[dict], project: str) -> str:
    held = next((p for p in found if p["id"] == project), None)
    if not held:
        raise HTTPException(404, "Not found in XNAT.")
    return held["role"]


def _access_changed(request: Request, owner: str, login: str) -> None:
    """Drops what Data Explorer keeps of the owner's and that person's access."""
    state = request.app.state
    state.projects.drop(owner)
    account = xnat.login(login)
    for name in {
        login,
        *(k for k in state.projects.keys() if xnat.login(k) == account),
    }:
        state.projects.drop(name)
        state.types.drop(name)
        state.searches.drop_user(name)


async def _set_role(
    request: Request,
    settings,
    people,
    user: User,
    project: str,
    login: str,
    role: str,
    add: bool = False,
) -> bool:
    """`login` is a Scout username or the XNAT login of a project member. Whether the person
    was added, rather than given a new role. With `add`, someone already in the project is
    left as they are."""
    account = xnat.login(login)
    current = await members.roles(settings, user.token, project)
    if add and account in current:
        raise HTTPException(409, "This person is already in the project.")
    if account not in current and not await people.knows_xnat(login):
        raise HTTPException(
            409,
            "This person has no XNAT account yet. Ask them to open Data Explorer once.",
        )
    await members.set_role(settings, user.token, project, account, role, current)
    _access_changed(request, user.username, login)
    return account not in current


@router.get("/people")
async def people(project: str, user: CurrentUser, settings: Config):
    return {"people": await details.people(settings, user.token, project)}


@router.put("/members/{login}")
async def set_member(
    project: str,
    login: str,
    request: Request,
    user: CurrentUser,
    settings: Config,
    people: Directory,
    background: BackgroundTasks,
    body: dict = Body(),
):
    members.check(project, login, body.get("role"))
    if await _set_role(
        request,
        settings,
        people,
        user,
        project,
        login,
        body["role"],
        body.get("add") is True,
    ):
        background.add_task(
            notices.added,
            settings,
            request.app.state.oidc,
            project,
            login,
            body["role"],
            people,
        )
    return {"role": body["role"]}


@router.delete("/members/{login}")
async def remove_member(
    project: str, login: str, request: Request, user: CurrentUser, settings: Config
):
    members.check(project, login)
    current = await members.roles(settings, user.token, project)
    await members.remove(settings, user.token, project, xnat.login(login), current)
    _access_changed(request, user.username, login)
    return {"removed": login}


@router.get("/access")
async def access_requests(
    project: str, user: CurrentUser, found: UserProjects, asked: Requests
):
    """Owners see every request to join the project; anyone else only their own."""
    members.check(project)
    mine = None if _role_in(found, project) == "owner" else user.username
    return {"requests": await asked.waiting(project, mine)}


@router.post("/access")
async def ask_access(
    project: str,
    request: Request,
    user: CurrentUser,
    settings: Config,
    found: UserProjects,
    asked: Requests,
    people: Directory,
    background: BackgroundTasks,
    body: dict = Body(),
):
    members.check(project)
    if _role_in(found, project) != "none":
        raise HTTPException(409, "You can already open this project.")
    role = body.get("role") or "collaborator"
    await asked.ask(project, user.username, role, body.get("note") or "")
    background.add_task(
        notices.access_requested,
        settings,
        request.app.state.oidc,
        user.token,
        project,
        user.username,
        display_name(request, user),
        role,
        people,
    )
    return {"asked": role}


@router.post("/access/{login}")
async def answer_access(
    project: str,
    login: str,
    request: Request,
    user: CurrentUser,
    settings: Config,
    found: UserProjects,
    asked: Requests,
    people: Directory,
    background: BackgroundTasks,
    body: dict = Body(),
):
    members.check(project, login)
    if _role_in(found, project) != "owner":
        raise HTTPException(403, "Only an owner of this project can answer requests.")
    waiting = await asked.waiting(project, login)
    if not waiting:
        raise HTTPException(404, "This request was already answered.")
    approve = body.get("approve")
    role = None
    if approve is True:
        role = body.get("role") or waiting[0]["role"]
        members.check(project, login, role)
        await _set_role(request, settings, people, user, project, login, role)
    elif approve is not False:
        raise HTTPException(400, "Approve or decline the request.")
    await asked.drop(project, login)
    background.add_task(
        notices.access_answered,
        settings,
        request.app.state.oidc,
        project,
        login,
        role,
    )
    return {"approved": approve}
