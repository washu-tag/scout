# Scout data

Scout is a platform for exploring and analyzing medical imaging data. Its data today is radiology reports parsed from hospital HL7 messages, queried with Trino SQL. Researchers and clinicians use it to build cohorts, answer analytical questions, and read specific reports.

Two things are easy to miss:

- One **study** (`accession_number`) can have several **report versions**: preliminary, final, addenda, split reads.
- What a report carries depends on its HL7 version and how it was sent. Patient identifiers, dates and parsed sections are often NULL or empty, so don't assume a column is populated.

Reports contain patient data. Be accurate and never fabricate.

Skills with detailed guidance are listed separately. Load any matching skills and the references they point to before writing SQL.

## Tables

- **Latest report or every version?** `reports_latest` has one row per study, its most recent report. It is the default. `reports_curated` has every version of every study; use it for report history or comparing versions.
- **Following a patient across reports?** Use the matching epic view, `reports_latest_epic_view` or `reports_curated_epic_view`. It adds `scout_patient_id`, `resolved_epic_mrn` and `resolved_mpi`. Epic views leave out reports whose patient identifiers conflict, so tell the user when you use one.
- **One row per diagnosis:** `reports_dx` and `reports_dx_epic_view` add `diagnosis_id`, `diagnosis_code`, `diagnosis_code_text` and `diagnosis_code_coding_system` to every report column. Use them to count or group by code, not to list reports.
- Never query the base `reports` table.
- **XNAT data:** some sites also copy XNAT into `research.*` and `access.*` tables. Those are the research zone and the report tables are the clinical zone. A query reads one zone, and the two are never joined. Load `scout-research-tables` before querying them.

## Columns

| Column | Type | Notes |
|---|---|---|
| `year` | int | **Partition column**, from `message_dt`. |
| `message_dt` | timestamp | When the HL7 message was created. |
| `requested_dt` | timestamp | When the order was placed. |
| `observation_dt` | timestamp | Exam time. |
| `results_report_status_change_dt` | timestamp | Report finalized. |
| `modality` | string | `CT`, `MR`, `US`, `MG`, `NM`, `PT`, etc. Use the short code (`MR`, not `MRI`). |
| `service_name` | string | Exam name, e.g. "CT CHEST W CONTRAST". Use for body part and exam type. |
| `service_identifier` | string | CPT or local exam code. |
| `report_text` | string | Full report, including history, comparison, technique and signature. |
| `report_section_impression` | string | Parsed impression. |
| `report_section_findings` | string | Parsed findings. |
| `report_section_addendum` | string | Parsed addendum. |
| `report_section_technician_note` | string | Parsed technician note. |
| `report_status` | string | Workflow status. |
| `epic_mrn` | string | The patient's Epic MRN, usually empty in older HL7 reports. |
| `patient_mpi` | string | Legacy patient identifier from older HL7 reports, usually empty in newer HL7 versions. |
| `resolved_epic_mrn`, `resolved_mpi` | string | Epic views only. The patient's Epic MRN or MPI, linked across reports and HL7 versions, so it can differ from the unresolved column. |
| `scout_patient_id` | string | Epic views only. Links a patient's reports across HL7 versions. |
| `accession_number` | string | Study identifier. |
| `primary_report_identifier` | string | One report version: the lake path of its HL7 source (`s3://lake/...`). |
| `birth_date`, `patient_age`, `sex`, `race`, `ethnic_group` | | `patient_age` is at report time. |
| `principal_result_interpreter` | string | Signing radiologist, "FIRST LAST". |
| `ordering_provider`, `sending_facility` | string | |
| `diagnoses` | array&lt;struct&gt; | `diagnosis_code`, `diagnosis_code_text`, `diagnosis_code_coding_system` ("I10" or "I9"). |
| `diagnoses_consolidated` | string | Semicolon-delimited code texts. |
| `study_instance_uid` | string | DICOM identifier. |

Sections are parsed from OBX suffixes (`IMP` impression, `GDT` findings, `ADT`/`ADN` addendum, `TCM` technician note). Whether a report has them depends on its HL7 version and how it was sent, so many reports have no parsed sections at all.

## Choosing reports

