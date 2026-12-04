"""The loader against a real XNAT, Trino and OPA. The tests share one XNAT and one lake and run in
the order written: each builds on the state the ones before it left.
"""

import os
import subprocess
import sys

import psycopg
import pytest
import trino
from psycopg import sql

import fixture
from fixture import XNAT, call, share
from harness import XNAT_OWNER_DSN, as_user, lake, rows_written, sync, versions

ARCHIVE = "/data/xnat/archive"


@pytest.fixture(scope="module", autouse=True)
def xnat():
    fixture.build()


@pytest.fixture(scope="module")
def xnat_db():
    """XNAT's database as its owner, which sees what the loader's reader role may not."""
    with psycopg.connect(XNAT_OWNER_DSN, autocommit=True) as con:
        yield con


def count(table: str, where: str = "TRUE") -> int:
    return lake(f"SELECT count(*) FROM {table} WHERE {where}")[0][0]


def test_contract_installs_as_the_owner_and_checks_as_the_reader(xnat_db):
    reader = sql.Identifier(os.environ["XNAT_DB_USER"])
    password = sql.Literal(os.environ["XNAT_DB_PASSWORD"])
    xnat_db.execute(
        sql.SQL("CREATE ROLE {} LOGIN PASSWORD {}").format(reader, password)
    )
    xnat_db.execute(
        sql.SQL("CREATE DATABASE {}").format(sql.Identifier(os.environ["DB_NAME"]))
    )

    contract = [sys.executable, "-m", "xnatlake.contract"]
    owner = {**os.environ, "XNAT_DB_USER": "xnat", "XNAT_DB_PASSWORD": "xnat"}
    subprocess.run([*contract, "install"], env=owner, check=True)
    subprocess.run([*contract, "check"], check=True)


def test_first_sync_copies_everything(xnat_db):
    def in_xnat(table):
        return xnat_db.execute(f"SELECT count(*) FROM {table}").fetchone()[0]

    expected = {
        "research.subjects": in_xnat("xnat_subjectdata"),
        "research.studies": in_xnat("xnat_imagesessiondata"),
        "research.series": in_xnat("xnat_imagescandata"),
        "research.series_headers": in_xnat("xnat_resource WHERE format = 'DICOM'"),
        "access.scopes": in_xnat("xnat_projectdata"),
        "access.scope_items": in_xnat("xnat_experimentdata_share")
        + in_xnat("xnat_projectparticipant"),
    }
    assert expected == {
        "research.subjects": 10,
        "research.studies": 21,
        "research.series": 51,
        "research.series_headers": 50,
        "access.scopes": 6,
        "access.scope_items": 7,
    }

    sync("incremental")

    assert {table: count(table) for table in expected} == expected
    assert count("research.series_headers", "parse_status <> 'ok'") == 0
    no_uid = lake(
        "SELECT xnat_label FROM research.studies WHERE study_instance_uid IS NULL"
    )
    assert no_uid == [["S05_NOUID"]]
    same_uid = lake(
        f"""SELECT xnat_label FROM research.studies
            WHERE study_instance_uid = '{fixture.uid("S06_CT")}' ORDER BY 1"""
    )
    assert same_uid == [["S06_CT"], ["S08_CT"]]


@pytest.fixture(scope="module")
def keys():
    """One change of each kind in XNAT, then an incremental run. Returns each session's lake key by the
    label it had before the changes."""
    keys = dict(lake("SELECT xnat_label, study_key FROM research.studies"))
    priva, privb = "/data/projects/PRIVA/subjects", "/data/projects/PRIVB/subjects"

    s07_mr = priva + "/S07/experiments/S07_MR"
    call("PUT", s07_mr + "/scans/1", params={"quality": "unusable"})
    scan = {"xsiType": "xnat:mrScanData", "type": "T1", "modality": "MR"}
    call("PUT", s07_mr + "/scans/9", params=scan)
    call("DELETE", s07_mr + "/scans/2", params={"removeFiles": "true"})

    share("PRIVA", "S07", "PRIVC", "S07_CT")
    call("DELETE", priva + "/S06/experiments/S06_MR/projects/PRIVC")
    relabel = {"label": "S05_CT_RELABELED"}
    call("PUT", priva + "/S05/experiments/S05_CT", params=relabel)
    remove_files = {"removeFiles": "true"}
    call("DELETE", privb + "/S08/experiments/S08_MR", params=remove_files)

    new = "/data/projects/PRIVC/subjects/NEW_SUBJ"
    call("PUT", new, params={"gender": "male", "yob": "1980"})
    session = {"xsiType": "xnat:mrSessionData", "date": "2026-11-30"}
    call("PUT", new + "/experiments/NEW_SESS", params=session)
    call("PUT", new + "/experiments/NEW_SESS/scans/1", params=scan)

    no_email = {"sendemail": "false"}
    call("PUT", "/data/projects/PRIVB/users/member/owner", params=no_email)
    call("DELETE", "/data/projects/PROT/users/member/member")
    call("PUT", "/data/projects/PRIVD/accessibility/public")

    # A move: the subject is shared into the new project, then the session's owner changes.
    call("PUT", privb + "/S09/projects/PRIVC")
    move = {"primary": "true", "label": "S09_MR"}
    call("PUT", privb + "/S09/experiments/S09_MR/projects/PRIVC", params=move)

    s01_mr = "/data/projects/PUB/subjects/S01/experiments/S01_MR"
    extra_file = s01_mr + "/scans/1/resources/DICOM/files/zz_extra.txt"
    call("PUT", extra_file, params={"inbody": "true"}, data=b"extra")

    sync("incremental")
    return keys


