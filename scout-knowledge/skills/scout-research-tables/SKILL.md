---
name: scout-research-tables
description: The research tables a site copies from XNAT (research.studies, research.series, research.series_headers, research.subjects, access.scopes), with their columns, joins and how to count studies. Use for any question about XNAT sessions, scans, subjects or projects, or about DICOM header values such as scanner model or slice thickness.
---

# Research tables (XNAT)

Some sites copy their XNAT archive into the lake. These tables live outside the default schema, so write the schema: `research.studies`, not `studies`. If a query fails because the table does not exist, this site has no research tables: say so, and don't retry.

## Tables

- **`research.studies`**: one row per XNAT image session. `study_key` (the row's key, `xnat:<session ID>`), `study_instance_uid`, `accession_number`, `study_date`, `modalities` (array), `series_count`, `instance_count`, `manufacturer`, `manufacturer_model`, `subject_key`, `access_scope` (the XNAT project), `xnat_label`, `xnat_session_id`.
- **`research.series`**: one row per scan. `series_key`, `study_key`, `series_instance_uid`, `modality`, `series_description`, `body_part_examined`, `protocol_name`, `series_date`, `instance_count`, `size_bytes`, `access_scope`.
- **`research.series_headers`**: DICOM header values read from one file of each series, where `parse_status = 'ok'`. `series_key`, `study_key`, `modality`, `series_description`, `protocol_name`, `body_part_examined`, `manufacturer`, `manufacturer_model`, `station_name`, `institution_name`, `image_type` (array), `rows`, `columns`, `slice_thickness`, `pixel_spacing` (array), `kvp`, `convolution_kernel` (array), `magnetic_field_strength`, `repetition_time`, `echo_time`, `flip_angle`, `contrast_bolus_agent`, `patient_age`, `patient_sex`.
- **`research.subjects`**: one row per XNAT subject. `subject_key`, `xnat_label`, `gender`, `yob`, `access_scope`.
- **`access.scopes`**: one row per XNAT project. `scope_id` (matches `access_scope`), `name`, `description`, `pi`, `accessibility`.

Join series and headers to studies on `study_key`, headers to series on `series_key`, and studies to subjects on `subject_key`.

## Research tables and report tables are separate pools of data

Reports are identified; an XNAT archive is usually de-identified, so its accession numbers, UIDs and dates may have been replaced and are not expected to match a report's. Never join `research.*` tables to report tables. If asked to, say that these tables hold nothing that links the two.

## A row is a stored copy, not a study

XNAT can hold the same DICOM study in more than one session (for example in two projects), and a session can have no UID. So:

- "How many studies / exams?" → `COUNT(DISTINCT study_instance_uid)`. "How many series?" → `COUNT(DISTINCT series_instance_uid)`.
- "How many sessions / stored copies?" → `COUNT(*)`.
- Say which one you counted.

Each user sees only the projects XNAT lets them read, so counts are of what this user can access.
