"""The per-view XNAT searches: XML bundles, merged paging across session types, facets, saved
searches XNAT drops, lookups by ID, shared sessions' labels, Inactive projects, project counts
and the endpoints that serve them, against a fake XNAT."""

import asyncio
import xml.etree.ElementTree as ET
from dataclasses import replace
from types import SimpleNamespace

import pytest
from data_explorer_app import projects, search, views
from data_explorer_app.search import Filters, Viewer
from data_explorer_app.settings import Settings
from fakexnat import NS, FakeXnat, Session, install
from fakexnat import User as XnatUser
from fastapi import HTTPException

MR, CT = "xnat:mrSessionData", "xnat:ctSessionData"


def sessions() -> list[Session]:
    out = []
    # P1: MR and CT on shared dates, so ties across types need XNAT's key order.
    for n, (xsi, date) in enumerate(
        [
            (MR, "2024-05-01"),
            (CT, "2024-05-01"),
            (MR, "2024-04-01"),
            (CT, "2024-04-01"),
            (MR, "2024-04-01"),
            (MR, "2023-01-01"),
            (CT, "2022-06-30"),
            (MR, ""),
            (CT, "2021-01-01"),
            (MR, "2020-02-02"),
            (CT, "2020-02-02"),
        ]
    ):
        out.append(
            Session(
                id=f"E{n:02d}",
                xsi=xsi,
                project="P1",
                label=f"L{n:02d}",
                subject=f"S{n % 4}",
                subject_label=f"SUBJ{n % 4}",
                date=date,
                modality="" if n == 4 else ("MR" if xsi == MR else "CT"),
                accession=f"ACC{n:02d}" if n % 3 else "",
                scans=["T1 AXIAL", "FLAIR"] if xsi == MR else ["CT CHEST W CONTRAST"],
            )
        )
    out += [
        # P3 (alice can't open it), shared into P1 under its own labels there.
        Session(
            id="E90",
            xsi=MR,
            project="P3",
            label="P3_E90",
            subject="S90",
            subject_label="P3_S90",
            date="2019-09-09",
            modality="MR",
            shares={"P1": "P1_E90"},
            subject_shares={"P1": "P1_S90"},
        ),
        Session(
            id="E20",
            xsi=MR,
            project="P2",
            label="P2_E20",
            subject="S20",
            subject_label="P2_S20",
            date="2018-01-01",
            modality="MR",
        ),
        # PI and PJ are marked inactive in XNAT.
        Session(
            id="E30",
            xsi=MR,
            project="PI",
            label="PI_E30",
            subject="S30",
            subject_label="PAT1",
            date="2017-01-01",
            modality="MR",
        ),
        Session(
            id="E31",
            xsi=CT,
            project="PJ",
            label="PJ_E31",
            subject="S31",
            subject_label="PAT1",
            date="2016-01-01",
            modality="CT",
        ),
    ]
    return out


def project_list(ids, inactive=()):
    return [
        {
            "id": p,
            "name": f"Project {p}",
            "xnat:projectData/active": "0" if p in inactive else "1",
        }
        for p in ids
    ]


@pytest.fixture
def fake(monkeypatch):
    users = {
        "alice": XnatUser(
            readable={"P1", "P2", "PI", "PJ"},
            projects=project_list(
                ["P1", "P2", "P3", "PI", "PJ"], inactive=("PI", "PJ")
            ),
            roles={"P1": "Owners", "P2": "Members", "PI": "Members", "PJ": "Members"},
        ),
        "bob": XnatUser(readable={"P2"}, projects=project_list(["P2"])),
        "site": XnatUser(
            readable=set(),
            projects=project_list(["P1", "P2", "P3", "PI", "PJ"]),
            groups=["ALL_DATA_ACCESS"],
        ),
    }
    counts = {
        p: {
            "PROJ_MR_COUNT": str(mr),
            "PROJ_CT_COUNT": str(ct),
            "PROJ_PET_COUNT": "",
            "PROJ_UT_COUNT": "1" if p == "P1" else "",
        }
        for p, mr, ct in (
            ("P1", 6, 5),
            ("P2", 1, 0),
            ("P3", 1, 0),
            ("PI", 1, 0),
            ("PJ", 0, 1),
        )
    }
    return install(monkeypatch, FakeXnat(sessions(), users, counts))


def viewer(user="alice", settings=None, **kw) -> Viewer:
    readable = {"alice": ("P1", "P2", "PI", "PJ"), "bob": ("P2",)}.get(user, ())
    return Viewer(
        settings=settings or Settings(),
        username=user,
        token=user,
        types=kw.get("types", (CT, MR)),
        readable=kw.get("readable", readable),
        inactive=kw.get("inactive", ("PI", "PJ") if user == "alice" else ()),
    )


def run(coro):
    return asyncio.run(coro)


def p1_rows(fake, user="alice"):
    """Every session in P1's view, by date descending then key: what XNAT would order."""
    rows = [s for s in fake.sessions.values() if s.project == "P1" or "P1" in s.shares]
    rows.sort(key=lambda s: s.id)
    empty = [s for s in rows if not s.date]
    full = sorted((s for s in rows if s.date), key=lambda s: s.date, reverse=True)
    return [s.id for s in empty + full]


# Bundles.


def test_a_bundle_is_xml_with_escaped_values_and_a_new_id_each_time():
    where = [search.criterion("xnat:mrSessionData/label", "LIKE", "%a<b&c'\"%")]
    first = search.bundle(MR, search.session_columns(MR, "P1"), where)
    second = search.bundle(MR, search.session_columns(MR, "P1"), where)
    tree = ET.fromstring(first)
    assert tree.find(".//xdat:criteria/xdat:value", NS).text == "%a<b&c'\"%"
    assert tree.get("ID") != ET.fromstring(second).get("ID")
    assert len(tree.get("ID")) <= 8
    fields = [f.text for f in tree.findall(".//xdat:field_ID", NS)]
    assert (
        "MR_PROJECT_IDENTIFIER=P1" in fields and "SUB_PROJECT_IDENTIFIER=P1" in fields
    )


