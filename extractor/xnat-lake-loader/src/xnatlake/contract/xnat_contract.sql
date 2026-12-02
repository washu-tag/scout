-- The XNAT 1.x data contract: the only SQL that knows XNAT's table layout.
--
-- Views in schema `scout`. The loader reads only these views, as a role that can read nothing else.
-- Applied by `python -m xnatlake.contract install` as the database owner; re-runnable. The reader role
-- is created by whoever owns the database cluster, and the installer grants it these views.
CREATE SCHEMA IF NOT EXISTS scout;

CREATE OR REPLACE VIEW scout.contract_version AS SELECT '2.1'::text AS version;

-- Projects. `accessibility` is XNAT's own rule (Permissions.getProjectAccess): public when guest can read
-- the project's subjects, protected when guest can read only the project record, otherwise private.
CREATE OR REPLACE VIEW scout.projects AS
SELECT p.id AS project, p.secondary_id, p.name, p.description, p.keywords,
       inv.firstname AS pi_firstname, inv.lastname AS pi_lastname,
       CASE WHEN g.subjects THEN 'public' WHEN g.project THEN 'protected' ELSE 'private' END AS accessibility,
       md.insert_date AS inserted, md.row_last_modified AS last_modified
FROM xnat_projectdata p
LEFT JOIN xnat_investigatordata inv ON inv.xnat_investigatordata_id = p.pi_xnat_investigatordata_id
LEFT JOIN xnat_projectdata_meta_data md ON md.meta_data_id = p.projectdata_info
LEFT JOIN LATERAL (
    SELECT bool_or(fm.field = 'xnat:subjectData/project') AS subjects, bool_or(fm.field = 'xnat:projectData/ID') AS project
    FROM xdat_field_mapping fm
    JOIN xdat_field_mapping_set fs ON fm.xdat_field_mapping_set_xdat_field_mapping_set_id = fs.xdat_field_mapping_set_id
    JOIN xdat_element_access e ON fs.permissions_allow_set_xdat_elem_xdat_element_access_id = e.xdat_element_access_id
    JOIN xdat_user u ON u.xdat_user_id = e.xdat_user_xdat_user_id
    WHERE u.login = 'guest' AND fm.read_element = 1 AND fm.field_value = p.id
      AND fm.field IN ('xnat:subjectData/project', 'xnat:projectData/ID')) g ON TRUE;

-- Image sessions (one per XNAT image session; assessors and other experiments are not here).
CREATE OR REPLACE VIEW scout.sessions AS
SELECT x.id AS session_id, x.project, x.label, sa.subject_id, x.date, x.time::text AS time,
       me.element_name AS xsi_type, i.modality, i.session_type, x.visit_id, x.note,
       i.uid AS study_instance_uid, i.dcmaccessionnumber AS accession_number, i.study_id AS dicom_study_id,
       i.scanner_manufacturer, i.scanner_model, mr.fieldstrength AS field_strength,
       md.status, md.insert_date AS inserted, md.row_last_modified AS last_modified
FROM xnat_experimentdata x
JOIN xnat_imagesessiondata i ON i.id = x.id
JOIN xnat_subjectassessordata sa ON sa.id = x.id
JOIN xdat_meta_element me ON me.xdat_meta_element_id = x.extension
LEFT JOIN xnat_mrsessiondata mr ON mr.id = x.id
LEFT JOIN xnat_experimentdata_meta_data md ON md.meta_data_id = x.experimentdata_info;

-- Every project a session appears in, with its label there: the owning project, then each share.
CREATE OR REPLACE VIEW scout.session_projects AS
SELECT x.id AS session_id, x.project, x.label, FALSE AS shared
FROM xnat_experimentdata x JOIN xnat_imagesessiondata i ON i.id = x.id
UNION ALL
SELECT sh.sharing_share_xnat_experimentda_id, sh.project, sh.label, TRUE
FROM xnat_experimentdata_share sh JOIN xnat_imagesessiondata i ON i.id = sh.sharing_share_xnat_experimentda_id;