def test_scan_edited(keys):
    quality = lake(
        f"SELECT xnat_quality FROM research.series WHERE series_key = '{keys['S07_MR']}/1'"
    )
    assert quality == [["unusable"]]


def test_scan_added(keys):
    assert count("research.series", f"series_key = '{keys['S07_MR']}/9'") == 1


def test_scan_deleted(keys):
    for table in ("research.series", "research.series_headers"):
        assert count(table, f"series_key = '{keys['S07_MR']}/2'") == 0


def test_session_shared(keys):
    item = f"item_kind = 'study' AND item_key = '{keys['S07_CT']}'"
    assert count("access.scope_items", f"{item} AND scope_id = 'PRIVC'") == 1


def test_session_unshared(keys):
    item = f"item_kind = 'study' AND item_key = '{keys['S06_MR']}'"
    assert count("access.scope_items", item) == 0


def test_session_relabeled(keys):
    label = lake(
        f"SELECT xnat_label FROM research.studies WHERE study_key = '{keys['S05_CT']}'"
    )
    assert label == [["S05_CT_RELABELED"]]
    assert_headers_point_into(
        keys["S05_CT"], f"{ARCHIVE}/PRIVA/arc001/S05_CT_RELABELED/"
    )


def test_session_deleted(keys):
    for table in ("research.studies", "research.series", "research.series_headers"):
        assert count(table, f"study_key = '{keys['S08_MR']}'") == 0


def test_subject_and_session_created():
    created = lake(
        """SELECT count(*) FROM research.studies s
           JOIN research.series r USING (study_key) JOIN research.subjects j USING (subject_key)
           WHERE s.xnat_label = 'NEW_SESS' AND j.xnat_label = 'NEW_SUBJ' AND s.access_scope = 'PRIVC'"""
    )
    assert created == [[1]]


def test_member_added():
    grants = "access.scope_members"
    assert count(grants, "username = 'owner' AND scope_id = 'PRIVB'") > 0


def test_member_removed():
    grants = "access.scope_members"
    assert count(grants, "username = 'member' AND scope_id = 'PROT'") == 0


def test_project_made_public():
    assert count("access.scope_members", "username = '*' AND scope_id = 'PRIVD'") > 0
    public = "scope_id = 'PRIVD' AND accessibility = 'public'"
    assert count("access.scopes", public) == 1


def test_session_moved_to_another_project(keys):
    for table in ("research.studies", "research.series", "research.series_headers"):
        scopes = lake(
            f"SELECT DISTINCT access_scope FROM {table} WHERE study_key = '{keys['S09_MR']}'"
        )
        assert scopes == [["PRIVC"]]
    assert_headers_point_into(keys["S09_MR"], f"{ARCHIVE}/PRIVC/arc001/S09_MR/")


def test_file_added_to_a_scan(keys):
    series = lake(
        f"""SELECT r.instance_count, h.files_revision = r.files_revision
            FROM research.series r JOIN research.series_headers h USING (series_key)
            WHERE series_key = '{keys['S01_MR']}/1'"""
    )
    assert series == [[3, True]]


def assert_headers_point_into(study_key: str, folder: str):
    """Every header row of the session names a file that exists in the folder XNAT now keeps it in."""
    files = lake(
        f"SELECT source_file FROM research.series_headers WHERE study_key = '{study_key}'"
    )
    assert files
    for [file] in files:
        assert file.startswith(folder) and os.path.isfile(file)


