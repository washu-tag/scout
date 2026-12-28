import asyncio

from data_explorer_app import sharing
from data_explorer_app.settings import Settings
from fakexnat import FakeXnat, install
from fakexnat import User as XnatUser

SETTINGS = Settings(client_secret="x" * 32)


def xnat(monkeypatch, hidden=False):
    users = {
        "alice": XnatUser(readable={"P1", "P2", "P3"}, roles={"P1": "Owners"}),
        "bob": XnatUser(readable={"P1"}, roles={"P1": "Members", "P2": "Members"}),
        "olga": XnatUser(readable={"P2"}, roles={"P2": "Owners"}),
        "dave": XnatUser(readable=set()),
    }
    fake = FakeXnat([], users)
    fake.people_hidden = hidden
    return install(monkeypatch, fake)


MINE = {
    "P1": {"id": "P1", "name": "Chest", "role": "owner", "access": "protected"},
    "P2": {"id": "P2", "name": "Brain", "role": "member", "access": "private"},
    "P3": {"id": "P3", "name": "Open", "role": "viewer", "access": "public"},
}


def missing(login, spans=("P1", "P2", "P3")):
    return asyncio.run(sharing.missing(SETTINGS, "alice", login, list(spans), MINE))


def test_lists_the_projects_whose_people_leave_someone_out(monkeypatch):
    xnat(monkeypatch)
    found, unchecked = missing("dave")
    assert found == [
        {"id": "P1", "name": "Chest", "canAdd": True, "owners": ["Alice"]},
        {"id": "P2", "name": "Brain", "canAdd": False, "owners": ["Olga"]},
    ]
    assert unchecked == 0
    assert missing("bob") == ([], 0)


def test_a_project_whose_people_xnat_hides_is_left_unchecked(monkeypatch):
    xnat(monkeypatch, hidden=True)
    assert missing("dave") == ([], 2)


def test_checks_at_most_a_bounded_number_of_projects(monkeypatch):
    fake = xnat(monkeypatch)
    many = [f"Q{n:03}" for n in range(sharing.MAX_PROJECTS + 5)]
    found, unchecked = missing("dave", many)
    assert len(found) == sharing.MAX_PROJECTS and unchecked == 5
    asked = [p for _, p, *_ in fake.calls if p.endswith("/users")]
    assert len(asked) == sharing.MAX_PROJECTS