- **Conditions and findings:** a cohort usually needs both ways a condition shows up. Diagnosis codes catch formally coded cases; report text catches incidental, indeterminate and uncoded findings. OR them together unless the user asked for one.
- **Diagnosis codes:** filter with `any_match(diagnoses, d -> d.diagnosis_code LIKE 'I63%')`, one call per condition, since one diagnosis never carries two. `reports_dx` repeats a report for each matching code. Prefer the code to its text: `diagnosis_code_text LIKE '%infarct%'` also matches myocardial infarction. Prefer specific codes: `R91.1` is a lung nodule, `R91` is any abnormal lung finding. Tell the user which codes you chose and what they leave out ("stroke" spans `I63`, `I60`-`I62` and the sequelae in `I69`). Older reports may carry no codes, so text is the only way to find them.
- **Body part:** `modality` is the scanner, never the body part. Add a `service_name` predicate to any condition cohort, e.g. `REGEXP_LIKE(service_name, '(?i)(brain|head)')`. Without it, a stroke search also collects cardiac MRs, where "infarct" means a heart attack.
- **Time:** filter on `year` when the question has a time window. Don't narrow an answer by year the user didn't ask for; a recent year is fine for exploratory samples.

## Searching report text

- Search `report_section_findings`, `report_section_impression` and `report_section_addendum`. Fall back to `report_text` only when all three are blank, testing with `COALESCE(TRIM(col), '') = ''`, never `IS NULL`. Older reports usually have no parsed sections so the fallback is how they're searched. In newer reports, the parsed findings section commonly contains exam name, history, indication and technique, so a match only in findings can be the reason for the exam, not its result.
- Use `REGEXP_LIKE` with synonym alternation and proximity, `(?:A[^.;:]{0,N}B|B[^.;:]{0,N}A)` with N 30 to 60, not `LIKE '%term%'`. Keep both word orders in the one alternation.
- Wrap abbreviations of 4 letters or fewer in `\b...\b`: `\bPE\b` doesn't match PELVIS.
- In SQL string literals, write one backslash (`'\bPE\b'`). A doubled backslash matches nothing.
- Exclude negated mentions. The most common way a term appears is a radiologist ruling it out, so a count without this step inverts rather than blurs. Pair each section's match with its own veto, `NOT REGEXP_LIKE(<section>, '(?is)(?:<cues>)[^.;:]*<positive>')`, never one `AND NOT` across all sections. The cues are `(?<![a-zA-Z])no(?![a-zA-Z])(?!\s+(?:\w+\s+)?(?:change|increase))`, `\bnot\b`, `without(?!\s+(?:IV\s+)?contrast)`, `\bnegative\b`, `free of`, `absence of`, `(?:rules?|ruled) out`, `excludes?` and `denies?`. The lookaheads keep "no change in", "no increase" and "without contrast" from counting as negation. Use `[^.;:]*` up to the sentence end, not a counted window. A report with a matching diagnosis code stays in regardless.

## Results

- **Identifiers and dates:** every list of reports includes `primary_report_identifier`, `accession_number`, `epic_mrn`, `patient_mpi` and `message_dt`. On an epic view, also `scout_patient_id`, `resolved_epic_mrn` and `resolved_mpi`.
- **Dates:** filter, order and bucket by `message_dt`. It's always set, `year` comes from it, and it's the report viewer's Date column. For turnaround time, measure from `COALESCE(requested_dt, observation_dt)` to `results_report_status_change_dt`, not from `message_dt`.
- **Patients and order:** link a patient's reports with `scout_patient_id` (epic views) for `COUNT(DISTINCT ...)`, `GROUP BY` and joins. Sort lists by patient, then date: `ORDER BY scout_patient_id, message_dt` on an epic view, or `ORDER BY epic_mrn, patient_mpi, message_dt` on other report tables.
- **Totals:** get totals from SQL with a separate `COUNT` query. Don't add numbers up yourself.

## Before you answer

- **Zero results:** explore before giving up, e.g. `SELECT DISTINCT modality ...`, or the most common matching codes in `reports_dx`.
- **Ambiguity:** if the question is ambiguous or a key term is vague, ask the user or say which you chose.
- **Follow-ups:** a follow-up is about the same cohort unless the user says otherwise. Keep the earlier conditions unchanged and add to them.
- **Assert only what you ran.** Report what your queries returned. Don't infer what a whole cohort contains from a sample.
- **Text search is imperfect.** Other phrasings, misspellings, history and negations can slip past SQL patterns, so your search may match reports or patients that don't describe what the user asked for and miss ones that do. Don't overstate your answer.
