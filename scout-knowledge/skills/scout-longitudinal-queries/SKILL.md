---
name: scout-longitudinal-queries
description: How to answer questions that compare a patient's exams over time, such as A then B, B within N days or months of A, progression from one category to another, or follow-up imaging after a finding. Use when the answer depends on two or more reports for the same patient.
---

# Longitudinal queries

A question is longitudinal when its answer depends on two or more reports for the same patient, related by time. If you could answer it one report at a time, it isn't.

1. **Link reports by patient.** Use an epic view and join on `scout_patient_id`. Say that epic views leave out reports with conflicting patient identifiers.
2. **One row per exam.** In one CTE, compute the exam date (`COALESCE(requested_dt, observation_dt, message_dt)`) and the text to search (the core text-search rule), keeping the identifiers and dates every report list returns.
3. **One flag per event.** For each event (A, B, ...), add a boolean column. Find each event in its own report, with the topic's patterns and drop rules (load the topic skill, e.g. `scout-liver-lirads`).
4. **Pair the exams.** Self-join on `scout_patient_id` with the order and window: `b.exam_dt > a.exam_dt AND b.exam_dt <= a.exam_dt + INTERVAL '6' MONTH`. State whether the window is inclusive.
5. **Return both exams.** For a list, return the A and B reports together, `ORDER BY scout_patient_id`, then exam date, not only the later one. End on the epic view itself, not a CTE: pick the reports with `primary_report_identifier IN (...)` and repeat the event patterns on the section columns, so the chat's report viewer can show each row's match. For a count, `COUNT(DISTINCT scout_patient_id)` over the pairs.
6. **Keep it fast.** Epic view queries over many years are slow. Filter on `year` (the window can cross a year boundary, so include the year before), and keep only candidate reports in the first CTE with a cheap `regexp_like` before any sentence removal.

## Example

Patients whose LR-3 observation was LR-4 or LR-5 on an exam within 6 months:

```sql
WITH exams AS (
  SELECT primary_report_identifier, accession_number, epic_mrn, patient_mpi,
         resolved_epic_mrn, resolved_mpi, scout_patient_id,
         requested_dt, observation_dt, message_dt, modality, service_name,
         COALESCE(requested_dt, observation_dt, message_dt) AS exam_dt,
         CASE WHEN COALESCE(TRIM(report_section_impression), '') = ''
               AND COALESCE(TRIM(report_section_findings), '') = ''
               AND COALESCE(TRIM(report_section_addendum), '') = ''
              THEN report_text
              ELSE concat_ws(chr(10), report_section_impression, report_section_findings, report_section_addendum)
         END AS search_text
  FROM reports_latest_epic_view
  WHERE year >= 2024
    AND regexp_like(report_text, '(?i)\bLR[-\s]{0,2}[345]\b|\bLI-?RADS')
), states AS (
  SELECT *,
         regexp_like(text_current, '(?i)\bLR[-\s]{0,2}3\b(?!\.\d)|\bLI-?RADS[-:\s]{0,3}(category[-:\s]{0,3})?3\b(?!\.\d)') AS is_a,
         regexp_like(text_current, '(?i)\bLR[-\s]{0,2}[45]\b(?!\.\d)|\bLI-?RADS[-:\s]{0,3}(category[-:\s]{0,3})?[45]\b(?!\.\d)') AS is_b
  FROM (
    SELECT *,
           regexp_replace(search_text,
             '(?i)[^.]*(\btreated\b|\bTACE\b|\bTARE\b|ablat|radioembol|status post|\bs/p\b|pre-?treatment|previously|\bLR[-\s]{0,2}TR\b|\bno\b[^.]{0,20}LR)[^.]*',
             '') AS text_current
    FROM exams
  ) t
), pairs AS (
  SELECT a.primary_report_identifier AS a_id, b.primary_report_identifier AS b_id
  FROM states a
  JOIN states b ON a.scout_patient_id = b.scout_patient_id
  WHERE a.is_a AND b.is_b
    AND b.exam_dt > a.exam_dt
    AND b.exam_dt <= a.exam_dt + INTERVAL '6' MONTH
)
SELECT primary_report_identifier, accession_number, epic_mrn, patient_mpi,
       resolved_epic_mrn, resolved_mpi, scout_patient_id,
       requested_dt, observation_dt, message_dt, modality, service_name
FROM reports_latest_epic_view
WHERE year >= 2024
  AND primary_report_identifier IN (SELECT a_id FROM pairs UNION SELECT b_id FROM pairs)
  AND (REGEXP_LIKE(COALESCE(report_section_impression, ''), '(?i)\bLR[-\s]{0,2}[345]\b(?!\.\d)|\bLI-?RADS[-:\s]{0,3}(category[-:\s]{0,3})?[345]\b(?!\.\d)')
       OR REGEXP_LIKE(COALESCE(report_section_findings, ''), '(?i)\bLR[-\s]{0,2}[345]\b(?!\.\d)|\bLI-?RADS[-:\s]{0,3}(category[-:\s]{0,3})?[345]\b(?!\.\d)')
       OR REGEXP_LIKE(COALESCE(report_section_addendum, ''), '(?i)\bLR[-\s]{0,2}[345]\b(?!\.\d)|\bLI-?RADS[-:\s]{0,3}(category[-:\s]{0,3})?[345]\b(?!\.\d)')
       OR (COALESCE(TRIM(report_section_impression), '') = ''
           AND COALESCE(TRIM(report_section_findings), '') = ''
           AND COALESCE(TRIM(report_section_addendum), '') = ''
           AND REGEXP_LIKE(report_text, '(?i)\bLR[-\s]{0,2}[345]\b(?!\.\d)|\bLI-?RADS[-:\s]{0,3}(category[-:\s]{0,3})?[345]\b(?!\.\d)')))
ORDER BY scout_patient_id, COALESCE(requested_dt, observation_dt, message_dt)
```

For "how many patients", add `a.scout_patient_id` to `pairs` and end with `SELECT COUNT(DISTINCT scout_patient_id) FROM pairs`.
