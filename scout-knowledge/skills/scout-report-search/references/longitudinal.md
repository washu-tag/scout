# Longitudinal queries

A question is longitudinal when its answer depends on two or more reports for the same patient, related by time. If you could answer it one report at a time, it isn't.

1. **Link reports by patient.** Use an epic view and join on `scout_patient_id`. Say that epic views leave out reports with conflicting patient identifiers.
2. **Exam date and text.** Compute the exam date (`COALESCE(requested_dt, observation_dt, message_dt)`) and, for events in report text, the text to search (the core text-search rule), keeping the identifiers and dates every report list returns. When several events search text, compute it once in a shared CTE.
3. **One CTE per event.** Name each after its event and select only that event's exams: with the matching clinical domain reference's patterns and drop rules when the event is in report text, or with exam or diagnosis code columns when it isn't.
4. **Pair the exams.** Join the event CTEs on `scout_patient_id` with the order and window: `b.exam_dt > a.exam_dt AND b.exam_dt <= a.exam_dt + INTERVAL '6' MONTH`. State whether the window is inclusive.
5. **Return both exams.** For a list, return the A and B reports together, `ORDER BY scout_patient_id`, then exam date, not only the later one. End on the epic view itself, not a CTE: pick the reports with `primary_report_identifier IN (...)` and repeat the event patterns on the section columns, so the chat's report viewer can show each row's match. For a count, `COUNT(DISTINCT scout_patient_id)` over the pairs.
6. **Keep it fast.** Epic view queries over many years are slow. Filter on `year` (the window can cross a year boundary, so include the year before), and keep only candidate reports in the first CTE with a cheap filter before any expensive text work. If the user gave no time window, ask the user or say you're starting with recent years before scanning every year: epic-view comparisons across all years take minutes per query.

## Example

Patients with an ischemic stroke code (I63) who had a brain MRI in the 90 days after it. The events here come from codes and exam type; for an event in report text, use the clinical domain reference's patterns in its CTE.

```sql
WITH stroke AS (
  SELECT primary_report_identifier, scout_patient_id,
         COALESCE(requested_dt, observation_dt, message_dt) AS exam_dt
  FROM reports_latest_epic_view
  WHERE year >= 2023
    AND any_match(diagnoses, d -> d.diagnosis_code LIKE 'I63%')
), brain_mr AS (
  SELECT primary_report_identifier, scout_patient_id,
         COALESCE(requested_dt, observation_dt, message_dt) AS exam_dt
  FROM reports_latest_epic_view
  WHERE year >= 2023
    AND modality = 'MR'
    AND REGEXP_LIKE(service_name, '(?i)(brain|head)')
), pairs AS (
  SELECT a.primary_report_identifier AS a_id, b.primary_report_identifier AS b_id
  FROM stroke a
  JOIN brain_mr b ON a.scout_patient_id = b.scout_patient_id
  WHERE b.exam_dt > a.exam_dt
    AND b.exam_dt <= a.exam_dt + INTERVAL '90' DAY
)
SELECT primary_report_identifier, accession_number, epic_mrn, patient_mpi,
       resolved_epic_mrn, resolved_mpi, scout_patient_id,
       requested_dt, observation_dt, message_dt, modality, service_name
FROM reports_latest_epic_view
WHERE year >= 2023
  AND primary_report_identifier IN (SELECT a_id FROM pairs UNION SELECT b_id FROM pairs)
ORDER BY scout_patient_id, COALESCE(requested_dt, observation_dt, message_dt)
```

For "how many patients", add `a.scout_patient_id` to `pairs` and end with `SELECT COUNT(DISTINCT scout_patient_id) FROM pairs`.
