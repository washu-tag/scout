import asyncio
import base64
import json
import re
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

import httpx
import pytest
from psycopg_pool import PoolTimeout
from data_explorer_app import notices, xnat
from data_explorer_app.oidc import OidcClient
from data_explorer_app.settings import Settings
from fakexnat import FakeXnat, install
from fakexnat import User as XnatUser

LAUNCHPAD = "http://launchpad.scout-core.svc.cluster.local:3000"
SETTINGS = Settings(client_secret="x" * 32, notifications_url=LAUNCHPAD)
# P1's people in XNAT, by XNAT login.
PEOPLE = {
    "alice": "Owners",
    "jane_wustl.edu": "Owners",
    "erin": "Owners",
    "bob": "Members",
}
# Data Explorer's people directory: Scout usernames, whose XNAT logins the openid plugin makes.
# erin owns P1 but never opened Data Explorer.
DIRECTORY = ["alice", "jane@wustl.edu", "bob", "carol"]


class Directory:
    async def usernames(self, logins):
        return [u for u in DIRECTORY if xnat.login(u) in logins]


@pytest.fixture
def scout(monkeypatch):
    """Keycloak's token endpoint and the launchpad's notices API, keeping what each was sent."""
    seen = {"keycloak": [], "launchpad": [], "token": 200, "notice": 201}

    def keycloak(request):
        form = {k: v[0] for k, v in parse_qs(request.content.decode()).items()}
        seen["keycloak"].append((request.headers["authorization"], form))
        if seen["token"] != 200:
            return httpx.Response(seen["token"], json={"error": "unauthorized_client"})
        return httpx.Response(200, json={"access_token": "app", "expires_in": 300})

    def launchpad(request):
        seen["launchpad"].append(request)
        return httpx.Response(seen["notice"], json={"error": "missing_role"})

    def client(settings):
        return httpx.AsyncClient(
            base_url=settings.notifications_url,
            transport=httpx.MockTransport(launchpad),
        )

    monkeypatch.setattr(notices, "_client", client)
    seen["oidc"] = OidcClient(SETTINGS, None, httpx.MockTransport(keycloak))
    return seen


@pytest.fixture
def people(monkeypatch):
    """XNAT, where P1's people are PEOPLE and carol-for-xnat is the person asking."""
    users = {
        login: XnatUser(readable={"P1"}, roles={"P1": g}) for login, g in PEOPLE.items()
    }
    users["carol-for-xnat"] = XnatUser(readable=set())
    return install(monkeypatch, FakeXnat([], users))


def ask(scout, settings=SETTINGS, name="Carol Chen"):
    asyncio.run(
        notices.access_requested(
            settings,
            scout["oidc"],
            "carol-for-xnat",
            "P1",
            "carol",
            name,
            "collaborator",
            Directory(),
        )
    )


def test_a_request_tells_the_projects_owners_by_their_scout_usernames(scout, people):
    ask(scout)
    assert [(c[1], c[4]) for c in people.calls] == [
        ("/data/projects/P1/users", "carol-for-xnat")
    ]
    [(auth, form)] = scout["keycloak"]
    assert auth == "Basic " + base64.b64encode(b"data-explorer:" + b"x" * 32).decode()
    assert form == {
        "grant_type": "client_credentials",
        "scope": "launchpad-notifications",
    }
    [sent] = scout["launchpad"]
    assert (sent.method, str(sent.url)) == ("POST", LAUNCHPAD + "/api/notifications")
    assert sent.headers["authorization"] == "Bearer app"
    assert json.loads(sent.content) == {
        "recipients": {"users": ["alice", "jane@wustl.edu"]},
        "category": "access-request",
        "title": "Carol Chen asked to join P1",
        "detail": "Asked to be a collaborator. Approve or decline under People.",
        "link": "/p/P1/people",
        "collapseKey": notices.collapse_key("P1", "carol"),
    }


def test_an_answer_withdraws_the_notice_then_tells_the_person_who_asked(scout, people):
    ask(scout)
    asyncio.run(
        notices.access_answered(SETTINGS, scout["oidc"], "P1", "carol", "member")
    )
    assert len(scout["keycloak"]) == 1
    withdrawn, told = scout["launchpad"][1:]
    assert withdrawn.method == "DELETE"
    assert dict(withdrawn.url.params) == {
        "collapseKey": notices.collapse_key("P1", "carol")
    }
    assert told.method == "POST" and told.headers["authorization"] == "Bearer app"
    assert json.loads(told.content) == {
        "recipients": {"users": ["carol"]},
        "category": "access-decision",
        "title": "You can now open P1",
        "detail": "You were added as a member.",
        "link": "/p/P1",
        "collapseKey": notices.collapse_key("P1", "carol", "answer"),
    }