def test_every_filter_becomes_a_criterion_and_none_uses_in():
    f = Filters(
        projects=("P1", "P2"),
        modalities=("CT", "MR"),
        start="2020-01-01",
        end="2020-12-31",
        words="s1",
        accession="missing",
        scan=("t1", "flair"),
        added_since="2026-01-01",
    )
    xml = search.bundle(MR, search.session_columns(MR), f.where(MR))
    criteria = [
        (
            c.find("xdat:schema_field", NS).text,
            c.find("xdat:comparison_type", NS).text,
            c.find("xdat:value", NS).text,
        )
        for c in ET.fromstring(xml).iter("{http://nrg.wustl.edu/security}criteria")
    ]
    assert (f"{MR}/sharing/share/project", "=", "P2") in criteria
    assert (f"{MR}/modality", "IS NULL", None) in criteria
    assert (f"{MR}/date", ">=", "2020-01-01") in criteria
    assert ("xnat:subjectData/label", "LIKE", "%s1%") in criteria
    assert (f"{MR}/dcmAccessionNumber", "IS NULL", None) in criteria
    assert (f"{MR}/scans/scan/type", "LIKE", "%flair%") in criteria
    assert (f"{MR}.INSERT_DATE", ">=", "2026-01-01") in criteria
    assert "SUBJECT_LABEL" not in xml and ">IN<" not in xml
    assert (f"{CT}/modality", "IS NULL", None) not in [
        (p, o, v) for p, o, v in criteria if p.startswith(CT)
    ]


# Paging and merging.