CREATE OR REPLACE VIEW scout.scans AS
SELECT c.image_session_id AS session_id, c.id AS scan_id, me.element_name AS xsi_type,
       c.uid AS series_instance_uid, c.type, c.series_description, c.series_class, c.quality, c.note, c.frames,
       c.modality, c.scanner_manufacturer, c.scanner_model, c.bodypartexamined AS body_part,
       c.protocolname AS protocol_name, c.start_date, c.starttime::text AS start_time,
       md.row_last_modified AS last_modified
FROM xnat_imagescandata c
JOIN xdat_meta_element me ON me.xdat_meta_element_id = c.extension
LEFT JOIN xnat_imagescandata_meta_data md ON md.meta_data_id = c.imagescandata_info;

-- Resources: `uri` is the catalog file's path on the archive mount; file counts and sizes are XNAT's.
CREATE OR REPLACE VIEW scout.scan_resources AS
SELECT c.image_session_id AS session_id, c.id AS scan_id, a.label, r.format, r.content,
       a.file_count, a.file_size, r.uri
FROM xnat_abstractresource a
JOIN xnat_resource r ON r.xnat_abstractresource_id = a.xnat_abstractresource_id
JOIN xnat_imagescandata c ON c.xnat_imagescandata_id = a.xnat_imagescandata_xnat_imagescandata_id;

CREATE OR REPLACE VIEW scout.session_resources AS
SELECT er.xnat_experimentdata_id AS session_id, a.label, r.format, r.content, a.file_count, a.file_size, r.uri
FROM xnat_experimentdata_resource er
JOIN xnat_abstractresource a ON a.xnat_abstractresource_id = er.xnat_abstractresource_xnat_abstractresource_id
JOIN xnat_resource r ON r.xnat_abstractresource_id = a.xnat_abstractresource_id;

CREATE OR REPLACE VIEW scout.subjects AS
SELECT s.id AS subject_id, s.project, s.label, d.gender, d.yob, d.dob,
       md.status, md.insert_date AS inserted, md.row_last_modified AS last_modified
FROM xnat_subjectdata s
LEFT JOIN xnat_demographicdata d ON d.xnat_abstractdemographicdata_id = s.demographics_xnat_abstractdemographicdata_id
LEFT JOIN xnat_subjectdata_meta_data md ON md.meta_data_id = s.subjectdata_info;

CREATE OR REPLACE VIEW scout.subject_projects AS
SELECT id AS subject_id, project, label, FALSE AS shared FROM xnat_subjectdata
UNION ALL
SELECT subject_id, project, label, TRUE FROM xnat_projectparticipant;

-- Read grants as XNAT stores them, one row per user (direct or through a group), data type and field.
CREATE OR REPLACE VIEW scout.read_grants AS
SELECT u.login, (u.enabled = 1) AS enabled, e.element_name, fm.field, fm.field_value,
       grp.id AS group_id, grp.displayname AS group_name
FROM xdat_field_mapping fm
JOIN xdat_field_mapping_set fs ON fm.xdat_field_mapping_set_xdat_field_mapping_set_id = fs.xdat_field_mapping_set_id
JOIN xdat_element_access e ON fs.permissions_allow_set_xdat_elem_xdat_element_access_id = e.xdat_element_access_id
LEFT JOIN xdat_usergroup grp ON e.xdat_usergroup_xdat_usergroup_id = grp.xdat_usergroup_id
LEFT JOIN xdat_user_groupid gi ON grp.id = gi.groupid
JOIN xdat_user u ON u.xdat_user_id = coalesce(e.xdat_user_xdat_user_id, gi.groups_groupid_xdat_user_xdat_user_id)
WHERE fm.read_element = 1;

-- One row per project, login, data type and kind (owned or shared) of read grant, for enabled users and
-- guest (public projects). A site-wide grant (`*`) is its own branch, expanded to every project.
CREATE OR REPLACE VIEW scout.project_grants AS
WITH g AS (
    SELECT login, element_name, field_value, (field LIKE '%/sharing/share/project') AS shared,
           coalesce(group_name, 'direct') AS via
    FROM scout.read_grants
    WHERE (enabled OR login = 'guest') AND field ~ '/(sharing/share/)?project$')
