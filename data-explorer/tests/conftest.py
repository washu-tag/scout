"""Setup the test files share: the app's Origin, a signed-in client and XNAT as each user sees
it. The XNAT token in these tests is the username, as fakexnat expects."""

import os
from datetime import UTC, datetime

import pytest
from data_explorer_app import process, projects, search
from data_explorer_app.app import create_app
from data_explorer_app.auth import User, get_user
from data_explorer_app.oidc import SESSION_COOKIE
from data_explorer_app.settings import Settings
from fastapi.testclient import TestClient

# The app needs a database URL; tests that use the database open it themselves.
os.environ.setdefault(
    "DATA_EXPLORER_DATABASE_URL",
    os.environ.get("DATA_EXPLORER_TEST_DATABASE_URL")
    or "postgresql://127.0.0.1:1/none",
)


@pytest.fixture(autouse=True)
def fresh_listings(monkeypatch):
    """Every test asks XNAT for workflows afresh, not from another test's memo."""
    monkeypatch.setattr(process, "_LISTED", search.Memo(process.LISTING_FRESH))
    monkeypatch.setattr(process, "_PLUGIN", search.Memo(process.PLUGIN_FRESH))


@pytest.fixture
def origin() -> dict[str, str]:
    """The Origin header the app takes writes from."""
    return {"origin": Settings().app_url}


class MadeLaunches:
    """The launches made from Data Explorer, kept in memory as Launches keeps them in Postgres."""

    def __init__(self):
        self.rows: list[dict] = []

    async def begin(self, username, projects):
        row = {
            "id": f"made-{len(self.rows) + 1}",
            "username": username,
            "at": datetime.now(UTC),
            "projects": dict.fromkeys(projects),
        }
        self.rows.append(row)
        return row["id"]

    async def answer(self, made, project, launch_id, taken):
        row = next(r for r in self.rows if r["id"] == made)
        row["projects"][project] = {"launch": launch_id, "taken": taken}

    async def close(self, made):
        row = next(r for r in self.rows if r["id"] == made)
        for p, got in row["projects"].items():
            row["projects"][p] = got or {"launch": "", "taken": 0}

    @staticmethod
    def shown(row):
        answered = [a for a in row["projects"].values() if a]
        return {
            "id": row["id"],
            "username": row["username"],
            "at": row["at"],
            "launchIds": sorted(a["launch"] for a in answered if a["launch"]),
            "taken": {a["launch"]: a["taken"] for a in answered if a["launch"]},
            "pending": len(answered) < len(row["projects"]),
            "projects": {p: a and dict(a) for p, a in row["projects"].items()},
        }

    async def recent(self, username, days):
        return [self.shown(r) for r in self.rows if r["username"] == username]

    async def of(self, launch_ids):
        return {
            launch: self.shown(row)
            for row in self.rows
            for launch in self.shown(row)["launchIds"]
            if launch in launch_ids
        }


@pytest.fixture
def signed_in(origin):
    """Makes a client signed in as a user, sending the Origin writes need."""

    def client(username: str = "jsmith", **settings) -> TestClient:
        app = create_app(Settings(session_secret="x" * 32, **settings))
        app.dependency_overrides[get_user] = lambda: User(
            username=username, token=username
        )
        app.state.launches = MadeLaunches()
        made = TestClient(app, follow_redirects=False, headers=origin)
        made.cookies.set(SESSION_COOKIE, app.state.cookies.seal({"rt": "r"}))
        return made

    return client


@pytest.fixture
def readable(monkeypatch):
    """Sets the sessions each user can read, {user: {session: project}}, and their role in
    each project, by default owner of the projects they read. Returns the ID lists each lookup
    asked XNAT about."""
    asked: list[list[str]] = []

    def set_up(access: dict, roles: dict | None = None) -> list[list[str]]:
        async def listed(settings, token):
            held = (
                roles.get(token, {})
                if roles is not None
                else {p: "owner" for p in access.get(token, {}).values()}
            )
            return [{"id": p, "name": p, "role": r} for p, r in sorted(held.items())]

        async def types(settings, token):
            return ["xnat:ctSessionData"]

        async def lookup(viewer, ids):
            ids = search.session_ids(ids)
            asked.append(ids)
            mine = access.get(viewer.username, {})
            return [
                {
                    "id": i,
                    "label": f"{i}_CT",
                    "project": mine[i],
                    "subjectId": f"S{i}",
                    "subjectLabel": f"SUBJ_{i}",
                    "date": "2020-01-01",
                    "modality": "CT",
                    "accession": f"A{i}",
                    "type": "",
                    "inserted": "",
                    "xsiType": "xnat:ctSessionData",
                }
                for i in ids
                if i in mine
            ]

        monkeypatch.setattr(projects, "projects", listed)
        monkeypatch.setattr(search, "session_types", types)
        monkeypatch.setattr(search, "lookup", lookup)
        return asked

    return set_up
