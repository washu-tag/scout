# Liver: LI-RADS, HCC and liver surveillance

1. **Decide what you are counting.** Reports, patients, and observations (lesions) are different numbers. SQL can count reports or patients, not lesions, since one report can describe several observations, and it can't follow one observation across exams. If the user says "lesions", count reports or patients and say which or ask the user.

2. **Pick the system.**
   - Diagnostic categories: `LR-1` to `LR-5`, `LR-M`, `LR-TIV`, `LR-NC`, and treatment response `LR-TR`.
   - Surveillance categories: `US-1` negative, `US-2` subthreshold, `US-3` positive. A "concerning", "suspicious", or "positive" surveillance US means `US-3`. Ask whether `US-2` should count.
   - Don't filter on modality unless the user asks. LI-RADS categories show up on CT, MR, US, PET and NM reports, so break counts down by `modality` and let the user narrow it.

3. **Search the sections, as the core text-search rule says:** impression, findings and addendum, and `report_text` only when all three are blank.

4. **Mind the reference legend.** Many reports append a legend that lists the US categories ("US LI-RADS 2024 REFERENCE: US-1 Negative … US-3 Positive …", or "US LI-RADS SURVEILLANCE CATEGORY - DEFINITION" with "US-3 (Positive):" lines). The US pattern below skips its lines:
   ```
   regexp_replace(<text>, '(?is)\b(?:US\s+)?LI-?RADS\s+(?:(?:v?20\d\d\s+)?REFERENCE|SURVEILLANCE\s+CATEGORY\W{1,5}DEFINITION)\b.*', '')
   ```

5. **Match the category with every spelling.** Never use loose patterns like `LR.{0,20}5`, which match unrelated text. In SQL string literals, write one backslash.
   - LR-5: `(?i)\bLR[-\s]{0,2}5\b(?!\.\d)|\bLI-?RADS[-:\s]{0,3}(category[-:\s]{0,3})?5\b(?!\.\d)`. That covers `LR-5`, `LR 5`, `LR5`, `LR- 5`, `LI-RADS 5`, `LIRADS-5`, `LI-RADS: 5` and `LI-RADS category: LR-5`. The `(?!\.\d)` skips measurements labelled LR (left-right), like `LR 5.2 cm`.
   - LR-4 or LR-5: the same with `[45]` in place of `5`.
   - LR-M: `(?i)\bLR[-\s]{0,2}M\b`. LR-TIV: `(?i)\bLR[-\s]{0,2}TIV\b`.
   - US categories: `(?i)\bUS[-\s]{0,2}[123]\b(?!\s+\(?(?:Negative|Subthreshold|Positive)\)?:)` (`3` in place of `[123]` for US-3 only). That covers `US-3`, `US 3` and `US3`. The lookahead skips the legend's own lines (`US-1 Negative:`, `US-3 (Positive):`). Keep it even after cutting the legend: the report viewer highlights by rerunning your pattern on the full report.
   - Treatment response, also written `LR TR`, `LRTR`, `LI-RADS-TR`, `LR-Viable`, `LR-Nonviable`, `LR-Equivocal`: `(?i)\bLR[-\s]{0,2}TR\b|\bLI-?RADS[-\s]TR\b|\bLR[-\s]{0,2}(viable|nonviable|equivocal)`.

6. **Drop mentions that are not this exam's category.** Veto each section's category match when one of these cues comes before it in the same clause, the same way core vetoes negations: `NOT REGEXP_LIKE(<section>, '(?i)(?:<cues>)[^.;:]*<category>')`. The cues: treatment (`treated`, `TACE`, `TARE`, ablation, radioembolization, `status post`, `s/p`), `pretreatment`, `previously`, treatment response, and "no" before the category ("No LR-4 or LR-5 observation"), with at most four plain words between them so "no threshold growth, LR-3" stays: `\bno\b(?:\s+\w+){0,4}\s+(?=LR|LI-?RADS)`. Only add a cue if your sample shows a wrong match.

