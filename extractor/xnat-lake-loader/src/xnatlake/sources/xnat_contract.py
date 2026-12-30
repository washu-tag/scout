"""XNAT 1.x source: reads XNAT's Postgres through the data contract views in schema `scout`
(contract/xnat_contract.sql), as a role that can read nothing else.

Feeds:
- sessions: studies, series (resources rolled up) and session shares; one change unit per image session.
- subjects: subjects and subject shares; one unit per subject.
Snapshots, recomputed every cycle: scopes (projects) and scope_members (read grants).

Units travel as lake keys (`xnat:<id>`).
"""

import pyarrow as pa

from .. import scratch
from ..tables import (
    SCOPE_MEMBERS,
    SCOPES,
    SERIES,
    SESSION_SHARES,
    STUDIES,
    SUBJECT_SHARES,
    SUBJECTS,
)
from .base import Feed

CONTRACT_VERSION = "2.1"


def _lit(value: str) -> str:
    return "'" + value.replace("'", "''") + "'"


def _pg_array(ids: list[str]) -> str:
    quoted = ",".join(
        '"' + i.replace("\\", "\\\\").replace('"', '\\"') + '"' for i in ids
    )
    return _lit("{" + quoted + "}") + "::text[]"


def _id(key: str) -> str:
    return key.split(":", 1)[1]