def test_a_declined_request_says_so_without_naming_who_declined(scout):
    asyncio.run(notices.access_answered(SETTINGS, scout["oidc"], "P1", "carol", None))
    told = json.loads(scout["launchpad"][1].content)
    assert told["recipients"] == {"users": ["carol"]}
    assert told["title"] == "Your request to join P1 was declined"
    assert "detail" not in told
    assert told["collapseKey"] != notices.collapse_key("P1", "carol")


def test_someone_an_owner_adds_is_told_by_their_scout_username(scout):
    for login in ("jane_wustl.edu", "erin"):
        asyncio.run(
            notices.added(SETTINGS, scout["oidc"], "P1", login, "member", Directory())
        )
    [told] = scout["launchpad"]
    assert json.loads(told.content) == {
        "recipients": {"users": ["jane@wustl.edu"]},
        "category": "access-decision",
        "title": "You can now open P1",
        "detail": "You were added as a member.",
        "link": "/p/P1",
        "collapseKey": notices.collapse_key("P1", "jane@wustl.edu", "answer"),
    }


def test_nobody_is_told_while_the_people_directory_is_down(scout, people, caplog):
    class Down:
        async def usernames(self, logins):
            raise PoolTimeout("no connection")

    asyncio.run(
        notices.access_requested(
            SETTINGS,
            scout["oidc"],
            "carol-for-xnat",
            "P1",
            "carol",
            "Carol Chen",
            "collaborator",
            Down(),
        )
    )
    asyncio.run(notices.added(SETTINGS, scout["oidc"], "P1", "bob", "member", Down()))
    assert scout["keycloak"] == scout["launchpad"] == []
    assert caplog.text.count("Could not look up whom to tell about P1") == 2


def test_nobody_is_told_where_xnat_hides_a_projects_people(scout, people, caplog):
    people.people_hidden = True
    ask(scout)
    assert scout["keycloak"] == scout["launchpad"] == []
    assert "Could not read the owners of P1" in caplog.text


def test_notices_are_off_unless_the_launchpad_is_set(scout, people):
    off = Settings(client_secret="x" * 32)
    ask(scout, settings=off)
    asyncio.run(notices.access_answered(off, scout["oidc"], "P1", "carol", "member"))
    asyncio.run(notices.added(off, scout["oidc"], "P1", "bob", "member", Directory()))
    assert scout["keycloak"] == scout["launchpad"] == []
    assert people.calls == []


def test_a_refused_notice_or_token_is_logged_and_the_request_stands(
    scout, people, caplog
):
    scout["notice"] = 403
    ask(scout)
    assert "The launchpad refused a notice: 403" in caplog.text
    scout["token"] = 400
    asyncio.run(
        notices.access_answered(
            SETTINGS,
            OidcClient(SETTINGS, None, scout["oidc"].transport),
            "P1",
            "carol",
            None,
        )
    )
    assert len(scout["launchpad"]) == 1
    assert "Could not send a launchpad notice: HTTPException" in caplog.text


def test_long_names_and_any_username_fit_the_launchpads_limits(scout, people):
    ask(scout, name="N" * 200)
    title = json.loads(scout["launchpad"][0].content)["title"]
    assert len(title) <= 120 and title.endswith(" asked to join P1")
    keys = {notices.collapse_key("P" * 128, u) for u in ("élodie", "elodie")}
    assert len(keys) == 2
    assert all(re.fullmatch(r"[\x21-\x7e]{1,200}", k) for k in keys)


def test_every_notice_fits_the_senders_launchpad_registration(scout, people):
    sender = (
        Path(__file__).parents[2] / "helm/data-explorer/templates/launchpad.yaml"
    ).read_text()
    categories = re.search(r"^\s*categories: \[(.*)\]$", sender, re.M)[1].split(", ")
    prefixes = re.search(r"^\s*pathPrefixes: \[(.*)\]$", sender, re.M)[1].split(", ")
    ask(scout)
    asyncio.run(notices.access_answered(SETTINGS, scout["oidc"], "P1", "carol", None))
    asyncio.run(
        notices.added(SETTINGS, scout["oidc"], "P1", "bob", "member", Directory())
    )
    asyncio.run(worklist_notices(scout))
    sent = [json.loads(r.content) for r in scout["launchpad"] if r.method == "POST"]
    assert {n["category"] for n in sent} == {
        notices.CATEGORY,
        notices.DECISION,
        notices.SHARED,
        notices.ASSIGNED,
        notices.COMPLETE,
    }
    for notice in sent:
        assert notice["category"] in categories
        path = urlsplit(notice["link"]).path
        assert any(
            path == p.rstrip("/") or path.startswith(p.rstrip("/") + "/")
            for p in prefixes
        ), notice["link"]