7. **Sample once, then count.** Run one small query (`LIMIT 10`) that returns the evidence. If the matches look right, count and answer. Only fix the pattern and sample again if a match is clearly wrong; two samples is the most you need.

8. **Don't use diagnosis codes as a stand-in.** C22.0 is liver cancer, including treated and known HCC. It is not LR-5. Only use diagnosis codes when the user asks for HCC diagnoses.

For "then", "within N days", or other questions that compare exams over time, also read `references/longitudinal.md`.

## Example: current-exam LR-5 since 2025

```sql
SELECT primary_report_identifier, accession_number, epic_mrn, patient_mpi,
       message_dt, modality, service_name
FROM reports_latest
WHERE year >= 2025
  AND ((REGEXP_LIKE(COALESCE(report_section_impression, ''), '(?i)\bLR[-\s]{0,2}5\b(?!\.\d)|\bLI-?RADS[-:\s]{0,3}(?:category[-:\s]{0,3})?5\b(?!\.\d)')
         AND NOT REGEXP_LIKE(COALESCE(report_section_impression, ''), '(?i)(?:\btreated\b|\bTACE\b|\bTARE\b|ablat|radioembol|status post|\bs/p\b|pre-?treatment|previously|\bLR[-\s]{0,2}TR\b|\bLR[-\s]{0,2}(?:viable|nonviable|equivocal)|\bno\b(?:\s+\w+){0,4}\s+(?=LR|LI-?RADS))[^.;:]*(?:\bLR[-\s]{0,2}5\b(?!\.\d)|\bLI-?RADS[-:\s]{0,3}(?:category[-:\s]{0,3})?5\b(?!\.\d))'))
       OR (REGEXP_LIKE(COALESCE(report_section_findings, ''), '(?i)\bLR[-\s]{0,2}5\b(?!\.\d)|\bLI-?RADS[-:\s]{0,3}(?:category[-:\s]{0,3})?5\b(?!\.\d)')
         AND NOT REGEXP_LIKE(COALESCE(report_section_findings, ''), '(?i)(?:\btreated\b|\bTACE\b|\bTARE\b|ablat|radioembol|status post|\bs/p\b|pre-?treatment|previously|\bLR[-\s]{0,2}TR\b|\bLR[-\s]{0,2}(?:viable|nonviable|equivocal)|\bno\b(?:\s+\w+){0,4}\s+(?=LR|LI-?RADS))[^.;:]*(?:\bLR[-\s]{0,2}5\b(?!\.\d)|\bLI-?RADS[-:\s]{0,3}(?:category[-:\s]{0,3})?5\b(?!\.\d))'))
       OR (REGEXP_LIKE(COALESCE(report_section_addendum, ''), '(?i)\bLR[-\s]{0,2}5\b(?!\.\d)|\bLI-?RADS[-:\s]{0,3}(?:category[-:\s]{0,3})?5\b(?!\.\d)')
         AND NOT REGEXP_LIKE(COALESCE(report_section_addendum, ''), '(?i)(?:\btreated\b|\bTACE\b|\bTARE\b|ablat|radioembol|status post|\bs/p\b|pre-?treatment|previously|\bLR[-\s]{0,2}TR\b|\bLR[-\s]{0,2}(?:viable|nonviable|equivocal)|\bno\b(?:\s+\w+){0,4}\s+(?=LR|LI-?RADS))[^.;:]*(?:\bLR[-\s]{0,2}5\b(?!\.\d)|\bLI-?RADS[-:\s]{0,3}(?:category[-:\s]{0,3})?5\b(?!\.\d))'))
       OR (COALESCE(TRIM(report_section_impression), '') = ''
         AND COALESCE(TRIM(report_section_findings), '') = ''
         AND COALESCE(TRIM(report_section_addendum), '') = ''
         AND REGEXP_LIKE(report_text, '(?i)\bLR[-\s]{0,2}5\b(?!\.\d)|\bLI-?RADS[-:\s]{0,3}(?:category[-:\s]{0,3})?5\b(?!\.\d)')
         AND NOT REGEXP_LIKE(report_text, '(?i)(?:\btreated\b|\bTACE\b|\bTARE\b|ablat|radioembol|status post|\bs/p\b|pre-?treatment|previously|\bLR[-\s]{0,2}TR\b|\bLR[-\s]{0,2}(?:viable|nonviable|equivocal)|\bno\b(?:\s+\w+){0,4}\s+(?=LR|LI-?RADS))[^.;:]*(?:\bLR[-\s]{0,2}5\b(?!\.\d)|\bLI-?RADS[-:\s]{0,3}(?:category[-:\s]{0,3})?5\b(?!\.\d))')))
ORDER BY epic_mrn, patient_mpi, message_dt
```