class XnatContractSource:
    name = "xnat"

    def __init__(
        self, dsn: str, auth_method: str | None = None, auth_provider: str | None = None
    ):
        """`auth_method` and `auth_provider` name the identity provider link (XNAT's auth method and
        provider id) whose usernames grants are published under. Without them, grants are published
        under XNAT logins, which is only right when the lake's users sign in with those.
        """
        self.con = scratch.connect()
        self.con.execute("INSTALL postgres; LOAD postgres")
        # ATTACH takes no bound parameters; the connection string is the deployment's, quoted by _lit.
        # nosemgrep: python.sqlalchemy.security.sqlalchemy-execute-raw-query.sqlalchemy-execute-raw-query, python.lang.security.audit.formatted-sql-query.formatted-sql-query
        self.con.execute(f"ATTACH {_lit(dsn)} AS x (TYPE postgres, READ_ONLY)")
        self.auth_method, self.auth_provider = auth_method, auth_provider
        version = (
            self.q("SELECT version FROM scout.contract_version").column(0)[0].as_py()
        )
        if version != CONTRACT_VERSION:
            raise RuntimeError(
                f"XNAT contract version {version}; this loader reads {CONTRACT_VERSION}"
            )

    def q(self, sql: str) -> pa.Table:
        return self.con.sql(
            "SELECT * FROM postgres_query('x', $1)", params=[sql]
        ).to_arrow_table()

    def _changed_units(
        self,
        changes: str,
        base: str,
        col: str,
        since: str | None,
        after: str | None,
        limit: int,
    ) -> list[str]:
        conds = [f"{col} IS NOT NULL"]
        if since is not None:
            conds.append(f"changed_at > {_lit(since)}::timestamp")
        if after is not None:
            conds.append(f"{col} > {_lit(_id(after))}")
        sql = (
            f"SELECT DISTINCT {col} FROM scout.{changes if since is not None else base} "
            f"WHERE {' AND '.join(conds)} ORDER BY {col} LIMIT {int(limit)}"
        )
        return ["xnat:" + v for v in self.q(sql).column(0).to_pylist()]

    def _watermark(self, changes: str, since: str | None) -> str | None:
        where = "" if since is None else f"WHERE changed_at > {_lit(since)}::timestamp"
        return (
            self.q(f"SELECT max(changed_at)::text FROM scout.{changes} {where}")
            .column(0)[0]
            .as_py()
        )

    def _all_units(self, base: str, col: str) -> pa.Table:
        return self.q(f"SELECT 'xnat:' || {col} AS unit FROM scout.{base}")

    def _sessions(self, keys: list[str]) -> dict[str, pa.Table]:
        ids = _pg_array([_id(k) for k in keys])
        c = self.con
        c.register(
            "st", self.q(f"SELECT * FROM scout.sessions WHERE session_id = ANY({ids})")
        )
        c.register(
            "sc", self.q(f"SELECT * FROM scout.scans WHERE session_id = ANY({ids})")
        )
        c.register(
            "res",
            self.q(f"SELECT * FROM scout.scan_resources WHERE session_id = ANY({ids})"),
        )
        c.register(
            "sres",
            self.q(
                f"SELECT * FROM scout.session_resources WHERE session_id = ANY({ids})"
            ),
        )
        c.register(
            "sh",
            self.q(
                f"SELECT * FROM scout.session_projects WHERE shared AND session_id = ANY({ids})"
            ),
        )
        series = c.sql(
            """
            WITH r AS (
              SELECT session_id, scan_id,
                     list(struct_pack(label, format, content, file_count, file_size, uri) ORDER BY label) AS resources,
                     CAST(sum(file_count) FILTER (WHERE format = 'DICOM') AS BIGINT) AS instance_count,
                     sum(file_size)::BIGINT AS size_bytes,
                     min(regexp_replace(uri, '/[^/]*$', '')) FILTER (WHERE format = 'DICOM') AS files_location,
                     md5(string_agg(concat_ws('|', label, file_count, file_size), ';' ORDER BY label)
                         FILTER (WHERE format = 'DICOM')) AS files_revision
              FROM res GROUP BY ALL)
            SELECT 'xnat:' || sc.session_id || '/' || sc.scan_id AS series_key, 'xnat:' || sc.session_id AS study_key,
                   'xnat' AS source, sc.series_instance_uid, st.study_instance_uid,
                   st.project AS access_scope, st.xsi_type AS access_type,
                   sc.modality, sc.series_description, sc.body_part AS body_part_examined, sc.protocol_name,
                   sc.start_date AS series_date, sc.start_time AS series_time,
                   sc.scanner_manufacturer AS manufacturer, sc.scanner_model AS manufacturer_model, sc.frames,
                   r.instance_count, r.size_bytes, r.files_location, r.files_revision, r.resources,
                   sc.session_id AS xnat_session_id, sc.scan_id AS xnat_scan_id, sc.xsi_type AS xnat_scan_data_type,
                   sc.type AS xnat_scan_type, sc.quality AS xnat_quality, sc.note AS xnat_note,
                   sc.series_class AS xnat_series_class, sc.last_modified AS xnat_modified
            FROM sc JOIN st USING (session_id) LEFT JOIN r USING (session_id, scan_id)"""
        ).to_arrow_table()
        c.register("series", series)
        studies = c.sql(
            """
            WITH m AS (SELECT study_key, list(DISTINCT modality ORDER BY modality) FILTER (WHERE modality IS NOT NULL) AS modalities,
                              count(*) AS series_count, sum(instance_count)::BIGINT AS instance_count
                       FROM series GROUP BY 1),
                 r AS (SELECT session_id, list(struct_pack(label, format, content, file_count, file_size, uri) ORDER BY label) AS resources
                       FROM sres GROUP BY 1)
            SELECT 'xnat:' || st.session_id AS study_key, 'xnat' AS source, st.study_instance_uid,
                   st.accession_number, st.dicom_study_id, st.date AS study_date, st.time AS study_time,
                   m.modalities, m.series_count, m.instance_count,
                   st.scanner_manufacturer AS manufacturer, st.scanner_model AS manufacturer_model, st.field_strength,
                   'xnat:' || st.subject_id AS subject_key, st.project AS access_scope, st.xsi_type AS access_type,
                   st.session_id AS xnat_session_id, st.label AS xnat_label, st.subject_id AS xnat_subject_id,
                   st.modality AS xnat_modality, st.session_type AS xnat_session_type, st.visit_id AS xnat_visit_id,
                   st.note AS xnat_note, st.status AS xnat_status, st.inserted AS xnat_inserted,
                   st.last_modified AS xnat_modified, r.resources
            FROM st LEFT JOIN m ON m.study_key = 'xnat:' || st.session_id
            LEFT JOIN r USING (session_id)"""
        ).to_arrow_table()
        shares = c.sql(
            """
            SELECT sh.project AS scope_id, 'study' AS item_kind, 'xnat:' || sh.session_id AS item_key,
                   sh.label AS item_label, st.xsi_type AS data_type, sh.session_id AS xnat_id
            FROM sh JOIN st USING (session_id)"""
        ).to_arrow_table()
        return {STUDIES.name: studies, SERIES.name: series, SESSION_SHARES.name: shares}

    def _subjects(self, keys: list[str]) -> dict[str, pa.Table]:
        ids = _pg_array([_id(k) for k in keys])
        self.con.register(
            "subj",
            self.q(f"SELECT * FROM scout.subjects WHERE subject_id = ANY({ids})"),
        )
        self.con.register(
            "ssh",
            self.q(
                f"SELECT * FROM scout.subject_projects WHERE shared AND subject_id = ANY({ids})"
            ),
        )
        subjects = self.con.sql(
            """
            SELECT 'xnat:' || subject_id AS subject_key, 'xnat' AS source, project AS access_scope,
                   'xnat:subjectData' AS access_type, subject_id AS xnat_subject_id, label AS xnat_label,
                   gender, yob, status AS xnat_status, inserted AS xnat_inserted, last_modified AS xnat_modified
            FROM subj"""
        ).to_arrow_table()
        shares = self.con.sql(
            """
            SELECT project AS scope_id, 'subject' AS item_kind, 'xnat:' || subject_id AS item_key, label AS item_label,
                   'xnat:subjectData' AS data_type, subject_id AS xnat_id
            FROM ssh"""
        ).to_arrow_table()
        return {SUBJECTS.name: subjects, SUBJECT_SHARES.name: shares}

    def sessions_feed(self) -> Feed:
        return Feed(
            "sessions",
            [STUDIES, SERIES, SESSION_SHARES],
            lambda since, after, limit: self._changed_units(
                "session_changes", "sessions", "session_id", since, after, limit
            ),
            self._sessions,
            lambda since: self._watermark("session_changes", since),
            lambda: self._all_units("sessions", "session_id"),
        )

    def feeds(self) -> list[Feed]:
        return [
            self.sessions_feed(),
            Feed(
                "subjects",
                [SUBJECTS, SUBJECT_SHARES],
                lambda since, after, limit: self._changed_units(
                    "subject_changes", "subjects", "subject_id", since, after, limit
                ),
                self._subjects,
                lambda since: self._watermark("subject_changes", since),
                lambda: self._all_units("subjects", "subject_id"),
            ),
        ]

    def _scope_members(self) -> pa.Table:
        """Read grants per project, username and data type. `*` is everyone (XNAT's guest). With an
        identity provider link configured, only linked accounts get rows, under the provider's username;
        an XNAT login is never matched by name."""
        if self.auth_method:
            link = f"l.auth_method = {_lit(self.auth_method)}"
            if self.auth_provider:
                link += f" AND l.auth_method_id = {_lit(self.auth_provider)}"
            user = "l.auth_user"
            join = f"LEFT JOIN scout.user_logins l ON l.login = g.login AND l.enabled AND {link}"
        else:
            user, join = "g.login", ""
        return self.q(
            f"""
            SELECT g.project AS scope_id,
                   CASE WHEN g.login = 'guest' THEN '*' ELSE {user} END AS username,
                   g.element_name AS data_type, min(g.login) AS xnat_login,
                   bool_or(NOT g.shared) AS owned, bool_or(g.shared) AS shared,
                   array_agg(DISTINCT g.via ORDER BY g.via) AS roles
            FROM scout.project_grants g {join}
            WHERE g.login = 'guest' OR {user} IS NOT NULL
            GROUP BY 1, 2, 3"""
        )

    def _scopes(self) -> pa.Table:
        self.con.register("p", self.q("SELECT * FROM scout.projects"))
        return self.con.sql(
            """
            SELECT project AS scope_id, 'xnat' AS source, coalesce(name, secondary_id, project) AS name,
                   secondary_id AS short_name, description, keywords,
                   nullif(concat_ws(' ', pi_firstname, pi_lastname), '') AS pi, accessibility,
                   inserted AS xnat_inserted
            FROM p"""
        ).to_arrow_table()

    def snapshots(self):
        return {SCOPES: self._scopes, SCOPE_MEMBERS: self._scope_members}

    def close(self):
        self.con.close()