WID = "0b4e8f2a-3c1d-4e5f-8a9b-0c1d2e3f4a5b"


async def worklist_notices(scout, name="Chest CTs", wid=WID):
    oidc = scout["oidc"]
    await notices.worklist_shared(
        SETTINGS, oidc, wid, name, "bob", "reader", "Alice Adams"
    )
    await notices.worklist_assigned(
        SETTINGS, oidc, wid, name, {"bob": 3, "carol": 0}, "Alice Adams"
    )
    await notices.worklist_complete(SETTINGS, oidc, wid, name, ["dana", "alice"], 3, 1)


def test_worklist_notices_name_the_worklist_and_count_its_sessions(scout):
    asyncio.run(worklist_notices(scout, wid=WID.upper()))
    calls = [
        (r.method, json.loads(r.content) if r.content else dict(r.url.params))
        for r in scout["launchpad"]
    ]
    key = notices.collapse_key

    def complete(who):
        return {
            "recipients": {"users": [who]},
            "category": "worklist-complete",
            "title": "Worklist complete: Chest CTs",
            "detail": "3 done, 1 skipped.",
            "link": f"/w/{WID}",
            "collapseKey": key(WID, who, "complete"),
        }

    assert calls == [
        (
            "POST",
            {
                "recipients": {"users": ["bob"]},
                "category": "worklist-shared",
                "title": "Worklist shared with you: Chest CTs",
                "detail": "Role: reader. Shared by Alice Adams.",
                "link": f"/w/{WID}",
                "collapseKey": key(WID, "bob", "shared"),
            },
        ),
        (
            "POST",
            {
                "recipients": {"users": ["bob"]},
                "category": "worklist-assigned",
                "title": "Sessions assigned to you: Chest CTs",
                "detail": "3 to do. Assigned by Alice Adams.",
                "link": f"/w/{WID}",
                "collapseKey": key(WID, "bob", "assigned"),
            },
        ),
        ("DELETE", {"collapseKey": key(WID, "carol", "assigned")}),
        ("POST", complete("alice")),
        ("POST", complete("dana")),
    ]


def test_a_long_worklist_name_fits_the_launchpads_limits(scout):
    asyncio.run(worklist_notices(scout, name="N" * 200))
    titles = [json.loads(r.content)["title"] for r in scout["launchpad"] if r.content]
    assert titles and all(len(t) <= 120 for t in titles)


def test_leaving_or_deleting_a_worklist_withdraws_what_its_people_were_told(scout):
    oidc = scout["oidc"]
    asyncio.run(notices.worklist_left(SETTINGS, oidc, WID, "bob"))
    asyncio.run(notices.worklist_incomplete(SETTINGS, oidc, WID, ["dana", "alice"]))
    asyncio.run(notices.worklist_deleted(SETTINGS, oidc, WID, ["alice"]))
    key = notices.collapse_key
    assert [(r.method, r.url.params["collapseKey"]) for r in scout["launchpad"]] == [
        ("DELETE", key(WID, "bob", "shared")),
        ("DELETE", key(WID, "bob", "assigned")),
        ("DELETE", key(WID, "bob", "complete")),
        ("DELETE", key(WID, "alice", "complete")),
        ("DELETE", key(WID, "dana", "complete")),
        ("DELETE", key(WID, "alice", "shared")),
        ("DELETE", key(WID, "alice", "assigned")),
        ("DELETE", key(WID, "alice", "complete")),
    ]


def test_worklist_notices_are_off_unless_the_launchpad_is_set(scout):
    off = Settings(client_secret="x" * 32)
    oidc = scout["oidc"]
    asyncio.run(notices.worklist_shared(off, oidc, WID, "W", "bob", "reader", "A"))
    asyncio.run(notices.worklist_assigned(off, oidc, WID, "W", {"bob": 1}, "A"))
    asyncio.run(notices.worklist_complete(off, oidc, WID, "W", ["alice"], 1, 0))
    asyncio.run(notices.worklist_incomplete(off, oidc, WID, ["alice"]))
    asyncio.run(notices.worklist_deleted(off, oidc, WID, ["bob"]))
    assert scout["launchpad"] == []