@pytest.mark.parametrize("size", [1, 2, 3, 4, 50])
def test_merged_pages_follow_xnats_order_with_ties_across_types(fake, size):
    v, s = viewer(), search.Searches()
    expected = p1_rows(fake)
    got = []
    for number in range(1, len(expected) // size + 3):
        out = run(
            views.project_sessions(
                v, s, "P1", None, None, None, None, None, None, number, size
            )
        )
        got += [r["id"] for r in out["rows"]]
        assert out["total"] == len(expected)
    assert got == expected


def test_a_page_reached_directly_matches_one_reached_in_order(fake):
    v = viewer()
    straight = run(
        views.project_sessions(
            v, search.Searches(), "P1", None, None, None, None, "date", "asc", 4, 2
        )
    )
    s = search.Searches()
    for n in (1, 2, 3):
        run(
            views.project_sessions(
                v, s, "P1", None, None, None, None, "date", "asc", n, 2
            )
        )
    stepped = run(
        views.project_sessions(v, s, "P1", None, None, None, None, "date", "asc", 4, 2)
    )
    assert [r["id"] for r in straight["rows"]] == [r["id"] for r in stepped["rows"]]
    rows = sorted(
        (x for x in fake.sessions.values() if x.project == "P1" or "P1" in x.shares),
        key=lambda x: x.id,
    )
    ascending = sorted((x for x in rows if x.date), key=lambda x: x.date)
    ascending += [x for x in rows if not x.date]
    assert [r["id"] for r in straight["rows"]] == [x.id for x in ascending[6:8]]


def test_one_type_with_rows_is_paged_by_xnat_alone(fake):
    s = search.Searches()
    out = run(
        views.project_sessions(
            viewer(), s, "P1", None, ["CT"], None, None, None, None, 2, 2
        )
    )
    assert [r["modality"] for r in out["rows"]] == ["CT", "CT"]
    pages = [c for c in fake.calls if c[0] == "GET" and c[1].count("/") == 3]
    assert pages[-1][2]["offset"] == "2" and pages[-1][2]["limit"] == "2"


def test_sort_changes_and_paging_reuse_the_saved_searches(fake):
    v, s = viewer(), search.Searches()
    run(views.project_sessions(v, s, "P1", None, None, None, None, None, None, 1, 3))
    posts = len(fake.posts)
    for sort, order, n in (
        ("label", "asc", 1),
        ("label", "asc", 2),
        ("inserted", None, 1),
        ("subject", "desc", 2),
        ("modality", "asc", 1),
    ):
        run(
            views.project_sessions(
                v, s, "P1", None, None, None, None, sort, order, n, 3
            )
        )
    assert len(fake.posts) == posts
    run(views.project_sessions(v, s, "P1", "L0", None, None, None, None, None, 1, 3))
    assert len(fake.posts) == posts + 2


def test_facets_sum_over_types_and_years_come_from_dates(fake):
    out = run(
        views.project_sessions(
            viewer(), search.Searches(), "P1", None, None, None, None, None, None, 1, 5
        )
    )
    assert out["facets"]["modality"] == [
        {"value": "MR", "count": 7},
        {"value": "CT", "count": 5},
    ]
    years = {f["value"]: f["count"] for f in out["facets"]["year"]}
    assert years == {"2019": 1, "2020": 2, "2021": 1, "2022": 1, "2023": 1, "2024": 5}


def test_a_repeated_search_id_gets_its_own_rows(fake, monkeypatch):
    monkeypatch.setattr(search.secrets, "token_hex", lambda n: "0" * 2 * n)
    v = viewer()
    every = run(
        views.project_sessions(
            v, search.Searches(), "P1", None, None, None, None, None, None, 1, 50
        )
    )
    some = run(
        views.project_sessions(
            v, search.Searches(), "P1", "L0", None, None, None, None, None, 1, 50
        )
    )
    assert [r["id"] for r in every["rows"]] == p1_rows(fake)
    assert some["total"] < every["total"]
    assert all(r["label"].startswith("L0") for r in some["rows"])


def test_a_search_xnat_dropped_is_built_again(fake):
    v, s = viewer(), search.Searches()
    first = run(
        views.project_sessions(v, s, "P1", None, None, None, None, None, None, 1, 3)
    )
    posts = len(fake.posts)
    fake.saved.clear()
    again = run(
        views.project_sessions(v, s, "P1", None, None, None, None, None, None, 2, 3)
    )
    assert len(fake.posts) == posts + 2
    assert [r["id"] for r in first["rows"] + again["rows"]] == p1_rows(fake)[:6]


def test_opening_a_view_a_minute_on_shows_new_sessions_and_paging_reuses_it(
    fake, monkeypatch
):
    clock = [1000.0]
    monkeypatch.setattr(search, "time", SimpleNamespace(monotonic=lambda: clock[0]))
    s = search.Searches()

    def page(n):
        return run(
            views.project_sessions(
                viewer(), s, "P1", None, None, None, None, None, None, n, 5
            )
        )

    before = page(1)["total"]
    fake.sessions["E50"] = Session(
        id="E50",
        xsi=MR,
        project="P1",
        label="L50",
        subject="S0",
        subject_label="SUBJ0",
        date="2026-12-01",
        modality="MR",
    )
    clock[0] += 30
    assert page(1)["total"] == before
    clock[0] += 31
    posts = len(fake.posts)
    assert page(2)["total"] == before
    assert len(fake.posts) == posts
    first = page(1)
    assert first["total"] == before + 1
    assert "E50" in [r["id"] for r in first["rows"]]


def test_a_project_sessions_page_says_when_its_search_was_built(fake, monkeypatch):
    clock = [1000.0]
    monkeypatch.setattr(search, "time", SimpleNamespace(monotonic=lambda: clock[0]))
    s = search.Searches()

    def page(n):
        return run(
            views.project_sessions(
                viewer(), s, "P1", None, None, None, None, None, None, n, 5
            )
        )

    first = page(1)
    assert first["asOf"] > 0
    clock[0] += 30
    assert page(2)["asOf"] == first["asOf"]
    clock[0] += 31
    assert page(1)["asOf"] > first["asOf"]


def test_a_project_sessions_page_comes_from_one_build_of_its_search(fake):
    s = search.Searches()

    def page(n):
        return run(
            views.project_sessions(
                viewer(), s, "P1", None, None, None, None, None, None, n, 5
            )
        )

    def mr(result):
        return next(
            f["count"] for f in result["facets"]["modality"] if f["value"] == "MR"
        )

    first = page(1)
    fake.sessions["E50"] = Session(
        id="E50",
        xsi=MR,
        project="P1",
        label="L50",
        subject="S0",
        subject_label="SUBJ0",
        date="2026-12-01",
        modality="MR",
    )
    fake.saved.clear()
    again = page(2)
    assert again["total"] == first["total"] + 1
    assert mr(again) == mr(first) + 1
    assert again["asOf"] > first["asOf"]


def test_a_project_sessions_page_is_refused_when_every_read_meets_a_new_build(
    fake, monkeypatch
):
    read_page = search.page

    async def dropped_first(*args, **kwargs):
        fake.saved.clear()
        return await read_page(*args, **kwargs)

    monkeypatch.setattr(search, "page", dropped_first)
    with pytest.raises(HTTPException) as exc:
        run(
            views.project_sessions(
                viewer(),
                search.Searches(),
                "P1",
                None,
                None,
                None,
                None,
                None,
                None,
                1,
                5,
            )
        )
    assert exc.value.status_code == 503


def test_a_build_time_never_goes_back_with_the_clock(fake, monkeypatch):
    clock, wall = [1000.0], [5_000_000.0]
    monkeypatch.setattr(search, "time", SimpleNamespace(monotonic=lambda: clock[0]))
    monkeypatch.setattr(
        search,
        "datetime",
        SimpleNamespace(now=lambda tz=None: SimpleNamespace(timestamp=lambda: wall[0])),
    )
    s = search.Searches()

    def page():
        return run(
            views.project_sessions(
                viewer(), s, "P1", None, None, None, None, None, None, 1, 5
            )
        )

    first = page()["asOf"]
    clock[0] += 61
    wall[0] -= 3600
    assert page()["asOf"] > first


def test_a_rebuild_runs_as_the_latest_request_with_its_session_types(fake, monkeypatch):
    clock = [1000.0]
    monkeypatch.setattr(search, "time", SimpleNamespace(monotonic=lambda: clock[0]))
    s = search.Searches()

    def page(v):
        return run(
            views.project_sessions(
                v, s, "P1", None, None, None, None, None, None, 1, 50
            )
        )

    mr_only = page(viewer(types=(MR,)))
    fake.users["alice-2"] = fake.users.pop("alice")
    clock[0] += 61
    both = page(replace(viewer(), token="alice-2"))
    assert {r["xsiType"] for r in mr_only["rows"]} == {MR}
    assert {r["xsiType"] for r in both["rows"]} == {MR, CT}


def test_a_finds_modality_facet_counts_the_modalities_it_could_add(fake):
    found = run(
        views.find(
            viewer(), search.Searches(), {"modalities": ["CT"], "projects": ["P1"]}
        )
    )
    assert {r["xsiType"] for r in found["rows"]} == {CT}
    counts = {f["value"]: f["count"] for f in found["facets"]["modality"]}
    both = run(
        views.find(
            viewer(),
            search.Searches(),
            {"modalities": ["CT", "MR"], "projects": ["P1"]},
        )
    )
    assert counts["MR"] > 0
    assert counts["CT"] + counts["MR"] == both["total"]


def test_a_find_reuses_a_search_whose_facets_only_another_find_read(fake):
    s = search.Searches()
    narrowed = {"from": "2020-01-01", "modalities": ["MR"]}
    assert run(views.find(viewer(), s, narrowed))["total"]
    found = run(views.find(viewer(), s, {"from": "2020-01-01"}))
    assert {f["value"] for f in found["facets"]["project"]} == {"P1"}
    assert {f["value"] for f in found["facets"]["year"]} >= {"2020", "2024"}


def test_a_finds_pages_rebuild_as_the_latest_request(fake):
    async def scenario():
        s = search.Searches()
        first = await views.find(viewer(), s, {"modalities": ["MR"]})
        fake.users["alice-2"] = fake.users.pop("alice")
        fake.saved.clear()
        return await views.find_page(
            replace(viewer(), token="alice-2"), s, first["token"], 1, None, None
        )

    assert run(scenario())["rows"]


def test_views_still_being_built_are_kept_and_built_once(fake, monkeypatch):
    monkeypatch.setattr(search, "time", SimpleNamespace(monotonic=lambda: 10_000.0))

    def p1(v, s):
        return views.project_sessions(
            v, s, "P1", None, None, None, None, None, None, 1, 5
        )

    async def scenario():
        v, s = viewer(), search.Searches()
        found, _, _ = await asyncio.gather(
            views.find(v, s, {"modalities": ["CT"]}), p1(v, s), p1(v, s)
        )
        posts = len(fake.posts)
        return posts, await views.find_page(v, s, found["token"], 1, None, None)

    posts, page = run(scenario())
    assert posts == 4
    assert page["rows"]


def test_paging_a_find_keeps_it_in_use(fake, monkeypatch):
    clock = [10_000.0]
    monkeypatch.setattr(search, "time", SimpleNamespace(monotonic=lambda: clock[0]))

    async def scenario():
        v, s = viewer(), search.Searches()
        found = await views.find(v, s, {"modalities": ["CT"], "size": 2})
        for _ in range(3):
            clock[0] += s.idle * 2 / 3
            await views.find_page(v, s, found["token"], 2, None, None)

    run(scenario())


def test_find_needs_a_filter_and_its_token_expires(fake):
    v, s = viewer(), search.Searches()
    with pytest.raises(HTTPException) as exc:
        run(views.find(v, s, {}))
    assert exc.value.status_code == 400
    out = run(views.find(v, s, {"modalities": ["CT"], "size": 2}))
    assert out["total"] == 6 and out["page"] == 1 and len(out["rows"]) == 2
    assert {f["value"] for f in out["facets"]["project"]} == {"P1", "PJ"}
    later = run(views.find_page(v, s, out["token"], 2, None, None))
    assert [r["id"] for r in later["rows"]] not in ([], [r["id"] for r in out["rows"]])
    ids = run(views.find_ids(v, s, out["token"], 1000))["ids"]
    assert len(ids) == 6 and ids[:2] == [r["id"] for r in out["rows"]]
    with pytest.raises(HTTPException) as exc:
        run(views.find_page(v, s, "nope", 1, None, None))
    assert exc.value.status_code == 410
    with pytest.raises(HTTPException) as exc:
        run(views.find_page(viewer("bob"), s, out["token"], 1, None, None))
    assert exc.value.status_code == 410


def test_find_matches_every_word_of_a_scan_type_in_one_scan(fake):
    v, s = viewer(), search.Searches()
    assert run(views.find(v, s, {"scan": ["chest contrast"]}))["total"] == 5
    assert run(views.find(v, s, {"scan": ["contrast chest"]}))["total"] == 5
    assert run(views.find(v, s, {"scan": ["t1 flair"]}))["total"] == 0
    assert run(views.find(v, s, {"scan": ["t1"], "projects": ["P1"]}))["total"] == 6


def test_scan_types_are_any_of_them_in_one_search():
    where = Filters(scan=("t1 axial", "flair")).where(MR)
    (either,) = (
        ET.fromstring(f'<w xmlns:xdat="{NS["xdat"]}">{x}</w>')[0] for x in where
    )
    assert either.get("method") == "OR"
    entries = [
        [c.find("xdat:value", NS).text for c in s.findall("xdat:criteria", NS)]
        for s in either.findall("xdat:child_set", NS)
    ]
    assert [s.get("method") for s in either] == ["AND", "AND"]
    assert entries == [["%t1%", "%axial%"], ["%flair%"]]
    assert Filters(scan=("t1", "flair"), scan_all=True).where(MR) == []


def test_find_matches_any_or_all_scan_types(fake):
    v, s = viewer(), search.Searches()

    def total(body):
        return run(views.find(v, s, body))["total"]

    assert total({"scan": ["t1", "chest"]}) == 11
    assert total({"scan": ["t1", "chest"], "scanAll": False}) == 11
    assert total({"scan": ["t1", "flair"], "scanAll": True}) == 6
    assert total({"scan": ["t1 axial", "flair"], "scanAll": True}) == 6
    assert total({"scan": ["t1", "chest"], "scanAll": True}) == 0
    assert total({"scan": ["t1"], "scanAll": True}) == 6
    assert total({"scan": ["t1", "flair"], "scanAll": True, "modalities": ["CT"]}) == 0


@pytest.fixture
def dwi(fake):
    """Two P1 MR sessions and one CT with a DWI scan, the CT with a T1 too."""
    for sid in ("E00", "E02"):
        fake.sessions[sid].scans = ["T1 AXIAL", "FLAIR", "DWI B1000"]
    fake.sessions["E01"].scans = ["CT CHEST W CONTRAST", "DWI", "T1 AXIAL"]
    return fake


def test_all_scan_types_narrow_by_id_and_page_sort_and_count(dwi, monkeypatch):
    monkeypatch.setattr(search, "ALL_SCANS_MAX", 3)
    monkeypatch.setattr(search, "MAX_SESSIONS", 1)
    v, s = viewer(), search.Searches()
    body = {"scan": ["dwi", "t1"], "scanAll": True, "size": 1}
    out = run(views.find(v, s, body))
    assert out["total"] == 3 and [r["id"] for r in out["rows"]] == ["E00"]
    assert out["facets"]["modality"] == [
        {"value": "MR", "count": 2},
        {"value": "CT", "count": 1},
    ]
    pages = [run(views.find_page(v, s, out["token"], n, None, None)) for n in (2, 3)]
    assert [p["rows"][0]["id"] for p in pages] == ["E01", "E02"]
    asc = run(views.find_page(v, s, out["token"], 1, "date", "asc"))
    assert [r["id"] for r in asc["rows"]] == ["E02"]
    assert len(s.find_token("alice", out["token"])[0].parts) == 3
    scan_sets = [b.count('<xdat:child_set method="AND">') for b in dwi.posts]
    assert max(scan_sets) == 1
    by_id = [
        b
        for b in dwi.posts
        if f"<xdat:schema_field>{MR}/ID<" in b and "scans/scan/type" in b
    ]
    assert len(by_id) == 2 and all("%t1%" in b for b in by_id)


@pytest.mark.parametrize("most", [1, 2])
def test_all_scan_types_past_the_cap_ask_for_a_narrower_search(dwi, monkeypatch, most):
    monkeypatch.setattr(search, "ALL_SCANS_MAX", most)
    with pytest.raises(HTTPException) as exc:
        run(
            views.find(
                viewer(), search.Searches(), {"scan": ["dwi", "t1"], "scanAll": True}
            )
        )
    assert exc.value.status_code == 400
    assert "Add a filter or choose Any" in exc.value.detail


@pytest.mark.parametrize("second_size", [2, 3])
def test_find_tabs_keep_their_own_page_size_and_order(fake, second_size):
    async def scenario():
        v, searches = viewer(), search.Searches()
        body = {"modalities": ["CT"], "size": 2, "sort": "label", "dir": "asc"}
        first = await views.find(v, searches, body)
        builds = len(fake.posts)
        second = await views.find(v, searches, {**body, "size": second_size})
        await views.find_page(v, searches, second["token"], 1, "label", "desc")
        later = await views.find_page(v, searches, first["token"], 2, None, None)
        assert later["size"] == 2
        assert [r["id"] for r in later["rows"]] == ["E06", "E08"]
        assert (await views.find_ids(v, searches, first["token"], 2))["ids"] == [
            "E01",
            "E03",
        ]
        assert (await views.find_ids(v, searches, second["token"], 2))["ids"] == [
            "E31",
            "E10",
        ]
        assert len(fake.posts) == builds

    run(scenario())


# Lookups.


def test_lookup_reads_only_the_sessions_asked_in_one_search_per_type(fake):
    out = run(search.lookup(viewer(), ["E05", "E90", "E01", "NOPE", "E05", "E20"]))
    assert [s["id"] for s in out] == ["E05", "E90", "E01", "E20"]
    posts = [ET.fromstring(p) for p in fake.posts]
    # One per type, then the shared session's labels in the projects alice can open.
    assert len(posts) == 4
    ids = {
        c.find("xdat:value", NS).text
        for c in posts[0].iter(f"{{{NS['xdat']}}}criteria")
    }
    assert ids == {"E05", "E90", "E01", "NOPE", "E20"}
    assert all(p.get("ID") for p in posts)
    assert run(search.lookup(viewer("bob"), ["E05", "E20"]))[0]["id"] == "E20"
    with pytest.raises(HTTPException) as exc:
        run(search.lookup(viewer(), [f"E{n}" for n in range(1001)]))
    assert exc.value.status_code == 400


def test_visible_asks_in_chunks_of_a_thousand(fake, monkeypatch):
    asked = []

    async def lookup(v, ids):
        asked.append(len(ids))
        return [{"id": i} for i in ids if i == "E01"]

    monkeypatch.setattr(search, "lookup", lookup)
    found = run(search.placed(viewer(), [f"X{n}" for n in range(2500)] + ["E01"]))
    assert asked == [1000, 1000, 501] and set(found) == {"E01"}


def test_a_session_seen_only_through_a_share_is_under_that_project_with_its_labels(
    fake,
):
    [shared] = run(search.lookup(viewer(), ["E90"]))
    assert (shared["project"], shared["label"], shared["subjectLabel"]) == (
        "P1",
        "P1_E90",
        "P1_S90",
    )
    found = run(
        views.find(
            viewer(), search.Searches(), {"from": "2019-01-01", "to": "2019-12-31"}
        )
    )
    assert [(r["project"], r["label"]) for r in found["rows"]] == [("P1", "P1_E90")]
    site = viewer("site", readable=("P1", "P2", "P3", "PI", "PJ"), inactive=())
    [home] = run(search.lookup(site, ["E90"]))
    assert (home["project"], home["label"]) == ("P3", "P3_E90")


def test_finds_project_facet_offers_only_projects_its_rows_show_under(fake):
    found = run(
        views.find(
            viewer(), search.Searches(), {"from": "2019-01-01", "to": "2019-12-31"}
        )
    )
    assert [r["project"] for r in found["rows"]] == ["P1"]
    assert "P3" not in {f["value"] for f in found["facets"]["project"]}


def test_find_learns_its_shared_sessions_once_so_pages_need_no_lookups(fake):
    async def scenario():
        v, s = viewer(), search.Searches()
        first = await views.find(v, s, {"from": "2019-01-01", "size": 1})
        saved = s.find_token("alice", first["token"])[0]
        await saved.learning
        assert saved.shared == {"E90": ("P1", "P1_E90", "P1_S90")}
        posts = len(fake.posts)
        later = [
            (await views.find_page(v, s, first["token"], n, None, None))["rows"][0]
            for n in range(1, first["total"] + 1)
        ]
        assert len(fake.posts) == posts
        return later

    rows = run(scenario())
    assert ("E90", "P1", "P1_E90") in [
        (r["id"], r["project"], r["label"]) for r in rows
    ]


def test_find_in_chosen_projects_shows_a_shared_session_under_the_one_it_is_shared_into(
    fake,
):
    fake.sessions["E21"] = Session(
        id="E21",
        xsi=MR,
        project="P2",
        label="P2_E21",
        subject="S21",
        subject_label="P2_S21",
        date="2015-06-01",
        modality="MR",
        shares={"P1": "P1_E21"},
        subject_shares={"P1": "P1_S21"},
    )
    year = {"from": "2015-01-01", "to": "2015-12-31"}

    async def scenario():
        v, s = viewer(), search.Searches()
        here = await views.find(v, s, {**year, "projects": ["P1"]})
        await s.find_token("alice", here["token"])[0].learning
        again = await views.find_page(v, s, here["token"], 1, None, None)
        both = await views.find(v, s, {**year, "projects": ["P1", "P2"]})
        return here, again, both

    here, again, both = run(scenario())
    placed = ("P1", "P1_E21", "P1_S21")
    assert [(r["project"], r["label"], r["subjectLabel"]) for r in here["rows"]] == [
        placed
    ]
    assert [(r["project"], r["label"], r["subjectLabel"]) for r in again["rows"]] == [
        placed
    ]
    assert here["facets"]["project"] == [{"value": "P1", "count": 1}]
    assert [(r["project"], r["label"]) for r in both["rows"]] == [("P2", "P2_E21")]


def test_find_learns_nothing_when_every_session_is_in_the_users_projects(fake):
    async def scenario():
        v, s = viewer(), search.Searches()
        first = await views.find(v, s, {"modalities": ["CT"]})
        return s.find_token("alice", first["token"])[0]

    saved = run(scenario())
    assert saved.shared == {} and saved.learning is None


def test_a_projects_view_names_shared_sessions_by_their_labels_there(fake):
    out = run(
        views.project_sessions(
            viewer(),
            search.Searches(),
            "P1",
            "P1_E",
            None,
            None,
            None,
            None,
            None,
            1,
            10,
        )
    )
    assert [
        (r["id"], r["label"], r["subjectLabel"], r["project"]) for r in out["rows"]
    ] == [("E90", "P1_E90", "P1_S90", "P1")]
    subjects = run(
        views.project_subjects(
            viewer(), search.Searches(), "P1", None, None, None, 1, 50
        )
    )
    assert {s["label"] for s in subjects["rows"]} == {
        "SUBJ0",
        "SUBJ1",
        "SUBJ2",
        "SUBJ3",
        "P1_S90",
    }
    shared = run(views.subject_sessions(viewer(), "P1", "S90"))["rows"]
    assert [(r["label"], r["subjectLabel"], r["project"]) for r in shared] == [
        ("P1_E90", "P1_S90", "P1")
    ]


def test_a_type_xnat_cannot_search_is_left_out_of_a_view_and_named(fake, caplog):
    fake.broken.add(CT)
    v = viewer()
    with caplog.at_level("WARNING", logger="data_explorer_app.search"):
        out = run(
            views.project_sessions(
                v, search.Searches(), "P1", None, None, None, None, None, None, 1, 50
            )
        )
    assert out["total"] == 7 and {r["xsiType"] for r in out["rows"]} == {MR}
    assert out["partial"] == [CT]
    assert "could not search xnat:ctSessionData" in caplog.text
    s = search.Searches()
    found = run(views.find(v, s, {"q": "L0"}))
    assert found["partial"] == [CT]
    assert run(views.find_page(v, s, found["token"], 1, None, None))["partial"] == [CT]
    fake.broken.discard(CT)
    assert run(views.find(v, search.Searches(), {"q": "L0"}))["partial"] == []
    fake.broken |= {CT, MR}
    with pytest.raises(HTTPException) as exc:
        run(views.find(v, search.Searches(), {"q": "L0"}))
    assert exc.value.status_code == 502


def test_sessions_a_skipped_type_could_hold_are_looked_up_in_xnats_listing(
    fake, signed_in
):
    client = signed_in("alice")
    assert client.get("/api/sessions/E99").status_code == 404
    fake.broken.add(CT)
    assert client.get("/api/sessions/E00").json()["xsiType"] == MR
    found = client.post("/api/sessions/lookup", json={"ids": ["E00", "E01", "E99"]})
    assert [(s["id"], s["xsiType"]) for s in found.json()["sessions"]] == [
        ("E00", MR),
        ("E01", CT),
    ]
    assert client.get("/api/sessions/E01").json()["xsiType"] == CT
    assert client.get("/api/sessions/E99").status_code == 404
    listed = [c[2] for c in fake.calls if c[1] == "/data/experiments"]
    assert listed and all("E00" not in c["ID"].split(",") for c in listed)
    fake.listing_down = True
    for asked in (
        client.get("/api/sessions/E99"),
        client.post("/api/sessions/lookup", json={"ids": ["E00", "E01"]}),
    ):
        assert asked.status_code == 502
        assert asked.json()["detail"] == search.SEARCH_FAILED


# Inactive projects.


def test_inactive_projects_fold_into_one_and_their_sessions_keep_their_projects(fake):
    found = run(projects.projects(Settings(), "alice"))
    shown = projects.fold(found)
    assert [(p["id"], p["role"]) for p in shown] == [
        ("P1", "owner"),
        ("P2", "member"),
        ("P3", "none"),
        ("~inactive", "viewer"),
    ]
    assert [x["id"] for x in shown[-1]["parts"]] == ["PI", "PJ"]
    # The page folds sessions itself, so each row names its real XNAT project.
    out = run(
        views.project_sessions(
            viewer(),
            search.Searches(),
            "~inactive",
            None,
            None,
            None,
            None,
            None,
            None,
            1,
            10,
        )
    )
    assert [(r["id"], r["project"], r["subjectId"]) for r in out["rows"]] == [
        ("E30", "PI", "S30"),
        ("E31", "PJ", "S31"),
    ]
    assert not [r for r in out["rows"] if "xnatProject" in r]
    found = run(views.find(viewer(), search.Searches(), {"to": "2017-12-31"}))
    assert {f["value"] for f in found["facets"]["project"]} == {"PI", "PJ"}
    merged = viewer(settings=Settings(merge_inactive_subjects=True))
    both = run(views.subject_sessions(merged, "~inactive", "label:PAT1"))["rows"]
    assert [(r["id"], r["project"]) for r in both] == [("E30", "PI"), ("E31", "PJ")]
    one = run(views.subject_sessions(merged, "~inactive", "S31"))
    assert ([r["id"] for r in one["rows"]], one["partial"]) == (["E31"], [])
    fake.broken.add(CT)
    assert run(views.subject_sessions(merged, "~inactive", "S31"))["partial"] == [CT]
    fake.broken.discard(CT)
    assert run(views.subject_sessions(viewer(), "P1", "S1"))["partial"] == []
    subjects = run(
        views.project_subjects(
            merged, search.Searches(), "~inactive", None, None, None, 1, 10
        )
    )
    assert [(r["id"], r["label"], r["projects"]) for r in subjects["rows"]] == [
        ("label:PAT1", "PAT1", ["PI", "PJ"])
    ]


def test_merged_inactive_subjects_page_by_label_with_matching_totals(fake):
    for sid, project, label in (
        ("S40", "PI", "PAT0"),
        ("S41", "PI", "PAT2"),
        ("S42", "PJ", "PAT2"),
    ):
        fake.sessions["E" + sid] = Session(
            id="E" + sid,
            xsi=MR,
            project=project,
            label="L" + sid,
            subject=sid,
            subject_label=label,
            date="2015-01-01",
            modality="MR",
        )
    merged = viewer(settings=Settings(merge_inactive_subjects=True))
    s = search.Searches()

    def page(number, **kw):
        return run(
            views.project_subjects(
                merged, s, "~inactive", None, None, None, number, 2, **kw
            )
        )

    first, second = page(1), page(2)
    assert first["total"] == second["total"] == 3
    assert [(r["id"], r["subjects"]) for r in first["rows"] + second["rows"]] == [
        ("label:PAT0", 1),
        ("label:PAT1", 2),
        ("label:PAT2", 2),
    ]
    assert first["rows"][1]["projects"] == ["PI", "PJ"]
    assert first["merged"] is True

    def ordered(sort, order):
        found = views.project_subjects(merged, s, "~inactive", None, sort, order, 1, 2)
        return [r["label"] for r in run(found)["rows"]]

    assert ordered("inserted", "desc") == ["PAT0", "PAT1"]
    assert ordered("label", "desc") == ["PAT2", "PAT1"]
    unmerged = run(
        views.project_subjects(viewer(), s, "~inactive", None, None, None, 1, 2)
    )
    assert unmerged["total"] == 5 and not unmerged.get("merged")


def test_a_site_wide_user_opens_every_project(fake):
    found = run(projects.projects(Settings(), "site"))
    assert {p["id"]: p["role"] for p in found} == {
        p: "viewer" for p in ("P1", "P2", "P3", "PI", "PJ")
    }
    bob = run(projects.projects(Settings(), "bob"))
    assert [(p["id"], p["role"]) for p in bob] == [("P2", "viewer")]


# Project counts.


@pytest.mark.parametrize("old_finishes_first", [True, False])
def test_dropping_a_memo_detaches_an_in_flight_read(old_finishes_first):
    async def scenario():
        memo = search.Memo(60)
        started = [asyncio.Event(), asyncio.Event()]
        release = [asyncio.Event(), asyncio.Event()]
        calls = []

        async def build(n):
            calls.append(n)
            started[n].set()
            await release[n].wait()
            return n

        old = asyncio.create_task(memo.get("alice", lambda: build(0)))
        await started[0].wait()
        memo.drop("alice")
        new = asyncio.create_task(memo.get("alice", lambda: build(1)))
        await asyncio.wait_for(started[1].wait(), timeout=1)
        if old_finishes_first:
            release[0].set()
            assert await old == 0
            joined = asyncio.create_task(memo.get("alice", lambda: build(1)))
            await asyncio.sleep(0)
            release[1].set()
            assert await joined == 1
        else:
            release[1].set()
            assert await new == 1
            release[0].set()
        assert await old == 0
        assert await new == 1
        assert await memo.get("alice", lambda: build(1)) == 1
        assert calls == [0, 1]

    run(scenario())


def test_counts_are_one_site_wide_copy_fresh_for_five_minutes(fake, monkeypatch):
    clock = [1000.0]
    monkeypatch.setattr(projects.time, "monotonic", lambda: clock[0])
    counts = projects.Counts()

    async def scenario():
        first, built = await counts.get(
            Settings(), "alice", "alice", ["P1", "PI", "P9"]
        )
        assert first == {
            "P1": {"MR": 6, "CT": 5, "PET": 0, "other": 1, "total": 12},
            "PI": {"MR": 1, "CT": 0, "PET": 0, "other": 0, "total": 1},
        }
        assert built is not None
        posts = len(fake.posts)
        assert (await counts.get(Settings(), "bob", "bob", ["P2"]))[0] == {
            "P2": {"MR": 1, "CT": 0, "PET": 0, "other": 0, "total": 1}
        }
        await counts.get(Settings(), "alice", "alice", ["P1", "P9"])
        assert len(fake.posts) == posts
        clock[0] += 301
        stale, _ = await counts.get(Settings(), "bob", "bob", ["P2"])
        assert stale["P2"]["total"] == 1
        await asyncio.sleep(0)
        await counts._task
        return len(fake.posts) - posts

    assert run(scenario()) == 1


def test_counts_endpoint_answers_only_the_callers_projects(fake, signed_in):
    found = signed_in("bob").get("/api/projects/counts").json()
    assert list(found["counts"]) == ["P2"] and found["built"]
    alice = signed_in("alice").get("/api/projects/counts").json()["counts"]
    assert alice["~inactive"] == {"MR": 1, "CT": 1, "PET": 0, "other": 0, "total": 2}
    assert set(alice) == {"P1", "P2", "P3", "PI", "PJ", "~inactive"}


def test_refreshing_one_users_counts_does_not_refresh_other_projects(fake, monkeypatch):
    clock = [1000.0]
    monkeypatch.setattr(projects, "time", SimpleNamespace(monotonic=lambda: clock[0]))

    async def scenario():
        counts = projects.Counts()
        await counts.get(Settings(), "alice", "alice", ["P1"])
        fake.counts["P1"]["PROJ_MR_COUNT"] = "7"
        clock[0] += 301
        await counts.get(Settings(), "bob", "bob", ["P2"])
        await counts._task
        assert counts.counts["P1"]["MR"] == 6
        await counts.get(Settings(), "alice", "alice", ["P1"])
        await counts._task
        assert counts.counts["P1"]["MR"] == 7

    run(scenario())


def test_concurrent_cold_counts_fetch_each_callers_missing_projects(fake, monkeypatch):
    async def scenario():
        counts = projects.Counts()
        started, release = asyncio.Event(), asyncio.Event()
        fetch = projects.xnat.search

        async def delayed(settings, token, *args, **kwargs):
            if token == "bob":
                started.set()
                await release.wait()
            return await fetch(settings, token, *args, **kwargs)

        monkeypatch.setattr(projects.xnat, "search", delayed)
        bob = asyncio.create_task(counts.get(Settings(), "bob", "bob", ["P2"]))
        await started.wait()
        alice = asyncio.create_task(counts.get(Settings(), "alice", "alice", ["P1"]))
        await asyncio.sleep(0)
        release.set()
        bob_counts, alice_counts = await asyncio.gather(bob, alice)
        assert bob_counts[0]["P2"]["total"] == 1
        assert alice_counts[0]["P1"]["total"] == 12
        assert len(fake.posts) == 2

    run(scenario())


# Hostile input.


HOSTILE = [
    "x' OR '1'='1",
    "50%",
    "a*",
    "back\\slash",
    "<xdat:criteria>",
    "a&b",
    "semi;colon",
    'quote"',
    "a,b",
    "x" * 65,
    "été",
    "line\nbreak",
]


@pytest.mark.parametrize("text", HOSTILE)
def test_typed_text_outside_the_safe_set_never_reaches_xnat(fake, text):
    v, s = viewer(), search.Searches()
    for call in (
        lambda: views.project_sessions(
            v, s, "P1", text, None, None, None, None, None, 1, 5
        ),
        lambda: views.project_subjects(v, s, "P1", text, None, None, 1, 5),
        lambda: views.find(v, s, {"q": text}),
        lambda: views.find(v, s, {"accession": text}),
        lambda: views.find(v, s, {"scan": [text]}),
    ):
        with pytest.raises(HTTPException) as exc:
            run(call())
        assert exc.value.status_code == 400
    found = run(views.quick(v, [{"id": "P1", "name": "One", "role": "owner"}], text))
    assert found["subjects"] == found["sessions"] == []
    assert fake.calls == []


@pytest.mark.parametrize(
    "body",
    [
        {"projects": ["P1' OR 1=1"]},
        {"projects": ["P3"]},
        {"projects": "P1"},
        {"modalities": ["MR' OR"]},
        {"modalities": "MR"},
        {"from": "2020-13-01"},
        {"from": "01/01/2020"},
        {"addedSince": "yesterday"},
        {"scan": ["a", "b", "c", "d", "e", "f"]},
        {"scan": ["t1", "flair"], "scanAll": "yes"},
        {"q": "ok", "sort": "password"},
        {"q": "ok", "size": 1000},
    ],
)
def test_find_refuses_filters_it_cannot_send_safely(fake, body):
    with pytest.raises(HTTPException) as exc:
        run(views.find(viewer(), search.Searches(), body))
    assert exc.value.status_code == 400
    assert fake.calls == []


def test_ids_and_projects_from_the_request_are_checked_before_xnat_sees_them(fake):
    for ids in (["E1' OR"], ["../x"], [""], [7], "E1"):
        with pytest.raises(HTTPException):
            run(search.lookup(viewer(), ids))
    for project in ("P3", "P1'", "../P1", "~nope"):
        with pytest.raises(HTTPException) as exc:
            run(
                views.project_sessions(
                    viewer(),
                    search.Searches(),
                    project,
                    None,
                    None,
                    None,
                    None,
                    None,
                    None,
                    1,
                    5,
                )
            )
        assert exc.value.status_code == 404
    with pytest.raises(HTTPException):
        run(views.subject_sessions(viewer(), "P1", "S1' OR"))
    # Even a project ID from the user's own list is held to XNAT's ID characters.
    odd = viewer(readable=("P1", "P.1", "P'1"))
    for project in ("P.1", "P'1"):
        with pytest.raises(HTTPException) as exc:
            odd.project_scope(project)
        assert exc.value.status_code == 404
    assert fake.calls == []


def test_an_underscore_is_kept_and_matches_like_xnat_does(fake):
    out = run(
        views.project_sessions(
            viewer(),
            search.Searches(),
            "P1",
            "P1_E90",
            None,
            None,
            None,
            None,
            None,
            1,
            5,
        )
    )
    assert [r["id"] for r in out["rows"]] == ["E90"]


# Endpoints.


def test_the_endpoints_serve_each_view(fake, signed_in):
    client = signed_in("alice")
    listed = client.get("/api/projects").json()["projects"]
    assert [p["id"] for p in listed] == ["P1", "P2", "P3", "~inactive"]
    assert "sessions" not in listed[0] and "subjects" not in listed[0]
    page = client.get("/api/projects/P1/sessions?size=3&sort=label&dir=asc").json()
    assert (page["total"], page["page"], page["size"]) == (12, 1, 3)
    assert [r["label"] for r in page["rows"]] == ["L00", "L01", "L02"]
    assert set(page["facets"]) == {"modality", "year"}
    picked = client.get(
        "/api/projects/P1/sessions?modality=CT&modality=MR&from=2024-01-01"
    )
    assert picked.json()["total"] == 5
    subjects = client.get("/api/projects/P1/subjects?q=subj&size=2").json()
    assert subjects["total"] == 4 and [s["label"] for s in subjects["rows"]] == [
        "SUBJ0",
        "SUBJ1",
    ]
    assert client.get("/api/projects/P1/subjects/S1/sessions").json()["rows"]
    looked = client.post(
        "/api/sessions/lookup", json={"ids": ["E01", "E90", "X"]}
    ).json()
    assert [s["id"] for s in looked["sessions"]] == ["E01", "E90"]
    assert client.get("/api/sessions/E01").json()["label"] == "L01"
    assert client.get("/api/sessions/E99").status_code == 404
    assert client.get("/api/sessions/E01'x").status_code == 404
    found = client.post("/api/find", json={"q": "L0", "size": 2}).json()
    assert found["total"] == 10
    again = client.get(f"/api/find/{found['token']}?page=2").json()
    assert again["page"] == 2 and len(again["rows"]) == 2
    assert len(client.get(f"/api/find/{found['token']}/ids").json()["ids"]) == 10
    assert client.get("/api/find/unknown").status_code == 410
    assert client.post("/api/find", json={}).status_code == 400
    quick = client.get("/api/quick?q=p1").json()
    assert quick["projects"] == [{"id": "P1", "name": "Project P1"}]
    quick = client.get("/api/quick?q=L0").json()
    assert [s["label"] for s in quick["sessions"]] == [f"L{n:02d}" for n in range(10)]
    assert [
        s["label"] for s in client.get("/api/quick?q=SUBJ2").json()["subjects"]
    ] == ["SUBJ2"]
    assert client.get("/api/quick?q=x").status_code == 422


def test_select_all_on_a_project_reuses_the_views_searches(fake, signed_in):
    client = signed_in("alice")
    query = "modality=CT&modality=MR&from=2024-01-01&sort=label&dir=asc"
    page = client.get(f"/api/projects/P1/sessions?{query}&size=2").json()
    posts = len(fake.posts)
    ids = client.get(f"/api/projects/P1/sessions/ids?{query}").json()["ids"]
    assert ids == ["E00", "E01", "E02", "E03", "E04"]
    assert ids[:2] == [r["id"] for r in page["rows"]] and len(fake.posts) == posts
    assert client.get(f"/api/projects/P1/sessions/ids?{query}&limit=2").json() == {
        "ids": ["E00", "E01"]
    }
    for bad in ("limit=0", "limit=1001", "q=x'"):
        assert client.get(f"/api/projects/P1/sessions/ids?{bad}").status_code == 400
    assert client.get("/api/projects/P3/sessions/ids").status_code == 404


def test_quick_asks_again_when_xnat_answers_404_to_a_site_wide_listing(fake):
    fake.cold_misses = 1
    shown = [{"id": "P1", "name": "One", "role": "owner"}]
    found = run(views.quick(viewer(), shown, "L0"))
    assert [s["label"] for s in found["sessions"]] == [f"L{n:02d}" for n in range(10)]
    assert fake.cold_misses == 0
    fake.cold_misses = 100
    assert run(views.quick(viewer(), shown, "L0"))["sessions"] == []


def test_quick_names_the_session_types_xnat_failed_to_search(fake):
    assert run(views.quick(viewer(), [], "L0"))["partial"] == []
    fake.broken.add(CT)
    assert run(views.quick(viewer(), [], "L0"))["partial"] == [CT]


def test_quick_puts_labels_starting_with_the_words_first(fake):
    for n, subject in enumerate(["AA01_X", "01-Other", "01_Breast-MRI-NACT-Pilot"]):
        fake.sessions[f"E6{n}"] = Session(
            id=f"E6{n}",
            xsi=MR,
            project="P1",
            label=f"{subject}_MR",
            subject=f"S6{n}",
            subject_label=subject,
            date="2010-01-01",
            modality="MR",
        )
    found = run(views.quick(viewer(), [], "01_"))
    assert [s["label"] for s in found["subjects"]] == [
        "01_Breast-MRI-NACT-Pilot",
        "AA01_X",
    ]
    assert [s["label"] for s in found["sessions"]] == [
        "01_Breast-MRI-NACT-Pilot_MR",
        "AA01_X_MR",
    ]


def test_interpret_takes_its_words_from_the_project_list_and_counts(
    fake, monkeypatch, signed_in
):
    from data_explorer_app import llm

    seen = {}

    async def interpret(settings, question, vocab):
        seen.update(vocab)
        return {"filter": {}, "model": "m"}

    monkeypatch.setattr(llm, "interpret", interpret)
    client = signed_in("alice")
    assert client.get("/api/find/interpret?q=chest ct").status_code == 200
    # Not P3, which alice can only ask to join: Find takes only projects she can open.
    assert seen["projects"] == [
        ("P1", "Project P1"),
        ("P2", "Project P2"),
        ("~inactive", "Inactive projects"),
    ]
    assert seen["modalities"] == ["CT", "MR"] and seen["years"] is None
    assert not [c for c in fake.calls if c[1] == "/data/experiments"]


def test_the_index_endpoints_are_gone(fake, signed_in):
    client = signed_in("alice")
    assert client.get("/api/sessions").status_code == 404
    assert client.get("/api/find/scans?term=t1").status_code == 410
    assert "X-Index-Age" not in client.get("/api/projects").headers


def test_find_and_lookup_take_only_same_origin_json(fake, signed_in, origin):
    client = signed_in("alice")
    client.headers.pop("origin")
    assert client.post("/api/find", json={"q": "L0"}).status_code == 405
    assert client.post("/api/sessions/lookup", json={"ids": ["E01"]}).status_code == 405
    assert (
        client.post(
            "/api/find",
            content="q=L0",
            headers={**origin, "content-type": "text/plain"},
        ).status_code
        == 405
    )


# Scan types of many sessions.


def test_the_scan_types_of_sessions_come_from_one_search_per_type(fake, signed_in):
    fake.scans["E00"] = [
        {"ID": "1", "type": "T1", "series_description": "T1 MPRAGE"},
        {"ID": "2", "type": "", "series_description": "Localizer"},
    ]
    fake.scans["E02"] = [{"ID": "1", "type": "T1", "series_description": "T1"}]
    fake.scans["E01"] = [{"ID": "4", "type": "CHEST", "series_description": "Chest"}]
    found = run(views.scan_types(viewer(), ["E00", "E01", "E02"]))
    assert found == {
        "types": [
            {"type": "T1", "sessions": 2, "scans": 2},
            {"type": "CHEST", "sessions": 1, "scans": 1},
            {"type": "Localizer", "sessions": 1, "scans": 1},
        ],
        "partial": [],
    }
    fake.broken.add(CT)
    assert run(views.scan_types(viewer(), ["E00", "E01"]))["partial"] == [CT]
    client = signed_in("alice")
    answer = client.post("/api/sessions/scan-types", json={"ids": ["E00"]})
    assert {t["type"] for t in answer.json()["types"]} == {"T1", "Localizer"}
