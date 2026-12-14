"""An XNAT for tests, behind httpx.MockTransport: XML searches (xdat:bundle) evaluated over
in-memory sessions as XNAT 1.10 answers them (saved searches, pages, facets, a 500 for a
dropped search or an unknown column), plus the REST listings the backend reads. Each request's
bearer token names the user."""

import json
import re
import xml.etree.ElementTree as ET
from dataclasses import dataclass, field
from urllib.parse import parse_qs

import httpx

NS = {"xdat": "http://nrg.wustl.edu/security"}
SUBJECT = "xnat:subjectData"
PROJECT = "xnat:projectData"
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


class FakeXnat:
    def __init__(self, sessions: list[Session], users: dict[str, User], counts=None):
        self.sessions = {s.id: s for s in sessions}
        self.users = users
        self.counts = counts or {}
        self.saved: dict[str, dict] = {}
        # Types XNAT can't search, as when a display document lacks a field asked for.
        self.broken: set[str] = set()
        # How many site-wide listings answer 404 first, as XNAT does right after a restart.
        self.cold_misses = 0
        self.calls: list[tuple[str, str, dict, str]] = []
        self.posts: list[str] = []
        self.n = 0

    # Requests.

    def handle(self, request: httpx.Request) -> httpx.Response:
        user = request.headers["authorization"].removeprefix("Bearer ")
        params = {k: v[-1] for k, v in parse_qs(request.url.query.decode()).items()}
        path = request.url.path
        body = request.content.decode() if request.content else ""
        self.calls.append((request.method, path, params, body))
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
        if path == "/data/experiments":
            return self.experiments(user, params)
        if path == "/data/subjects":
            return self.subjects(user, params)
        return httpx.Response(404, text="not here")

    @staticmethod
    def json(body) -> httpx.Response:
        return httpx.Response(200, json=body)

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
            rows = [
                {
                    "key": self.item_id(i),
                    **{self.key(root, f): self.value(root, f, i) for f, _ in fields},
                }
                for i in items
            ]
        except KeyError:
            return httpx.Response(500, text="unknown field")
        columns = [{"key": k, "header": h} for h, k in keys.items()]
        if params.get("cache") != "true":
            uncached = [{k: v for k, v in r.items() if k != "key"} for r in rows]
            return self.result(uncached, Columns=columns, totalRecords=str(len(rows)))
        self.n += 1
        sid = f"_{bundle_id}_{user}_{self.n}"
        self.saved[sid] = {"user": user, "rows": rows, "keys": set(keys.values())}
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
        found = [
            s
            for s in self.sessions.values()
            if self.visible(user, s) and s.xsi == params.get("xsiType", s.xsi)
        ]
        for name, attr in (("label", "label"), ("dcmAccessionNumber", "accession")):
            if name in params:
                found = [s for s in found if rest_like(params[name], getattr(s, attr))]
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


class LaunchIds:
    """The launch ID of each XNAT workflow read so far, as the app keeps them in Postgres."""

    def __init__(self):
        self.ids: dict[str, str] = {}

    async def launch_ids(self, workflows):
        return {w: self.ids[w] for w in workflows if w in self.ids}

    async def keep_launch_ids(self, found):
        self.ids.update(found)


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
