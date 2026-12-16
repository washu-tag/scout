"""An XNAT for tests, behind httpx.MockTransport: XML searches (xdat:bundle) evaluated over
in-memory sessions as XNAT 1.10 answers them (saved searches, pages, facets, a 500 for a
dropped search or an unknown column), the REST listings the backend reads, a project's people,
scans, files and download catalogs, Container Service and the batch launch plugin. Each
request's bearer token names the user, as the openid plugin maps it to an XNAT login; a token
for no account is answered 401, and what the user's role in a project doesn't allow, 403."""

import json
import re
import xml.etree.ElementTree as ET
from dataclasses import dataclass, field
from datetime import date, timedelta
from urllib.parse import parse_qs

import httpx

NS = {"xdat": "http://nrg.wustl.edu/security"}
GROUP_ROLES = {"Owners": "owner", "Members": "member", "Collaborators": "collaborator"}
ROLE_GROUPS = {role: group for group, role in GROUP_ROLES.items()}
SUBJECT = "xnat:subjectData"
PROJECT = "xnat:projectData"
# A session's scan fields in a search, by the key of a scan in FakeXnat.scans: XNAT gives one row
# per scan when a search names them.
SCAN_FIELDS = {"ID": "ID", "type": "type", "series_description": "series_description"}
# The properties of a workflow in the batch launch plugin's listing, which its filters name.
LISTED_FIELDS = {
    "wfid",
    "id",
    "externalId",
    "status",
    "details",
    "comments",
    "pipelineName",
    "justification",
    "launchTime",
    "createUser",
    "jobId",
}
IDENT = {
    "xnat:mrSessionData": "MR_PROJECT_IDENTIFIER",
    "xnat:ctSessionData": "XNAT_CTSESSIONDATA_PROJECT_IDENTIFIER",
    "xnat:petSessionData": "XNAT_PETSESSIONDATA_PROJECT_IDENTIFIER",
}


@dataclass
class Session:
    id: str
    xsi: str
    project: str
    label: str
    subject: str
    subject_label: str
    date: str = ""
    modality: str = ""
    accession: str = ""
    type: str = ""
    inserted: str = "2026-01-01 00:00:00.0"
    shares: dict[str, str] = field(default_factory=dict)
    subject_shares: dict[str, str] = field(default_factory=dict)
    scans: list[str] = field(default_factory=list)


@dataclass
class User:
    readable: set[str]
    projects: list[dict] = field(default_factory=list)
    roles: dict[str, str] = field(default_factory=dict)
    groups: list[str] = field(default_factory=list)
    types: list[str] = field(
        default_factory=lambda: ["xnat:mrSessionData", "xnat:ctSessionData"]
    )


def like(pattern: str, value: str) -> bool:
    out = ""
    for ch in pattern.lower():
        out += ".*" if ch == "%" else "." if ch == "_" else re.escape(ch)
    return re.fullmatch(out, (value or "").lower(), re.S) is not None


def rest_like(value: str, field: str) -> bool:
    """A REST listing's filter: with a wildcard it matches anywhere in the field."""
    pattern = value.replace("*", "%")
    return like(f"%{pattern}%" if "%" in pattern else pattern, field)


def login_of(token: str) -> str:
    """The XNAT login of a Scout username, as the openid plugin makes it."""
    return re.sub(r"[^a-zA-Z0-9\-_'.]", "_", token)