For evidence when sampling, add `regexp_extract(report_section_impression, '(?is).{0,150}(?:<category>).{0,150}')` to the `SELECT`, and the same for findings.

## Example: LR-3 to LR-4 or LR-5 within 6 months since 2024

The steps are in `references/longitudinal.md`; here they are with this reference's patterns and drop cues. This finds patients with an LR-3 exam followed by an LR-4 or LR-5 exam. It can't tell whether it's the same observation, since a patient may have several, so call the results candidate progressions, not confirmed ones.

```sql
WITH lr3 AS (
  SELECT primary_report_identifier, scout_patient_id,
         message_dt
  FROM reports_latest_epic_view
  WHERE year >= 2024
    AND ((REGEXP_LIKE(COALESCE(report_section_impression, ''), '(?i)\bLR[-\s]{0,2}3\b(?!\.\d)|\bLI-?RADS[-:\s]{0,3}(?:category[-:\s]{0,3})?3\b(?!\.\d)')
           AND NOT REGEXP_LIKE(COALESCE(report_section_impression, ''), '(?i)(?:\btreated\b|\bTACE\b|\bTARE\b|ablat|radioembol|status post|\bs/p\b|pre-?treatment|previously|\bLR[-\s]{0,2}TR\b|\bLR[-\s]{0,2}(?:viable|nonviable|equivocal)|\bno\b(?:\s+\w+){0,4}\s+(?=LR|LI-?RADS))[^.;:]*(?:\bLR[-\s]{0,2}3\b(?!\.\d)|\bLI-?RADS[-:\s]{0,3}(?:category[-:\s]{0,3})?3\b(?!\.\d))'))
         OR (REGEXP_LIKE(COALESCE(report_section_findings, ''), '(?i)\bLR[-\s]{0,2}3\b(?!\.\d)|\bLI-?RADS[-:\s]{0,3}(?:category[-:\s]{0,3})?3\b(?!\.\d)')
           AND NOT REGEXP_LIKE(COALESCE(report_section_findings, ''), '(?i)(?:\btreated\b|\bTACE\b|\bTARE\b|ablat|radioembol|status post|\bs/p\b|pre-?treatment|previously|\bLR[-\s]{0,2}TR\b|\bLR[-\s]{0,2}(?:viable|nonviable|equivocal)|\bno\b(?:\s+\w+){0,4}\s+(?=LR|LI-?RADS))[^.;:]*(?:\bLR[-\s]{0,2}3\b(?!\.\d)|\bLI-?RADS[-:\s]{0,3}(?:category[-:\s]{0,3})?3\b(?!\.\d))'))
         OR (REGEXP_LIKE(COALESCE(report_section_addendum, ''), '(?i)\bLR[-\s]{0,2}3\b(?!\.\d)|\bLI-?RADS[-:\s]{0,3}(?:category[-:\s]{0,3})?3\b(?!\.\d)')
           AND NOT REGEXP_LIKE(COALESCE(report_section_addendum, ''), '(?i)(?:\btreated\b|\bTACE\b|\bTARE\b|ablat|radioembol|status post|\bs/p\b|pre-?treatment|previously|\bLR[-\s]{0,2}TR\b|\bLR[-\s]{0,2}(?:viable|nonviable|equivocal)|\bno\b(?:\s+\w+){0,4}\s+(?=LR|LI-?RADS))[^.;:]*(?:\bLR[-\s]{0,2}3\b(?!\.\d)|\bLI-?RADS[-:\s]{0,3}(?:category[-:\s]{0,3})?3\b(?!\.\d))'))
         OR (COALESCE(TRIM(report_section_impression), '') = ''
           AND COALESCE(TRIM(report_section_findings), '') = ''
           AND COALESCE(TRIM(report_section_addendum), '') = ''
           AND REGEXP_LIKE(report_text, '(?i)\bLR[-\s]{0,2}3\b(?!\.\d)|\bLI-?RADS[-:\s]{0,3}(?:category[-:\s]{0,3})?3\b(?!\.\d)')
           AND NOT REGEXP_LIKE(report_text, '(?i)(?:\btreated\b|\bTACE\b|\bTARE\b|ablat|radioembol|status post|\bs/p\b|pre-?treatment|previously|\bLR[-\s]{0,2}TR\b|\bLR[-\s]{0,2}(?:viable|nonviable|equivocal)|\bno\b(?:\s+\w+){0,4}\s+(?=LR|LI-?RADS))[^.;:]*(?:\bLR[-\s]{0,2}3\b(?!\.\d)|\bLI-?RADS[-:\s]{0,3}(?:category[-:\s]{0,3})?3\b(?!\.\d))')))
), lr45 AS (
  SELECT primary_report_identifier, scout_patient_id,
         message_dt
  FROM reports_latest_epic_view
  WHERE year >= 2024
    AND ((REGEXP_LIKE(COALESCE(report_section_impression, ''), '(?i)\bLR[-\s]{0,2}[45]\b(?!\.\d)|\bLI-?RADS[-:\s]{0,3}(?:category[-:\s]{0,3})?[45]\b(?!\.\d)')
           AND NOT REGEXP_LIKE(COALESCE(report_section_impression, ''), '(?i)(?:\btreated\b|\bTACE\b|\bTARE\b|ablat|radioembol|status post|\bs/p\b|pre-?treatment|previously|\bLR[-\s]{0,2}TR\b|\bLR[-\s]{0,2}(?:viable|nonviable|equivocal)|\bno\b(?:\s+\w+){0,4}\s+(?=LR|LI-?RADS))[^.;:]*(?:\bLR[-\s]{0,2}[45]\b(?!\.\d)|\bLI-?RADS[-:\s]{0,3}(?:category[-:\s]{0,3})?[45]\b(?!\.\d))'))
         OR (REGEXP_LIKE(COALESCE(report_section_findings, ''), '(?i)\bLR[-\s]{0,2}[45]\b(?!\.\d)|\bLI-?RADS[-:\s]{0,3}(?:category[-:\s]{0,3})?[45]\b(?!\.\d)')
           AND NOT REGEXP_LIKE(COALESCE(report_section_findings, ''), '(?i)(?:\btreated\b|\bTACE\b|\bTARE\b|ablat|radioembol|status post|\bs/p\b|pre-?treatment|previously|\bLR[-\s]{0,2}TR\b|\bLR[-\s]{0,2}(?:viable|nonviable|equivocal)|\bno\b(?:\s+\w+){0,4}\s+(?=LR|LI-?RADS))[^.;:]*(?:\bLR[-\s]{0,2}[45]\b(?!\.\d)|\bLI-?RADS[-:\s]{0,3}(?:category[-:\s]{0,3})?[45]\b(?!\.\d))'))
         OR (REGEXP_LIKE(COALESCE(report_section_addendum, ''), '(?i)\bLR[-\s]{0,2}[45]\b(?!\.\d)|\bLI-?RADS[-:\s]{0,3}(?:category[-:\s]{0,3})?[45]\b(?!\.\d)')
           AND NOT REGEXP_LIKE(COALESCE(report_section_addendum, ''), '(?i)(?:\btreated\b|\bTACE\b|\bTARE\b|ablat|radioembol|status post|\bs/p\b|pre-?treatment|previously|\bLR[-\s]{0,2}TR\b|\bLR[-\s]{0,2}(?:viable|nonviable|equivocal)|\bno\b(?:\s+\w+){0,4}\s+(?=LR|LI-?RADS))[^.;:]*(?:\bLR[-\s]{0,2}[45]\b(?!\.\d)|\bLI-?RADS[-:\s]{0,3}(?:category[-:\s]{0,3})?[45]\b(?!\.\d))'))
         OR (COALESCE(TRIM(report_section_impression), '') = ''
           AND COALESCE(TRIM(report_section_findings), '') = ''
           AND COALESCE(TRIM(report_section_addendum), '') = ''
           AND REGEXP_LIKE(report_text, '(?i)\bLR[-\s]{0,2}[45]\b(?!\.\d)|\bLI-?RADS[-:\s]{0,3}(?:category[-:\s]{0,3})?[45]\b(?!\.\d)')
           AND NOT REGEXP_LIKE(report_text, '(?i)(?:\btreated\b|\bTACE\b|\bTARE\b|ablat|radioembol|status post|\bs/p\b|pre-?treatment|previously|\bLR[-\s]{0,2}TR\b|\bLR[-\s]{0,2}(?:viable|nonviable|equivocal)|\bno\b(?:\s+\w+){0,4}\s+(?=LR|LI-?RADS))[^.;:]*(?:\bLR[-\s]{0,2}[45]\b(?!\.\d)|\bLI-?RADS[-:\s]{0,3}(?:category[-:\s]{0,3})?[45]\b(?!\.\d))')))
), pairs AS (
  SELECT a.primary_report_identifier AS a_id, b.primary_report_identifier AS b_id
  FROM lr3 a
  JOIN lr45 b ON a.scout_patient_id = b.scout_patient_id
  WHERE b.message_dt > a.message_dt
    AND b.message_dt <= a.message_dt + INTERVAL '6' MONTH
)
SELECT primary_report_identifier, accession_number, epic_mrn, patient_mpi,
       resolved_epic_mrn, resolved_mpi, scout_patient_id,
       message_dt, modality, service_name
FROM reports_latest_epic_view r
JOIN (SELECT a_id AS id FROM pairs UNION SELECT b_id FROM pairs) ids ON r.primary_report_identifier = ids.id
WHERE r.year >= 2024
  AND (REGEXP_LIKE(COALESCE(report_section_impression, ''), '(?i)\bLR[-\s]{0,2}[345]\b(?!\.\d)|\bLI-?RADS[-:\s]{0,3}(category[-:\s]{0,3})?[345]\b(?!\.\d)')
       OR REGEXP_LIKE(COALESCE(report_section_findings, ''), '(?i)\bLR[-\s]{0,2}[345]\b(?!\.\d)|\bLI-?RADS[-:\s]{0,3}(category[-:\s]{0,3})?[345]\b(?!\.\d)')
       OR REGEXP_LIKE(COALESCE(report_section_addendum, ''), '(?i)\bLR[-\s]{0,2}[345]\b(?!\.\d)|\bLI-?RADS[-:\s]{0,3}(category[-:\s]{0,3})?[345]\b(?!\.\d)')
       OR (COALESCE(TRIM(report_section_impression), '') = ''
           AND COALESCE(TRIM(report_section_findings), '') = ''
           AND COALESCE(TRIM(report_section_addendum), '') = ''
           AND REGEXP_LIKE(report_text, '(?i)\bLR[-\s]{0,2}[345]\b(?!\.\d)|\bLI-?RADS[-:\s]{0,3}(category[-:\s]{0,3})?[345]\b(?!\.\d)')))
ORDER BY scout_patient_id, message_dt
```

For "how many patients", add `a.scout_patient_id` to `pairs` and end with `SELECT COUNT(DISTINCT scout_patient_id) FROM pairs`.