@pytest.mark.parametrize("user", ["admin", "guest", *fixture.USERS])
def test_user_reads_what_xnat_lets_them_read(user, xnat_db):
    """Sessions and shares against XNAT's own access function; subjects and projects against what its
    REST API lists for the user."""
    allowed = {
        (row[0], row[1], row[2])
        for xsi_type in ("xnat:mrSessionData", "xnat:ctSessionData")
        for row in xnat_db.execute(
            """SELECT id, project, shared
               FROM data_type_fns_get_all_accessible_expts_of_type(%s, %s) WHERE can_read""",
            (user, xsi_type),
        )
    }
    sessions = {"xnat:" + i for i, _, _ in allowed}
    assert sessions

    def first_column(rows):
        return {row[0] for row in rows}

    studies = as_user(user, "SELECT study_key FROM research.studies")
    assert first_column(studies) == sessions
    for table in ("research.series", "research.series_headers"):
        everyone = lake(f"SELECT DISTINCT study_key FROM {table}")
        mine = as_user(user, f"SELECT DISTINCT study_key FROM {table}")
        assert first_column(mine) == first_column(everyone) & sessions

    shares = as_user(
        user,
        "SELECT item_key, scope_id FROM access.scope_items WHERE item_kind = 'study'",
    )
    shared = {("xnat:" + i, project) for i, project, shared in allowed if shared}
    assert {(key, scope) for key, scope in shares} == shared

    rest = fixture.client(None if user == "guest" else user)

    def listed(path):
        r = rest.get(XNAT + path, params={"format": "json", "columns": "ID"})
        r.raise_for_status()
        return {row["ID"] for row in r.json()["ResultSet"]["Result"]}

    subjects = as_user(user, "SELECT subject_key FROM research.subjects")
    assert first_column(subjects) == {"xnat:" + i for i in listed("/data/subjects")}
    projects = as_user(user, "SELECT scope_id FROM access.scopes")
    assert first_column(projects) == listed("/data/projects")


def test_user_scout_does_not_know_is_refused():
    with pytest.raises(trino.exceptions.TrinoUserError) as refused:
        as_user("stranger", "SELECT count(*) FROM research.studies")
    assert refused.value.error_name == "PERMISSION_DENIED"


@pytest.mark.parametrize("table", ["studies$history", "studies$partitions"])
def test_metadata_tables_are_closed_to_users(table):
    with pytest.raises(trino.exceptions.TrinoUserError) as refused:
        as_user("owner", f'SELECT count(*) FROM research."{table}"')
    assert refused.value.error_name == "PERMISSION_DENIED"


def denied(user: str, sql: str, zone: str | None) -> bool:
    with pytest.raises(trino.exceptions.TrinoUserError) as error:
        as_user(user, sql, zone)
    return error.value.error_name == "PERMISSION_DENIED"


@pytest.fixture(scope="module")
def clinical_table():
    lake("CREATE SCHEMA IF NOT EXISTS delta.clinic")
    lake("CREATE TABLE IF NOT EXISTS delta.clinic.notes AS SELECT 1 AS id")
    return "clinic.notes"


def test_a_connection_reads_one_zone(clinical_table):
    studies = "SELECT count(*) FROM research.studies"
    notes = f"SELECT count(*) FROM {clinical_table}"
    assert as_user("owner", notes, zone="clinical") == [[1]]
    assert denied("owner", studies, zone="clinical")
    for research in (None, "research"):
        assert as_user("owner", studies, research)[0][0] > 0
        assert denied("owner", notes, research)
    assert denied("owner", studies, zone="elsewhere")
    assert denied("owner", notes, zone="elsewhere")


@pytest.mark.parametrize("zone", [None, "clinical"])
def test_no_query_reads_two_zones(clinical_table, zone):
    both = f"SELECT count(*) FROM research.studies, {clinical_table}"
    assert denied("owner", both, zone)


def test_a_connection_lists_its_own_zone(clinical_table):
    def schemas(zone):
        return {row[0] for row in as_user("owner", "SHOW SCHEMAS FROM delta", zone)}

    assert {"research", "access"} <= schemas(None)
    assert "clinic" not in schemas(None)
    assert "clinic" in schemas("clinical")
    assert not {"research", "access"} & schemas("clinical")


def test_reconcile_removes_a_session_deleted_in_xnat(keys):
    s10_ct = "/data/projects/PRIVD/subjects/S10/experiments/S10_CT"
    call("DELETE", s10_ct, params={"removeFiles": "true"})

    written = rows_written(sync("reconcile"))

    assert count("research.studies", f"study_key = '{keys['S10_CT']}'") == 0
    # Only the deleted session's rows: anything else is a change the incremental run missed.
    assert written == {
        "research/studies": 1,
        "research/series": 2,
        "research/series_headers": 2,
    }


def test_reconcile_finds_no_drift():
    assert rows_written(sync("reconcile")) == {}


def test_idle_incremental_writes_nothing():
    before = versions()
    assert rows_written(sync("incremental")) == {}
    assert versions() == before


def test_a_change_loads_while_the_write_capable_trino_is_down(keys):
    scan = "/data/projects/PRIVA/subjects/S07/experiments/S07_MR/scans/1"
    call("PUT", scan, params={"quality": "questionable"})

    sync("incremental", trino_up=False)

    quality = lake(
        f"SELECT xnat_quality FROM research.series WHERE series_key = '{keys['S07_MR']}/1'"
    )
    assert quality == [["questionable"]]


def test_a_reconcile_fails_while_the_write_capable_trino_is_down():
    with pytest.raises(ConnectionRefusedError):
        sync("reconcile", trino_up=False)
    sync("reconcile")