class FakeXnat:
    def __init__(self, sessions: list[Session], users: dict[str, User], counts=None):
        self.sessions = {s.id: s for s in sessions}
        self.users = users
        self.counts = counts or {}
        self.saved: dict[str, dict] = {}
        # The saved search each user's search ID last made.
        self.by_bundle: dict[tuple[str, str], str] = {}
        # Types XNAT can't search, as when a display document lacks a field asked for.
        self.broken: set[str] = set()
        # How many site-wide listings answer 404 first, as XNAT does right after a restart.
        self.cold_misses = 0
        # (method, path, params, body, XNAT login) of every request.
        self.calls: list[tuple[str, str, dict, str, str]] = []
        self.posts: list[str] = []
        self.n = 0
        # Each session's scans, as XNAT lists them.
        self.scans: dict[str, list[dict]] = {}
        # Files by path, /data/experiments/{id}/.../resources/{label}/files/{name}.
        self.files: dict[str, bytes] = {}
        # Whether the site restricts a project's people to administrators.
        self.people_hidden = False
        # Whether /data/experiments fails.
        self.listing_down = False
        self.catalogs: dict[str, tuple[str, dict]] = {}
        # Container Service: each project's runs, each run's successive logSince answers by
        # (run, file), the commands available, each command, each wrapper's bulk launcher
        # description, each (project, wrapper)'s configuration, the targets a bulk launch
        # fails, with why, and how many bulk launches there have been.
        self.containers: dict[str, list[dict]] = {}
        self.logs: dict[tuple[str, str], list[dict]] = {}
        # An available command may carry, for the fake alone, the projects (`_projects`) and
        # XNAT types (`_types`) it is offered for; without them it is offered everywhere.
        self.available: list[dict] = []
        self.commands: dict[str, dict] = {}
        # Wrappers XNAT has off site-wide.
        self.site_off: set[int] = set()
        self.launch_ui: dict[str, dict] = {}
        self.configs: dict[tuple[str, str], dict] = {}
        self.refused_targets: dict[str, str] = {}
        self.bulk_launches = 0
        # Container Service's workflows as the batch launch plugin lists them, with the
        # launcher's login as `login` and the bulk launch ID as `jobID`; whether the plugin is
        # there; and whether its listing fails, and with what text if one is given.
        self.workflows: list[dict] = []
        self.plugin = True
        # Whether the plugin's listing has each workflow's launch ID (jobId), as since 2026-12.
        self.job_ids = True
        self.workflows_down = False
        # Projects whose Container Service answers fail, and whether commands' do.
        self.down_projects: set[str] = set()
        self.commands_down = False

    # Requests.

    def handle(self, request: httpx.Request) -> httpx.Response:
        user = login_of(request.headers["authorization"].removeprefix("Bearer "))
        params = {k: v[-1] for k, v in parse_qs(request.url.query.decode()).items()}
        path = request.url.path
        body = request.content.decode() if request.content else ""
        self.calls.append((request.method, path, params, body, user))
        if user not in self.users:
            return httpx.Response(401, text="<html>Login required</html>")
        if found := self.more(user, request.method, path, params, body):
            return found
        if request.method == "POST" and path == "/data/search":
            self.posts.append(body)
            return self.search(user, body, params)
        m = re.fullmatch(r"/data/search/([^/]+)(?:/([^/]+))?", path)
        if m:
            return self.read(user, m[1], m[2], params)
        if path == "/xapi/access/displays/browseable":
            return self.json(
                [{"elementName": SUBJECT, "imageSession": False}]
                + [
                    {"elementName": t, "imageSession": True}
                    for t in self.users[user].types
                ]
            )
        if path == "/xapi/access/projects":
            return self.json([{"group_id": g} for g in self.users[user].groups])
        if path == "/data/projects":
            return self.projects(user, params)
        m = re.fullmatch(r"/data/projects/([^/]+)/subjects/([^/]+)/experiments", path)
        if m:
            return self.subject_experiments(user, m[1], m[2], params)
        if path in ("/data/experiments", "/data/subjects") and self.cold_misses:
            self.cold_misses -= 1
            return httpx.Response(404, text="<html>Status page</html>")
        if path == "/data/experiments" and self.listing_down:
            return httpx.Response(500, text="<html>Status page</html>")
        if path == "/data/experiments":
            return self.experiments(user, params)
        if path == "/data/subjects":
            return self.subjects(user, params)
        return httpx.Response(404, text="not here")

    def more(self, user, method, path, params, body) -> httpx.Response | None:
        """A project's people, scans, files, downloads, Container Service and workflows."""
        m = re.fullmatch(r"/data/projects/([^/]+)/users(?:/([^/]+)/([^/]+))?", path)
        if m and m[2]:
            return self.change_member(user, method, m[1], m[2], m[3])
        if m:
            return self.people(m[1])
        m = re.fullmatch(r"/data/experiments/([^/]+)/scans(?:/([^/]+))?", path)
        if m:
            return self.scan(user, method, m[1], m[2], params)
        m = re.fullmatch(r"/data/experiments/([^/]+)/.*/files(/.+)?", path)
        if m:
            return self.file(user, m[1], path, m[2], params)
        if path == "/xapi/archive/downloadwithsize":
            return self.catalog(user, json.loads(body))
        m = re.fullmatch(r"/xapi/archive/download/([^/]+)/zip", path)
        if m:
            return self.zipped(user, m[1])
        if path == "/xapi/workflows" and method == "POST":
            return self.listed(user, json.loads(body))
        if path.startswith("/xapi/") and "/access/" not in path:
            return self.container_service(user, method, path, params, body)
        return None

    @staticmethod
    def json(body) -> httpx.Response:
        return httpx.Response(200, json=body)

    @staticmethod
    def refused(status: int = 403) -> httpx.Response:
        return httpx.Response(status, text="<html>Access denied</html>")

    # Roles.

    def role(self, user: str, project: str) -> str | None:
        return GROUP_ROLES.get(self.users[user].roles.get(project, ""))

    def reads(self, user: str, project: str) -> bool:
        u = self.users[user]
        return bool(
            project in u.readable
            or "ALL_DATA_ACCESS" in u.groups
            or self.role(user, project)
        )

    def held(self, project: str) -> dict[str, set[str]]:
        """Each login's roles in a project, as its people listing shows them."""
        return {
            login: {role} for login in self.users if (role := self.role(login, project))
        }

    def give(self, login: str, project: str, role: str | None) -> None:
        """Puts a login in a project's group for `role`, or out of the project for None."""
        self.users.setdefault(login, User(readable=set()))
        if role:
            self.users[login].roles[project] = ROLE_GROUPS[role]
        else:
            self.users[login].roles.pop(project, None)

    # A project's people.

    def people(self, project: str) -> httpx.Response:
        if self.people_hidden:
            return self.refused()
        return self.result(
            [
                {
                    "login": login,
                    "GROUP_ID": f"{project}_{role}",
                    "displayname": ROLE_GROUPS[role],
                    "firstname": login.title(),
                    "lastname": "",
                    "email": f"{login}@example.test",
                }
                for login, roles in self.held(project).items()
                for role in roles
            ]
        )

    def change_member(self, user, method, project, group, login) -> httpx.Response:
        role = group.removeprefix(f"{project}_")
        if self.role(user, project) != "owner" or role not in ROLE_GROUPS:
            return self.refused()
        if login not in self.users:
            return httpx.Response(404, text="no such user")
        if method == "PUT":
            self.give(login, project, role)
        elif self.role(login, project) == role:
            self.give(login, project, None)
        return httpx.Response(200)

    # Scans and files.

    def session_of(self, user: str, sid: str) -> Session | httpx.Response:
        s = self.sessions.get(sid)
        if s is None:
            return httpx.Response(404, text="Unable to find experiment")
        return s if self.visible(user, s) else self.refused()

    def scan(self, user, method, sid, scan_id, params) -> httpx.Response:
        s = self.session_of(user, sid)
        if isinstance(s, httpx.Response):
            return s
        rows = self.scans.get(sid, [])
        if method == "GET" and scan_id is None:
            return self.result(rows)
        row = next((r for r in rows if r.get("ID") == scan_id), None)
        if method != "PUT" or row is None:
            return httpx.Response(404, text="not here")
        if self.role(user, s.project) not in ("owner", "member"):
            return self.refused()
        row.update((k.rsplit("/", 1)[1], v) for k, v in params.items() if "/" in k)
        return httpx.Response(200)

    def file(self, user, sid, path, name, params) -> httpx.Response:
        s = self.session_of(user, sid)
        if isinstance(s, httpx.Response):
            return s
        if name:
            if path not in self.files:
                return httpx.Response(404, text="not here")
            return httpx.Response(
                200,
                content=self.files[path],
                headers={"content-type": "application/octet-stream"},
            )
        held = {p: b for p, b in self.files.items() if p.startswith(path + "/")}
        if params.get("format") == "zip":
            return httpx.Response(
                200,
                content=b"PK" + "\n".join(held).encode(),
                headers={"content-type": "application/zip"},
            )
        return self.result(
            [
                {"Name": p.rsplit("/", 1)[1], "Size": str(len(b)), "URI": p}
                for p, b in held.items()
            ]
        )

    # Download catalogs.

    def catalog(self, user, body) -> httpx.Response:
        if not all(self.reads(user, p) for p in body.get("projectIds") or ["?"]):
            return httpx.Response(500, text="<html>Status page</html>")
        ids = [s.rsplit(":", 1)[-1] for s in body.get("sessions") or []]
        size = sum(
            len(b)
            for p, b in self.files.items()
            if any(p.startswith(f"/data/experiments/{i}/") for i in ids)
        )
        name = f"{user}-{len(self.catalogs) + 1}"
        self.catalogs[name] = (user, body)
        return self.json({"id": name, "size": str(size)})

    def zipped(self, user, name) -> httpx.Response:
        if self.catalogs.get(name, ("",))[0] != user:
            return httpx.Response(404, text="not here")
        return httpx.Response(
            200,
            content=b"PK" + name.encode(),
            headers={"content-type": "application/zip"},
        )

    # Container Service and the batch launch plugin.

    def run(self, run_id: str) -> tuple[str, dict] | None:
        return next(
            (
                (project, c)
                for project, runs in self.containers.items()
                for c in runs
                if str(c.get("id")) == run_id
            ),
            None,
        )

    def offered(self, project: str | None, xsi_type: str | None) -> list[dict]:
        """The available commands for a type, in a project or site-wide, as XNAT lists them."""
        return [
            {k: v for k, v in c.items() if not k.startswith("_")}
            for c in self.available
            if (project is None or project in c.get("_projects", {project}))
            and xsi_type in c.get("_types", [xsi_type])
        ]

    def offer(
        self,
        wrapper_id: int,
        name: str,
        root: str = "session",
        contexts=("xnat:imageSessionData",),
        inputs=(),
        projects=None,
        label: str | None = None,
    ) -> None:
        """Installs a command of one wrapper, offered for its types in these projects (every one
        when None), with these text inputs."""
        command_id = 100 + wrapper_id
        self.available.append(
            {
                "wrapper-id": wrapper_id,
                "command-id": command_id,
                "wrapper-name": name,
                "wrapper-label": label,
                "command-name": name,
                "image-name": "busybox:latest",
                "root-element-name": root,
                "enabled": False,
                "_types": list(contexts),
                **({"_projects": set(projects)} if projects is not None else {}),
            }
        )
        self.commands[str(command_id)] = {
            "id": command_id,
            "name": name,
            "xnat": [
                {
                    "id": wrapper_id,
                    "name": name,
                    "label": label,
                    "contexts": list(contexts),
                }
            ],
        }
        self.launch_ui[str(wrapper_id)] = {
            "input-config": [
                {"name": root, "input-type": "derived", "user-settable": True}
            ]
            + [
                {"name": i, "input-type": "text", "user-settable": True} for i in inputs
            ],
            "input-values": [],
        }

    def sees_run(self, user: str, project: str, c: dict) -> bool:
        """Container Service shows a run in full to its launcher and the project's owners."""
        return c.get("user-id") in (None, user) or self.role(user, project) == "owner"

    def container_service(self, user, method, path, params, body) -> httpx.Response:
        m = re.fullmatch(r"/xapi/projects/([^/]+)/(.+)", path)
        if m:
            return self.in_project(user, method, m[1], m[2], params, body)
        m = re.fullmatch(r"/xapi/containers/([^/]+)(?:/logSince/([^/]+))?", path)
        if m and (found := self.run(m[1])):
            project, c = found
            if self.sees_run(user, project, c):
                if m[2]:
                    return self.json(self.logs[(m[1], m[2])].pop(0))
                return self.json(c)
            if m[2]:
                return self.refused()
            return self.json(
                {
                    **{k: c[k] for k in ("id", "status", "status-time", "user-id")},
                    "command-line": "[REDACTED]",
                    "env": {},
                    "inputs": [],
                    "outputs": [],
                    "history": [],
                }
            )
        if path == "/xapi/commands":
            return self.json(list(self.commands.values()))
        if path == "/xapi/commands/available/site":
            return self.json(
                [
                    {**c, "enabled": c["wrapper-id"] not in self.site_off}
                    for c in self.offered(None, params.get("xsiType"))
                ]
            )
        m = re.fullmatch(r"/xapi/commands/([^/]+)", path)
        if m and self.commands_down:
            return httpx.Response(502, text="<html>Bad gateway</html>")
        if m and m[1] in self.commands:
            return self.json(self.commands[m[1]])
        return httpx.Response(404, text="not here")

    def in_project(self, user, method, project, rest, params, body) -> httpx.Response:
        if project in self.down_projects:
            return httpx.Response(502, text="<html>Bad gateway</html>")
        if not self.reads(user, project):
            return self.refused()
        if rest == "containers":
            return self.json(
                [
                    c
                    for c in self.containers.get(project, [])
                    if self.sees_run(user, project, c)
                ]
            )
        m = re.fullmatch(r"containers/([^/]+)/kill", rest)
        if m:
            found = self.run(m[1])
            if not found or found[0] != project:
                return httpx.Response(404, text="not here")
            if not self.sees_run(user, project, found[1]):
                return httpx.Response(
                    401, text="User cannot terminate this container or service"
                )
            found[1]["status"] = "Failed (Killed)"
            return httpx.Response(200)
        if rest == "commands/available":
            return self.json(self.offered(project, params.get("xsiType")))
        m = re.fullmatch(
            r"wrappers/([^/]+)/(bulklaunch|config|root/([^/]+)/bulklaunch)", rest
        )
        if not m:
            return httpx.Response(404, text="not here")
        wrapper, what, root = m[1], m[2], m[3]
        if what == "bulklaunch" and wrapper in self.launch_ui:
            return self.json(self.launch_ui[wrapper])
        if what == "config":
            if self.role(user, project) != "owner":
                return self.refused()
            if method == "POST":
                self.configs[(project, wrapper)] = json.loads(body)
                return httpx.Response(200)
            if (project, wrapper) in self.configs:
                return self.json(self.configs[(project, wrapper)])
            return httpx.Response(404, text="not here")
        if not root:
            return httpx.Response(404, text="not here")
        sent = json.loads(body)
        targets = json.loads(sent.pop(root))
        self.bulk_launches += 1
        # Container Service makes each run's workflow after it answers, so a success names none.
        return self.json(
            {
                "bulk-launch-id": f"bulk-{self.bulk_launches}",
                "pipeline-name": f"wrapper-{wrapper}",
                "successes": [
                    {
                        "status": "success",
                        "workflow-id": "To be assigned",
                        "params": {**sent, root: t},
                    }
                    for t in targets
                    if t not in self.refused_targets
                ],
                "failures": [
                    {
                        "status": "failure",
                        "message": self.refused_targets[t],
                        "params": {**sent, root: t},
                    }
                    for t in targets
                    if t in self.refused_targets
                ],
            }
        )

    def listed(self, user, body) -> httpx.Response:
        """The batch launch plugin's page of the workflows of the last `days` days the user may
        see whose fields hold its filters' text, newest first."""
        if not self.plugin:
            return httpx.Response(404, text="not here")
        if self.workflows_down:
            down = self.workflows_down
            return httpx.Response(
                500, text=down if isinstance(down, str) else "<html>Status page</html>"
            )
        known = LISTED_FIELDS if self.job_ids else LISTED_FIELDS - {"jobId"}
        for name in body.get("filters", {}):
            if name not in known:
                return httpx.Response(500, text=f"No column corresponding to {name}")
        since = (date.today() - timedelta(days=body["days"])).isoformat()
        rows = [
            {
                **{k: v for k, v in w.items() if k not in ("login", "jobID")},
                "createUser": w.get("login", ""),
                **({"jobId": w["jobID"]} if w.get("jobID") and self.job_ids else {}),
            }
            for w in sorted(self.workflows, key=lambda w: -int(w["wfid"]))
            if self.reads(user, str(w.get("externalId")))
            and str(w.get("launchTime") or since) >= since
        ]
        rows = [
            w
            for w in rows
            if all(
                like(f"%{f['like']}%", str(w.get(name) or ""))
                for name, f in body.get("filters", {}).items()
            )
        ]
        size = body["size"]
        return self.json(rows[(body["page"] - 1) * size : body["page"] * size])

    def result(self, rows, **extra) -> httpx.Response:
        return self.json({"ResultSet": {"Result": rows, **extra}})

    # Visibility.

    def visible(self, user: str, s: Session) -> bool:
        u = self.users[user]
        if "ALL_DATA_ACCESS" in u.groups:
            return True
        return s.project in u.readable or bool(set(s.shares) & u.readable)

    def visible_subjects(self, user: str) -> dict[str, dict]:
        out = {}
        for s in self.sessions.values():
            if self.visible(user, s):
                out[s.subject] = {
                    "id": s.subject,
                    "label": s.subject_label,
                    "project": s.project,
                    "shares": s.subject_shares,
                }
        return out

    # XML searches.

    def search(self, user: str, body: str, params: dict) -> httpx.Response:
        tree = ET.fromstring(body)
        bundle_id = tree.get("ID") or ""
        earlier = self.saved.get(self.by_bundle.get((user, bundle_id), ""))
        if earlier and params.get("refresh") != "true":
            # XNAT answers with the user's earlier view of the same search ID.
            rows, limit = earlier["rows"], int(params.get("limit") or 0)
            if params.get("cache") != "true":
                rows = [{k: v for k, v in r.items() if k != "key"} for r in rows]
                return self.result(rows, Columns=earlier["columns"])
            return self.result(
                rows[:limit] if limit else [],
                Columns=earlier["columns"],
                ID=self.by_bundle[(user, bundle_id)],
                totalRecords=str(len(rows)),
            )
        root = tree.find("xdat:root_element_name", NS).text
        if root in self.broken:
            return httpx.Response(500, text="<html>Status page</html>")
        fields = [
            (
                f.find("xdat:field_ID", NS).text,
                f.find("xdat:header", NS).text,
            )
            for f in tree.findall("xdat:search_field", NS)
        ]
        where = tree.find("xdat:search_where", NS)
        if root == PROJECT:
            listed = {p["id"] for p in self.users[user].projects}
            items = [{"id": p, **c} for p, c in self.counts.items() if p in listed]
        elif root == SUBJECT:
            items = list(self.visible_subjects(user).values())
        elif root in self.users[user].types:
            items = [s for s in self.sessions.values() if s.xsi == root]
            items = [s for s in items if self.visible(user, s)]
        else:
            return httpx.Response(500, text="no such element")
        try:
            keys = {h: self.key(root, f) for f, h in fields}
            items = [
                i
                for i in items
                if where is None
                or any(
                    self.where(root, where, i, scan)
                    for scan in getattr(i, "scans", None) or [None]
                )
            ]
            per_scan = any("/scans/scan/" in f for f, _ in fields)
            rows = [
                {
                    "key": self.item_id(i),
                    **{
                        self.key(root, f): (
                            str(scan.get(SCAN_FIELDS[f.rsplit("/", 1)[1]], "") or "")
                            if "/scans/scan/" in f
                            else self.value(root, f, i)
                        )
                        for f, _ in fields
                    },
                }
                for i in items
                for scan in (self.scans.get(i.id, []) if per_scan else [{}])
            ]
        except KeyError:
            return httpx.Response(500, text="unknown field")
        columns = [{"key": k, "header": h} for h, k in keys.items()]
        if params.get("cache") != "true":
            uncached = [{k: v for k, v in r.items() if k != "key"} for r in rows]
            return self.result(uncached, Columns=columns, totalRecords=str(len(rows)))
        self.n += 1
        sid = f"_{bundle_id}_{user}_{self.n}"
        self.saved[sid] = {
            "user": user,
            "rows": rows,
            "keys": set(keys.values()),
            "columns": columns,
        }
        self.by_bundle[(user, bundle_id)] = sid
        limit = int(params.get("limit") or 0)
        return self.result(
            rows[:limit] if limit else [],
            Columns=columns,
            ID=sid,
            totalRecords=str(len(rows)),
        )

    def read(self, user, sid, column, params) -> httpx.Response:
        found = self.saved.get(sid)
        if found is None:
            return httpx.Response(500, text="<html>gone</html>")
        if found["user"] != user:
            return httpx.Response(200, text="")
        rows = found["rows"]
        if column:
            if column not in found["keys"]:
                return httpx.Response(500, text="<html>no column</html>")
            counts: dict[str, int] = {}
            for r in rows:
                counts[r[column]] = counts.get(r[column], 0) + 1
            return self.result(
                [{"values": v, "count": str(n)} for v, n in sorted(counts.items())]
            )
        sort = params.get("sortBy")
        if sort:
            if sort not in found["keys"]:
                return httpx.Response(500, text="<html>no column</html>")
            desc = params.get("sortOrder", "ASC") == "DESC"
            rows = sorted(rows, key=lambda r: r["key"])
            empty = [r for r in rows if not r[sort]]
            full = sorted(
                (r for r in rows if r[sort]), key=lambda r: r[sort], reverse=desc
            )
            rows = empty + full if desc else full + empty
        offset, limit = int(params.get("offset") or 0), int(
            params.get("limit") or len(rows)
        )
        return self.result(rows[offset : offset + limit], ID=sid)

    @staticmethod
    def key(root: str, f: str) -> str:
        return re.sub(r"[^a-z0-9]+", "_", f"{root}_{f}".lower()).strip("_")

    @staticmethod
    def item_id(i) -> str:
        return i.id if isinstance(i, Session) else i["id"]

    def value(self, root: str, f: str, i) -> str:
        if root == PROJECT:
            return str({"ID": i["id"]}.get(f, i.get(f, "")))
        if root == SUBJECT:
            if f.startswith("SUB_PROJECT_IDENTIFIER="):
                p = f.split("=", 1)[1]
                return i["label"] if i["project"] == p else i["shares"].get(p, "")
            return {
                f"{SUBJECT}/ID": i["id"],
                f"{SUBJECT}/label": i["label"],
                "INSERT_DATE": "2026-01-01 00:00:00.0",
                "PROJECT": i["project"],
            }[f]
        s = i
        if "=" in f:
            name, p = f.split("=", 1)
            if name == "SUB_PROJECT_IDENTIFIER":
                return (
                    s.subject_label if s.project == p else s.subject_shares.get(p, "")
                )
            if name != IDENT.get(root):
                raise KeyError(f)
            return s.label if s.project == p else s.shares.get(p, "")
        return {
            f"{root}/ID": s.id,
            f"{root}/label": s.label,
            "DATE": s.date,
            f"{root}/subject_ID": s.subject,
            f"{SUBJECT}/label": s.subject_label,
            f"{root}/modality": s.modality,
            f"{root}/dcmAccessionNumber": s.accession,
            f"{root}/session_type": s.type,
            "INSERT_DATE": s.inserted,
            "PROJECT": s.project,
        }[f]

    def where(self, root: str, node, item, scan: str | None) -> bool:
        """On one row of XNAT's join, a session with one of its scans: XNAT joins a session's
        scans once per search, so every scan-type criterion tests that one scan."""
        method = node.get("method")
        results = []
        for child in node:
            tag = child.tag.split("}")[1]
            if tag == "child_set":
                results.append(self.where(root, child, item, scan))
                continue
            path = child.find("xdat:schema_field", NS).text
            op = child.find("xdat:comparison_type", NS).text
            value = child.find("xdat:value", NS).text or ""
            if op == "IN":
                raise AssertionError("the backend must never use IN")
            if path == f"{root}/scans/scan/type":
                assert op == "LIKE", op
                results.append(scan is not None and like(value, scan))
                continue
            results.append(self.test(root, path, op, value, item))
        return all(results) if method == "AND" else any(results)

    def test(self, root, path, op, value, item) -> bool:
        if root == SUBJECT:
            got = {
                f"{SUBJECT}/project": [item["project"]],
                f"{SUBJECT}/sharing/share/project": list(item["shares"]),
                f"{SUBJECT}/label": [item["label"]],
                f"{SUBJECT}/sharing/share/label": list(item["shares"].values()),
                f"{SUBJECT}/ID": [item["id"]],
            }[path]
        else:
            s = item
            got = {
                f"{root}/project": [s.project],
                f"{root}/sharing/share/project": list(s.shares),
                f"{root}/label": [s.label],
                f"{root}/sharing/share/label": list(s.shares.values()),
                f"{SUBJECT}/label": [s.subject_label],
                f"{SUBJECT}/sharing/share/label": list(s.subject_shares.values()),
                f"{root}/dcmAccessionNumber": [s.accession],
                f"{root}/modality": [s.modality],
                f"{root}/date": [s.date],
                f"{root}.INSERT_DATE": [s.inserted[:10]],
                f"{root}/ID": [s.id],
                f"{root}/subject_ID": [s.subject],
            }[path]
        if op == "=":
            return value in got
        if op == "!=":
            return value not in got
        if op == "LIKE":
            return any(like(value, g) for g in got)
        if op == "IS NULL":
            return all(not g for g in got)
        if op == "IS NOT NULL":
            return any(g for g in got)
        if op == ">=":
            return any(g and g >= value for g in got)
        if op == "<=":
            return any(g and g <= value for g in got)
        raise AssertionError(f"unexpected comparison {op}")

    # REST listings.

    def projects(self, user, params) -> httpx.Response:
        u = self.users[user]
        if "columns" in params:
            return self.result([{"ID": p["id"], **p} for p in u.projects])
        if params.get("accessible") == "true":
            return self.result(
                [
                    {
                        "id": p["id"],
                        "user_role_7": u.roles.get(p["id"], ""),
                        "name": p.get("name"),
                    }
                    for p in u.projects
                ]
            )
        return self.result([{"id": p} for p in sorted(u.readable)])

    @staticmethod
    def rest(s: Session) -> dict:
        return {
            "ID": s.id,
            "label": s.label,
            "project": s.project,
            "date": s.date,
            "xsiType": s.xsi,
            "subject_ID": s.subject,
            "subject_label": s.subject_label,
            "insert_date": s.inserted,
            "modality": s.modality,
            "dcmAccessionNumber": s.accession,
            "session_type": s.type,
        }

    def subject_experiments(self, user, project, subject, params) -> httpx.Response:
        if project not in self.users[user].readable:
            return httpx.Response(404, text="Unable to identify project")
        found = [
            s
            for s in self.sessions.values()
            if s.subject == subject and (s.project == project or project in s.shares)
        ]
        if params.get("columns") == "ID,label,project,subject_label":
            return self.result(
                [
                    {
                        "ID": s.id,
                        "label": s.label if s.project == project else s.shares[project],
                        "project": project,
                        "subject_label": (
                            s.subject_label
                            if s.project == project
                            else s.subject_shares.get(project, s.subject_label)
                        ),
                        "xsiType": s.xsi,
                    }
                    for s in found
                ]
            )
        return self.result([self.rest(s) for s in found])

    def experiments(self, user, params) -> httpx.Response:
        if params.get("xsiType") in self.broken:
            return httpx.Response(502, text="<html>Bad gateway</html>")
        found = [
            s
            for s in self.sessions.values()
            if self.visible(user, s) and s.xsi == params.get("xsiType", s.xsi)
        ]
        for name, attr in (("label", "label"), ("dcmAccessionNumber", "accession")):
            if name in params:
                found = [s for s in found if rest_like(params[name], getattr(s, attr))]
        if "ID" in params:
            found = [s for s in found if s.id in params["ID"].split(",")]
        return self.result(
            [self.rest(s) for s in found][: int(params.get("limit") or 10**6)]
        )

    def subjects(self, user, params) -> httpx.Response:
        found = list(self.visible_subjects(user).values())
        if "label" in params:
            found = [s for s in found if rest_like(params["label"], s["label"])]
        rows = [
            {"ID": s["id"], "label": s["label"], "project": s["project"]} for s in found
        ]
        return self.result(rows[: int(params.get("limit") or 10**6)])


def mock_xnat(monkeypatch, handler) -> None:
    """Sends every request to XNAT to `handler`, with the user's token as its bearer token."""
    from data_explorer_app import xnat

    monkeypatch.setattr(
        xnat,
        "_client",
        lambda settings, token, timeout: httpx.AsyncClient(
            base_url="http://xnat",
            headers={"Authorization": f"Bearer {token}"},
            transport=httpx.MockTransport(handler),
        ),
    )


def install(monkeypatch, fake: FakeXnat) -> FakeXnat:
    mock_xnat(monkeypatch, fake.handle)
    return fake


def dumps(x) -> str:
    return json.dumps(x, sort_keys=True)
