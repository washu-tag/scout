# Data Schema

Scout is backed by [Delta Lake](https://delta.io/) and [MinIO](https://min.io/) to store 
and manage HL7 radiology reports and other data and metadata. There is one main table that contains the report data,
along with several downstream tables that contain results derived from the primary table. These additional tables
are documented in {ref}`Downstream Tables <downstream_tables_ref>`. Below is a description of the report table schema
and the mapping of HL7 fields to the report table columns. Note that some fields are derived from others, and some fields
may not be directly mapped to HL7 fields.

(schema_table_ref)=
| Column Name                         | HL7 Report Field | Data Type       | Nullable | Description/Notes                                                                                                                                                                                                          |
|-------------------------------------|------------------|-----------------|----------|----------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------|
| `source_file`                       |                  | string          | No       | The location of the report file.                                                                                                                                                                                           |
| `updated`                           |                  | timestamp       | No       | Timestamp of the last content change to the report row in the Delta Lake. Re-ingesting a report whose extracted content is unchanged does not modify the row or this timestamp.                                            |
| `content_hash`                      | Derived          | string          | Yes      | SHA-256 over the JSON serialization of all extracted columns (everything except `updated` and `content_hash` itself). Used internally to skip merging unchanged reports on re-ingest. NULL for rows last written before this column existed; backfilled the next time the same `source_file` is re-ingested. Not propagated to downstream tables. |
| `message_control_id`                | MSH-10           | string          | Yes      | Unique identifier for the HL7 message.                                                                                                                                                                                     |
| `sending_facility`                  | MSH-4            | string          | Yes      | Facility that sent the HL7 message.                                                                                                                                                                                        |
| `version_id`                        | MSH-12           | string          | Yes      | HL7 version used in the message.                                                                                                                                                                                           |
| `message_dt`                        | MSH-7            | timestamp       | Yes      | Date and time the message was created.                                                                                                                                                                                     |
| `mpi`                               | PID-2            | string          | Yes      | Legacy MPI for patient.                                                                                                                                                                                                    |
| `birth_date`                        | PID-7            | date            | Yes      | Patient’s date of birth.                                                                                                                                                                                                   |
| `sex`                               | PID-8            | string          | Yes      | Patient’s gender.                                                                                                                                                                                                          |
| `race`                              | PID-10           | string          | Yes      | Patient’s race.                                                                                                                                                                                                            |
| `zip_or_postal_code`                | PID-11.5         | string          | Yes      | Patient’s ZIP or postal code.                                                                                                                                                                                              |
| `country`                           | PID-11.6         | string          | Yes      | Patient’s country.                                                                                                                                                                                                         |
| `ethnic_group`                      | PID-22           | string          | Yes      | Patient’s ethnicity.                                                                                                                                                                                                       |
| `patient_ids`                       | PID-3            | array of struct | Yes      | Structured representation of all patient identifiers. Patient ID columns are also created for each assigning authority (e.g., `epic_mrn`) or assigning facility. See {ref}`Patient IDs <patient_ids_ref>` for more detail. |
| `full_patient_name`                 | PID-5            | array of struct | Yes      | Structured representation of all available forms of the patient's name. See {ref}`Patient Name <patient_name_ref>` for more detail.                                                                                        |
| `patient_name`                      | PID-5            | string          | Yes      | Simple "FIRST LAST" representation of the patient's name. See {ref}`Patient Name <patient_name_ref>` for more detail.                                                                                                      |
| `epic_mrn`                          |                  | string          | Yes      | Patient ID from Epic system.                                                                                                                                                                                               |
| `orc_2_placer_order_number`         | ORC-2            | string          | Yes      | Placer order number from the order control segment.                                                                                                                                                                        |
| `obr_2_placer_order_number`         | OBR-2            | string          | Yes      | Placer order number from the observation request segment.                                                                                                                                                                  |
| `orc_3_filler_order_number`         | ORC-3            | string          | Yes      | Filler order number from the order control segment.                                                                                                                                                                        |
| `obr_3_filler_order_number`         | OBR-3            | string          | Yes      | Filler order number from the observation request segment.                                                                                                                                                                  |
| `service_identifier`                | OBR-4.1          | string          | Yes      | Code for the service or exam.                                                                                                                                                                                              |
| `service_name`                      | OBR-4.2          | string          | Yes      | Name of the service or exam.                                                                                                                                                                                               |
| `service_coding_system`             | OBR-4.3          | string          | Yes      | Coding system used for the service identifier.                                                                                                                                                                             |
| `diagnostic_service_id`             | OBR-24           | string          | Yes      | Identifier for the diagnostic service.                                                                                                                                                                                     |
| `modality`                          | Derived          | string          | Yes      | Modality of the exam (e.g., CT, MRI).                                                                                                                                                                                      |
| `requested_dt`                      | OBR-6            | timestamp       | Yes      | Date and time the service was requested.                                                                                                                                                                                   |
| `observation_dt`                    | OBR-7            | timestamp       | Yes      | Date and time the observation was made.                                                                                                                                                                                    |
| `observation_end_dt`                | OBR-8            | timestamp       | Yes      | Date and time the observation ended.                                                                                                                                                                                       |
| `full_ordering_provider`            | OBR-16           | array of struct | Yes      | Array of name + ID representations available in ordering provider field. See {ref}`Name + IDs <name_and_ids_ref>` for more detail.                                                                                         |
| `ordering_provider`                 | OBR-16           | string          | Yes      | Name of the ordering provider in format "FIRST LAST". See {ref}`Name + IDs <name_and_ids_ref>` for more detail.                                                                                                            |
| `results_report_status_change_dt`   | OBR-22           | timestamp       | Yes      | Date and time the report status changed.                                                                                                                                                                                   |
| `full_principal_result_interpreter` | OBR-32           | array of struct | Yes      | Array of name + ID representations available in principal result interpreter field. See {ref}`Name + IDs <name_and_ids_ref>` for more detail.                                                                              |
| `principal_result_interpreter`      | OBR-32           | string          | Yes      | Name within principal result interpreter field in format "FIRST LAST". See {ref}`Name + IDs <name_and_ids_ref>` for more detail.                                                                                           |
| `full_assistant_result_interpreter` | OBR-33           | array of struct | Yes      | Array of name + ID representations available in assistant result interpreter field. See {ref}`Name + IDs <name_and_ids_ref>` for more detail.                                                                              |
| `assistant_result_interpreter`      | OBR-33           | array of string | Yes      | Array of names within assistant result interpreter field in format "FIRST LAST". Duplicates and empty names are filtered out. See {ref}`Name + IDs <name_and_ids_ref>` for more detail.                                    |
| `full_technician`                   | OBR-34           | array of struct | Yes      | Array of name + ID representations available in technician field. See {ref}`Name + IDs <name_and_ids_ref>` for more detail.                                                                                                |
| `technician`                        | OBR-34           | array of string | Yes      | Array of names within technician field in format "FIRST LAST". Duplicates and empty names are filtered out. See {ref}`Name + IDs <name_and_ids_ref>` for more detail.                                                      |
| `diagnoses`                         | DG1-3            | array of struct | Yes      | Diagnosis codes for the report. See {ref}`Diagnoses <diagnoses_ref>` for more detail.                                                                                                                                      |
| `diagnoses_consolidated`            | DG1-3            | string          | Yes      | Semi-colon delimited list of code meanings from `diagnoses` column. See {ref}`Diagnoses <diagnoses_ref>` for more detail.                                                                                                  |
| `study_instance_uid`                | ZDS-1            | string          | Yes      | Unique identifier for the study instance.                                                                                                                                                                                  |
| `report_text`                       | OBX-5            | string          | Yes      | Full text of the diagnostic report. See {ref}`Report Text <report_text_ref>` for more detail.                                                                                                                              |
| `report_section_addendum`           | OBX-5            | string          | Yes      | Inferred addendum section of the report text. See {ref}`Report Text <report_text_ref>` for more detail.                                                                                                                    |
| `report_section_findings`           | OBX-5            | string          | Yes      | Inferred findings section of the report text. See {ref}`Report Text <report_text_ref>` for more detail.                                                                                                                    |
| `report_section_impression`         | OBX-5            | string          | Yes      | Inferred impression section of the report text. See {ref}`Report Text <report_text_ref>` for more detail.                                                                                                                  |
| `report_section_technician_note`    | OBX-5            | string          | Yes      | Inferred technician note section of the report text. See {ref}`Report Text <report_text_ref>` for more detail.                                                                                                             |
| `report_status`                     | OBX-11           | string          | Yes      | Status of the diagnostic report.                                                                                                                                                                                           |
| `year`                              | Derived          | integer         | Yes      | Year the message was created, derived from `message_dt`.                                                                                                                                                                   |


(patient_name_ref)=
## Patient Name
The name of the patient is represented in two different ways: an array of structs and a simple string. The intention
behind this decision is that users wanting access to the more complex fields in a name (or the multiple representations
of a name that HL7 supports) have access to this information in `full_patient_name`, while users needing only a simple
name representation have that at their fingertips in `patient_name`.

An example of these columns with schema is shown below:

```text
+-----------------------------------------------------+------------+
|full_patient_name                                    |patient_name|
+-----------------------------------------------------+------------+
|[{DAVIS, KELLY, MELISSA, NULL, Lt. Col., NULL, NULL}]|KELLY DAVIS |
+-----------------------------------------------------+------------+

root
 |-- full_patient_name: array (nullable = true)
 |    |-- element: struct (containsNull = true)
 |    |    |-- family_name: string (nullable = true)
 |    |    |-- given_name: string (nullable = true)
 |    |    |-- second_and_further_names: string (nullable = true)
 |    |    |-- suffix: string (nullable = true)
 |    |    |-- prefix: string (nullable = true)
 |    |    |-- degree: string (nullable = true)
 |    |    |-- name_type_code: string (nullable = true)
 |-- patient_name: string (nullable = true)
```


(name_and_ids_ref)=
## Name + IDs
Several name fields have columns with a "full" and simplified representation (such as `full_ordering_provider`
and `ordering_provider`). The intention behind this decision is that users wanting access to the more complex fields in
a name or IDs associated to a person in repetitions of the field have access to this information the "full" column,
while users needing only simple name representations have that at their fingertips in the simplified column.

An example of a pair of these columns with schema is shown below:
```text
root
 |-- full_ordering_provider: array (nullable = true)
 |    |-- element: struct (containsNull = true)
 |    |    |-- id_number: string (nullable = true)
 |    |    |-- family_name: string (nullable = true)
 |    |    |-- given_name: string (nullable = true)
 |    |    |-- second_and_further_names: string (nullable = true)
 |    |    |-- suffix: string (nullable = true)
 |    |    |-- prefix: string (nullable = true)
 |    |    |-- degree: string (nullable = true)
 |    |    |-- name_type_code: string (nullable = true)
 |    |    |-- assigning_authority: string (nullable = true)
 |    |    |-- identifier_type_code: string (nullable = true)
 |    |    |-- assigning_facility: string (nullable = true)
 |-- ordering_provider: string (nullable = true)
 
+----------------------------------------------------------------------------------------------------------------------------------------------------+-----------------+
|full_ordering_provider                                                                                                                              |ordering_provider|
+----------------------------------------------------------------------------------------------------------------------------------------------------+-----------------+
|[{D4369466, GEORGE, MARIA, AMBER, NULL, NULL, M.D., NULL, ABC, NULL, NULL}, {E55390123, GEORGE, MARIA, A., NULL, NULL, M.D., NULL, ABC, NULL, NULL}]|MARIA GEORGE     |
+----------------------------------------------------------------------------------------------------------------------------------------------------+-----------------+
```


(patient_ids_ref)=
## Patient IDs
The `patient_ids` column contains an array of structs to represent all patient identifiers associated with the report.

An example of the column with schema is shown below:

```text
+-------------------------------------------------------------+
|patient_ids                                                  |
+-------------------------------------------------------------+
|[{ABC1287651, ABC, MR, NULL}, {EPIC2548537, EPIC, MRN, NULL}]|
|[{5713279, NULL, NULL, UN}]                                  |
+-------------------------------------------------------------+

root
 |-- patient_ids: array (nullable = true)
 |    |-- element: struct (containsNull = false)
 |    |    |-- id_number: string (nullable = true)
 |    |    |-- assigning_authority: string (nullable = true)
 |    |    |-- identifier_type_code: string (nullable = true)
 |    |    |-- assigning_facility: string (nullable = true)
```

In this example, the first report has two patient IDs, one from an assigning authority of ABC and one from EPIC.
The second report does not have an assigning authority for the patient ID, but instead has an assigning facility of UN.

The assigning authority and identifier type code are used to create separate columns for each patient ID type to
facilitate easier querying and analysis. For example, the `epic_mrn` column is created from the assigning authority 
"EPIC" and identifier type code "MRN". The same applies to other patient ID columns. If assigning authority and identifier
type code are not available, a column using the assigning facility is created such as `legacy_patient_id_un` for the above
example.


(diagnoses_ref)=
## Diagnoses
The `diagnoses` column contains an array of structs to represent the diagnoses.

An example of the column with schema is shown below:

```text
+------------------------------------------------------------------------------------------+-----------------------------------------------------------+
|diagnoses                                                                                 |diagnoses_consolidated                                     |
+------------------------------------------------------------------------------------------+-----------------------------------------------------------+
|[{I48.91, Unspecified atrial fibrillation, I10}, {I50.9, Heart failure, unspecified, I10}]|Unspecified atrial fibrillation; Heart failure, unspecified|
+------------------------------------------------------------------------------------------+-----------------------------------------------------------+

root
 |-- diagnoses: array (nullable = true)
 |    |-- element: struct (containsNull = false)
 |    |    |-- diagnosis_code: string (nullable = true)
 |    |    |-- diagnosis_code_text: string (nullable = true)
 |    |    |-- diagnosis_code_coding_system: string (nullable = true)
 |-- diagnoses_consolidated: string (nullable = true)
```

In this example, the report has two diagnosis codes, both of which are ICD-10 codes. The first code
is I48.91 and the second is I50.9. An example Trino query to find reports containing an ICD-10
diagnosis code of "I48.91" could look like:
```python
pd.read_sql("""
    SELECT accession_number, diagnoses
    FROM reports_latest_epic_view
    WHERE any_match(diagnoses, x -> x.diagnosis_code = 'I48.91'
                                AND x.diagnosis_code_coding_system = 'I10')
""", engine)
```

The `diagnoses_consolidated` column is provided as a semicolon-delimited string derived from the
list of diagnosis code text values. It may be more easily usable for simple text searches.


(report_text_ref)=
## Report Text

The full report text is reconstructed by the following process:
1. Take all of the `OBX` segments in the HL7 message in order.
2. For any of the `OBX` segments with an `OBX-2` value of `TX`, replace within `OBX-5` the default repetition character `~` with newlines.
3. Join the ordered `OBX-5` values with newlines.

This full text blob is what Scout stores in the column `report_text`.

To create a rudimentarily "parsed" version of the report text, we can infer some structure to the reports from the value of the observation ID suffix defined in section 7.2.4 of the HL7 (v2.7) standard.
We also allow a nonstandard `ADN` suffix to match what our 2.3 reports seem to use instead. For this process, we:
1. Filter the `OBX` segments to retain those with a non-empty `OBX-3.1.2` value corresponding to this suffix.
2. Maintaining the order of the filtered segments, group the segments by suffix.
3. For each suffix group, join the segments by newlines and store them in the following columns:

| Observation ID Suffix | Data Lake Column Name            |
|-----------------------|----------------------------------|
| `ADT` or `ADN`        | `report_section_addendum`        |
| `GDT`                 | `report_section_findings`        |
| `IMP`                 | `report_section_impression`      |
| `TCM`                 | `report_section_technician_note` |

(downstream_tables_ref)=
## Downstream Tables

In addition to the primary reports table, Scout contains several derived tables to provide additional information.

(curated_table_ref)=
### reports_curated

The "curated" reports table contains a few changes targeted at smoothing out some of the WashU-specific eccentricities
in the base report table. A row in the curated table looks exactly the same as a row in the {ref}`base reports table <schema_table_ref>`
(and there is a 1-1 mapping between them), except for the following changes:

| Base report table Column                                  | Curated report table Column                                                                                                                                                                                                                                                             |
|-----------------------------------------------------------|-----------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------|
| `source_file`                                             | Renamed to `primary_report_identifier`                                                                                                                                                                                                                                                  |
| `obr_2_placer_order_number` & `orc_2_placer_order_number` | Replaced with `placer_order_number`, containing the first non-empty value from the source columns                                                                                                                                                                                       |
| `obr_3_filler_order_number` & `orc_3_filler_order_number` | Replaced with `accession_number` and `primary_study_identifier`, containing the first non-empty value from the source columns. For our data, `accession_number` and `primary_study_identifier` will be duplicates, but they exist as separate columns for sites where that is not true. |
| `patient_ids`                                             | See note below about `primary_patient_identifier`                                                                                                                                                                                                                                       |
| `patient_mpi`                                             | See note below about `patient_mpi`                                                                                                                                                                                                                                                      |
| `birth_date` & `observation_dt` or `requested_dt`         | Patient age at time of report. See note below about `patient_age`.                                                                                                                                                                                                                      |

In practice, the Patient IDs available to Scout in the reports are rather messy and have some consistency problems. In the curated
table, Scout persists the {ref}`patient_ids <patient_ids_ref>` column as-is, but it also derives a patient ID to store in
`primary_patient_identifier`. Due to limitations in the data available to Scout, this will not allow a user to perform longitudinal
queries that can track an individual patient over all HL7 versions in the delta lake. Rather, it should provide a single column
that will hopefully be consistent for reports in a given HL7 version. In other words, two values of `primary_patient_identifier` may
actually correspond to the same patient as Scout does not have the information to disambiguate in all cases.

Users wanting to use the entire dataset longitudinally may find useful the derivation of the `patient_mpi` column available in the curated table.
From some manual inspection of the data, the "EE" identifier type patient IDs in the HL7 2.4 reports seem to usually correspond to the HL7
2.3 MPI. Given the 2.3 MPI <-> 2.7 EMPI_MR link, this gives a reasonably reliable way to identify a patient for any version of HL7. As such,
the `patient_mpi` column will be assigned the `mpi` for a 2.3 report, the available "EE" identifier for a 2.4 report, and the EMPI_MR identifier
for a 2.7 report. This gives us moderate confidence in an identifier that remains invariant for the patient over time, but it will not always
be present (such as for 2.7 reports without an EMPI id). For an easier to use alternative, see
{ref}`Longitudinal Patient ID Resolution <longitudinal_pat_id_ref>`.

Scout derives a `patient_age` as the difference between `birth_date` and a chosen scan date proxy, because our source data does not have a clear
field mapping to the date of the scan. We use `observation_dt` as this proxy with a fallback to `requested_dt`. There are a couple of data integrity
checks for this process:
1. For cases where the recorded `birth_date` is before 1905, we replace it with `NULL` in the curated table as it is almost certainly incorrect.
2. For cases where the derived `patient_age` is 110 or above, we `NULL` out both `birth_date` and `patient_age` in the curated table for the same reason.

(latest_table_ref)=
### reports_latest

In practice, the report messages contain several versions of a single report which are all captured as individual rows
in the base report table and {ref}`curated table <curated_table_ref>`. For many purposes, it is significantly easier to
work with only the canonical "latest" version of each report without needing to worry about deduplication. The "latest" table
provides this as the subset of the curated table where only the most recent (defined by `message_dt`) report is kept.

_Warning_: while working with data in the latest table, it is important to understand the consequences. Most of the reports
that have been dropped in moving from the curated table to the latest table are earlier copies of a report missing some
data added later. However, there _are_ some types of studies where the study is read in parts such that analysis of the study is broken
up into two distinct reports. In these scenarios, one of the distinct reports will be treated as a preliminary copy
and therefore not be included in the latest table.

### reports_dx

The "dx" table (for "diagnosis") builds on the {ref}`latest table <latest_table_ref>`. Therefore, users should be aware
of the warning listed in the latest table documentation. Rather than a row in the dx table representing a report, each row
represents one of the diagnoses contained in the report. As such, a report in the latest table containing no diagnoses will
have _no_ corresponding rows in the dx table while a report with 3 diagnoses will be represented as 3 rows.

In translating the information from the latest table to the dx table, the `diagnoses` and `diagnoses_consolidated` columns which represent
all the diagnoses in the report are dropped. Each dx row will have a unique ID in `diagnosis_id` in the form of the unique
ID for the report and an index starting from 0 per report, separated by an underscore. Note that this means that updates to
the latest table with new diagnostic information may overwrite and/or delete rows in this table when looking by id. Additionally,
each row contains a diagnosis with the columns `diagnosis_code`, `diagnosis_code_text`, and `diagnosis_code_coding_system`, matching
the earlier structs.

(mapping_ref)=
### reports_report_patient_mapping

Each report in the curated table gets a corresponding mapping entry in `reports_report_patient_mapping` with the following schema:

| column                    | description                                                                                                               |
|---------------------------|---------------------------------------------------------------------------------------------------------------------------|
| scout_patient_id          | Reconciled ID to provide to the end user via join.                                                                        |
| primary_report_identifier | ID used to match to curated report table. Foreign key for `primary_report_identifier` in curated table.                   |
| mpi                       | Legacy MPI from any possible source, direct or inferred.                                                                  |
| epic_mrn                  | EPIC MRN for the patient, direct or inferred.                                                                             |
| consistent                | Boolean defining if the IDs connected to the patient are transitively consistent. Set to true unless specified otherwise. |

The consistent flag allows Scout to detect scenarios where the particular arrangement of patient IDs implies a patient has multiple
IDs in a given form. To avoid these invalid IDs implying an incorrect patient-report relationship, all rows for such a patient
are marked inconsistent to exclude them from analysis.

(longitudinal_pat_id_ref)=
## Longitudinal Patient ID Resolution

Various use cases require a user be able to identify a particular patient's reports over time in the delta lake.
This need is complicated by the fact that the form of patient IDs available in the underlying reports has changed
twice, so a given patient may have reports with three distinct sets of IDs. Scout provides a view for each of the
downstream tables above to join to {ref}`reports_report_patient_mapping <mapping_ref>` which provide the same columns
as the particular table in addition to some columns to help identify the patient for the report:
- scout_patient_id: a Scout-specific randomly generated UUID that will be the same for reports where Scout has inferred the reports belong to the same patient
- resolved_epic_mrn: the EPIC MRN for the patient, either included directly in the report, or derived from a report associated to the same patient. May be `NULL` if no reports for a patient have an EPIC MRN.
- resolved_mpi: the legacy MPI for the patient, either included directly in the report, or derived from a report associated to the same patient. May be `NULL` if no reports for a patient have a legacy MPI.

Reports with a `consistent` value of `FALSE` will be excluded from these views. The views are:
- reports_curated_epic_view
- reports_latest_epic_view
- reports_dx_epic_view

As an example, a user could find all accession numbers for reports for patients with an EPIC MRN from a pre-specified list:
```python
pd.read_sql("""
    SELECT accession_number, epic_mrn, resolved_epic_mrn, scout_patient_id
    FROM reports_curated_epic_view
    WHERE resolved_epic_mrn IN ('E123456', 'E123457', 'E123458')
    ORDER BY scout_patient_id
""", engine)
```
might return something like:
```
+----------------+--------+-----------------+------------------------------------+
|accession_number|epic_mrn|resolved_epic_mrn|scout_patient_id                    |
+----------------+--------+-----------------+------------------------------------+
|A151050         |E123456 |E123456          |0d9868ed-5189-466c-b2c8-3d4c6128f2ec|
|A151051         |E123456 |E123456          |0d9868ed-5189-466c-b2c8-3d4c6128f2ec|
|A151052         |E123457 |E123457          |4355e112-54c9-4046-a2b3-cc23de79b8b9|
|A151053         |NULL    |E123457          |4355e112-54c9-4046-a2b3-cc23de79b8b9|
|A151054         |E123457 |E123457          |4355e112-54c9-4046-a2b3-cc23de79b8b9|
|A151055         |NULL    |E123457          |4355e112-54c9-4046-a2b3-cc23de79b8b9|
|A151056         |E123457 |E123457          |4355e112-54c9-4046-a2b3-cc23de79b8b9|
+----------------+--------+-----------------+------------------------------------+
```
Note that the example includes no reports for an EPIC MRN of `E123458`, which could happen if that patient ID has been
determined to be "inconsistent".
(app_views_ref)=
## App Views

App views are views in the `app_views` schema that Pluggable Apps read as themselves, with no
user behind the query, so no row filters or column masks apply. Users can't query them. Their
names and columns are the same at every site. See
[App views](../operate/data_authorization.md#app-views) for how a site controls them, and
[Query Trino from Your App](../customize/trino.md#app-views) for how an app reads them.

| view               | columns                                             | contents                                                                                                                   |
|--------------------|-----------------------------------------------------|----------------------------------------------------------------------------------------------------------------------------|
| `patient_id_links` | `scout_patient_id`, `consistent`, `mpi`, `epic_mrn` | One row per report, from every facility: the columns of {ref}`reports_report_patient_mapping <mapping_ref>` without the report's identifier. |

(research_tables_ref)=
## Research Tables

When a deployment copies its XNAT into the lake (see {ref}`XNAT lake loader <xnat_lake_ref>`), Trino has two more schemas:
`research`, which describes the data XNAT stores, and `access`, which holds who may read it. XNAT stays the
record: these tables are a copy that follows it within a few minutes, and can be rebuilt from it at any time.

### What a row is

A row describes one **stored copy** of a DICOM study or series, not the study or series itself. XNAT can hold the same
Study Instance UID in several image sessions (for example, one study sent to two projects), can hold several scans with
one Series Instance UID, and can hold sessions with no UID at all. So the key of a row is XNAT's own identifier for the
copy, and the DICOM UIDs are ordinary columns:

| Table | Key | One row per |
|---|---|---|
| `research.studies` | `study_key` = `xnat:<session ID>` | XNAT image session |
| `research.series` | `series_key` = `xnat:<session ID>/<scan ID>` | scan in a session |
| `research.series_headers` | `series_key`, `header_source` | DICOM header read from a scan's files |
| `research.subjects` | `subject_key` = `xnat:<subject ID>` | XNAT subject |

Keys never change when a session is relabeled, moved to another project or shared; only columns do.

To count DICOM studies, count distinct UIDs: `count(DISTINCT study_instance_uid)`. `count(*)` counts stored copies
(XNAT sessions). The same holds for series and `series_instance_uid`.

These tables and the report tables are separate pools of data. Reports are identified. An XNAT archive usually holds
de-identified data, whose accession numbers, UIDs and dates may have been replaced when it was de-identified. So a
`research` row's `accession_number` or `study_instance_uid` is not expected to match a report's, and there is no
supported join between the two.

### Columns every table has

| Column | Description |
|---|---|
| `access_scope` | The XNAT project that owns the row. |
| `access_type` | The XNAT data type that read access is granted by (for example `xnat:mrSessionData`). |
| `content_hash` | Hash of the row's other columns, used to skip rewriting unchanged rows. |
| `loaded_at` | When the row was last written. An unchanged row keeps its time. |

### research.studies

| Column | Type | Description |
|---|---|---|
| `study_key` | string | `xnat:<session ID>`. |
| `source` | string | `xnat`. |
| `study_instance_uid` | string | DICOM Study Instance UID. May be empty, and may repeat across rows. |
| `accession_number`, `dicom_study_id` | string | From the session's DICOM fields. |
| `study_date`, `study_time` | date, string | The session's date and time. |
| `modalities` | array of string | Distinct modalities of the session's scans. |
| `series_count`, `instance_count` | long | Scans in the session, and DICOM files XNAT counts in them. |
| `manufacturer`, `manufacturer_model`, `field_strength` | string | Scanner fields XNAT recorded. |
| `subject_key` | string | The subject's row in `research.subjects`. |
| `xnat_session_id`, `xnat_label`, `xnat_subject_id` | string | XNAT's accession ID, the session label in its owning project, and the subject's ID. |
| `xnat_modality`, `xnat_session_type`, `xnat_visit_id`, `xnat_note`, `xnat_status` | string | XNAT's own fields for the session. |
| `xnat_inserted`, `xnat_modified` | timestamp | When XNAT created and last changed the session. |
| `resources` | array of struct | Session-level resources: `label`, `format`, `content`, `file_count`, `file_size`, `uri`. |

### research.series

| Column | Type | Description |
|---|---|---|
| `series_key`, `study_key` | string | `xnat:<session ID>/<scan ID>` and the session's key. |
| `series_instance_uid`, `study_instance_uid` | string | DICOM UIDs. May be empty, and may repeat across rows. |
| `modality`, `series_description`, `body_part_examined`, `protocol_name` | string | As XNAT recorded them for the scan. |
| `series_date`, `series_time` | date, string | The scan's start date and time. |
| `manufacturer`, `manufacturer_model` | string | Scanner fields XNAT recorded. |
| `frames`, `instance_count`, `size_bytes` | integer, long, long | Frames XNAT recorded, and the count and size of the scan's files. |
| `files_location` | string | Folder of the scan's DICOM files on XNAT's archive. |
| `files_revision` | string | Changes when the scan's DICOM files change. |
| `resources` | array of struct | The scan's resources, as in `research.studies`. |
| `xnat_session_id`, `xnat_scan_id`, `xnat_scan_data_type`, `xnat_scan_type`, `xnat_quality`, `xnat_note`, `xnat_series_class` | string | XNAT's own fields for the scan. |
| `xnat_modified` | timestamp | When XNAT last changed the scan. |

### research.series_headers

One row per scan whose DICOM files could be found, read from one file of the series (the first by name).
`parse_status` is `ok`, `no files`, `unreadable: <error>` or `invalid: <error>`; only `ok` rows have header values.

| Column | Type | Description |
|---|---|---|
| `series_key`, `study_key` | string | The scan and its session. |
| `header_source` | string | `dicom`: read from the files on XNAT's archive. |
| `parse_status`, `source_file`, `files_revision` | string | The outcome, the file that was read, and the `files_revision` it was read at. |
| `transfer_syntax_uid`, `sop_class_uid`, `series_instance_uid`, `study_instance_uid` | string | From the file. |
| `modality`, `series_description`, `protocol_name`, `body_part_examined`, `manufacturer`, `manufacturer_model`, `station_name`, `institution_name`, `photometric_interpretation`, `contrast_bolus_agent`, `sequence_name`, `patient_age`, `patient_sex` | string | The DICOM attributes of the same names. |
| `series_date`, `series_time` | string | As written in the file (`YYYYMMDD`, `HHMMSS`). |
| `series_number`, `rows`, `columns`, `number_of_frames`, `bits_stored` | long | |
| `slice_thickness`, `spacing_between_slices`, `kvp`, `ctdi_vol`, `magnetic_field_strength`, `repetition_time`, `echo_time`, `inversion_time`, `flip_angle` | double | |
| `image_type`, `software_versions`, `convolution_kernel`, `scanning_sequence` | array of string | |
| `pixel_spacing`, `image_orientation_patient` | array of double | |
| `header_elements`, `invalid_elements` | long | Elements in the header, and how many could not be decoded. |
| `header_json` | string | The whole header in the DICOM JSON model, without pixel data or other binary values over 1 KB. |

### research.subjects

| Column | Type | Description |
|---|---|---|
| `subject_key` | string | `xnat:<subject ID>`. |
| `xnat_subject_id`, `xnat_label` | string | XNAT's subject ID and the label in the owning project. |
| `gender`, `yob` | string, integer | From XNAT's demographics. |
| `xnat_status`, `xnat_inserted`, `xnat_modified` | string, timestamp, timestamp | XNAT's own fields for the subject. |

### Access tables

Row filters on the `research` tables are checked against these (see [Data Authorization](../operate/data_authorization.md)).
Each user sees only their own rows of them.

| Table | One row per | Columns |
|---|---|---|
| `access.scopes` | XNAT project | `scope_id`, `name`, `short_name`, `description`, `keywords`, `pi`, `accessibility` (`public`, `protected` or `private`), `xnat_inserted` |
| `access.scope_members` | project, username and data type the user may read | `scope_id`, `username` (`*` is everyone), `data_type`, `owned` (may read rows the project owns), `shared` (may read rows shared into it), `roles`, `xnat_login` |
| `access.scope_items` | session or subject shared into another project | `scope_id`, `item_kind` (`study` or `subject`), `item_key`, `item_label` (its label in that project), `data_type`, `xnat_id` |