SELECT field_value AS project, login, element_name, shared, via FROM g WHERE field_value <> '*'
UNION ALL
SELECT p.id, g.login, g.element_name, g.shared, g.via FROM g CROSS JOIN xnat_projectdata p WHERE g.field_value = '*';

-- How an XNAT login is known to an identity provider (OpenID and similar), when it has been linked.
CREATE OR REPLACE VIEW scout.user_logins AS
SELECT xdat_username AS login, auth_method, auth_method_id, auth_user, enabled
FROM xhbm_xdat_user_auth;

-- Change feeds. A row means "this unit may have changed at changed_at". XNAT stamps an edit on the
-- changed row's own *_meta_data row only, and records deletes in *_history tables, so each feed is the
-- union of both. Timestamps come from XNAT's JVM clock at save time, not commit time: readers re-read an
-- overlap. Filters on changed_at are pushed into every branch.
CREATE OR REPLACE VIEW scout.session_changes AS
SELECT x.id AS session_id, m.row_last_modified AS changed_at FROM xnat_experimentdata x
    JOIN xnat_experimentdata_meta_data m ON m.meta_data_id = x.experimentdata_info
UNION ALL SELECT c.image_session_id, m.row_last_modified FROM xnat_imagescandata c
    JOIN xnat_imagescandata_meta_data m ON m.meta_data_id = c.imagescandata_info
UNION ALL SELECT c.image_session_id, m.row_last_modified FROM xnat_abstractresource a
    JOIN xnat_abstractresource_meta_data m ON m.meta_data_id = a.abstractresource_info
    JOIN xnat_imagescandata c ON c.xnat_imagescandata_id = a.xnat_imagescandata_xnat_imagescandata_id
UNION ALL SELECT er.xnat_experimentdata_id, m.row_last_modified FROM xnat_experimentdata_resource er
    JOIN xnat_abstractresource a ON a.xnat_abstractresource_id = er.xnat_abstractresource_xnat_abstractresource_id
    JOIN xnat_abstractresource_meta_data m ON m.meta_data_id = a.abstractresource_info
UNION ALL SELECT sh.sharing_share_xnat_experimentda_id, m.row_last_modified FROM xnat_experimentdata_share sh
    JOIN xnat_experimentdata_share_meta_data m ON m.meta_data_id = sh.experimentdata_share_info
UNION ALL SELECT id, change_date FROM xnat_experimentdata_history
UNION ALL SELECT image_session_id, change_date FROM xnat_imagescandata_history
UNION ALL SELECT sharing_share_xnat_experimentda_id, change_date FROM xnat_experimentdata_share_history
UNION ALL SELECT c.image_session_id, h.change_date FROM xnat_abstractresource_history h
    JOIN xnat_imagescandata c ON c.xnat_imagescandata_id = h.xnat_imagescandata_xnat_imagescandata_id;

CREATE OR REPLACE VIEW scout.subject_changes AS
SELECT s.id AS subject_id, m.row_last_modified AS changed_at FROM xnat_subjectdata s
    JOIN xnat_subjectdata_meta_data m ON m.meta_data_id = s.subjectdata_info
UNION ALL SELECT p.subject_id, m.row_last_modified FROM xnat_projectparticipant p
    JOIN xnat_projectparticipant_meta_data m ON m.meta_data_id = p.projectparticipant_info
UNION ALL SELECT s.id, m.row_last_modified FROM xnat_subjectdata s
    JOIN xnat_abstractdemographicdata d ON d.xnat_abstractdemographicdata_id = s.demographics_xnat_abstractdemographicdata_id
    JOIN xnat_abstractdemographicdata_meta_data m ON m.meta_data_id = d.abstractdemographicdata_info
UNION ALL SELECT id, change_date FROM xnat_subjectdata_history
UNION ALL SELECT subject_id, change_date FROM xnat_projectparticipant_history;

-- The database clock, for watermarks.
CREATE OR REPLACE VIEW scout.clock AS SELECT localtimestamp AS now;
