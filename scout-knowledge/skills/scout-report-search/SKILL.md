---
name: scout-report-search
description: How to search radiology report text for findings, diseases and scored categories, including negated and historical mentions, with references for clinical domains. Use whenever answering depends on what reports say, including before a chart or a comparison of a patient's exams over time.
---

# Searching report text

The core rules cover which columns to search, the `report_text` fallback, proximity, `\b`, one backslash, and the sentence check for negation. This skill has an example and clinical domain references.

## Example

Build the pattern with `REGEXP_LIKE`, `(?is)` and an alternation of the medically equivalent terms, with optional groups for singular, plural and adjective forms. Chest CTs showing a pulmonary nodule, mass or lesion, or coded R91.1:

```sql
SELECT primary_report_identifier, accession_number, epic_mrn, patient_mpi,
       requested_dt, observation_dt, message_dt, modality, service_name
FROM reports_latest
WHERE modality = 'CT'
  AND REGEXP_LIKE(service_name, '(?i)(chest|thorax|lung)')
  AND (
    any_match(diagnoses, d -> d.diagnosis_code LIKE 'R91.1%')
    OR (REGEXP_LIKE(COALESCE(report_section_impression, ''), '(?is)(?:(?:pulmonary|lung)[^.;:]{0,30}(?:nodul(?:es?|ar)|mass(?:es)?|lesion)|(?:nodul(?:es?|ar)|mass(?:es)?|lesion)[^.;:]{0,30}(?:pulmonary|lung))')
     AND any_match(split(COALESCE(report_section_impression, ''), '.'), s -> REGEXP_LIKE(s, '(?is)(?:(?:pulmonary|lung)[^.;:]{0,30}(?:nodul(?:es?|ar)|mass(?:es)?|lesion)|(?:nodul(?:es?|ar)|mass(?:es)?|lesion)[^.;:]{0,30}(?:pulmonary|lung))')
           AND NOT REGEXP_LIKE(s, '(?is)(?:(?<![a-zA-Z])no(?![a-zA-Z])|without|negative for|absence of|(?:rules?|ruled) out|excludes?|denies?)[^.;:]*(?:(?:pulmonary|lung)[^.;:]{0,30}(?:nodul(?:es?|ar)|mass(?:es)?|lesion)|(?:nodul(?:es?|ar)|mass(?:es)?|lesion)[^.;:]{0,30}(?:pulmonary|lung))')))
    OR (REGEXP_LIKE(COALESCE(report_section_findings, ''), '(?is)(?:(?:pulmonary|lung)[^.;:]{0,30}(?:nodul(?:es?|ar)|mass(?:es)?|lesion)|(?:nodul(?:es?|ar)|mass(?:es)?|lesion)[^.;:]{0,30}(?:pulmonary|lung))')
     AND any_match(split(COALESCE(report_section_findings, ''), '.'), s -> REGEXP_LIKE(s, '(?is)(?:(?:pulmonary|lung)[^.;:]{0,30}(?:nodul(?:es?|ar)|mass(?:es)?|lesion)|(?:nodul(?:es?|ar)|mass(?:es)?|lesion)[^.;:]{0,30}(?:pulmonary|lung))')
           AND NOT REGEXP_LIKE(s, '(?is)(?:(?<![a-zA-Z])no(?![a-zA-Z])|without|negative for|absence of|(?:rules?|ruled) out|excludes?|denies?)[^.;:]*(?:(?:pulmonary|lung)[^.;:]{0,30}(?:nodul(?:es?|ar)|mass(?:es)?|lesion)|(?:nodul(?:es?|ar)|mass(?:es)?|lesion)[^.;:]{0,30}(?:pulmonary|lung))')))
    OR (REGEXP_LIKE(COALESCE(report_section_addendum, ''), '(?is)(?:(?:pulmonary|lung)[^.;:]{0,30}(?:nodul(?:es?|ar)|mass(?:es)?|lesion)|(?:nodul(?:es?|ar)|mass(?:es)?|lesion)[^.;:]{0,30}(?:pulmonary|lung))')
     AND any_match(split(COALESCE(report_section_addendum, ''), '.'), s -> REGEXP_LIKE(s, '(?is)(?:(?:pulmonary|lung)[^.;:]{0,30}(?:nodul(?:es?|ar)|mass(?:es)?|lesion)|(?:nodul(?:es?|ar)|mass(?:es)?|lesion)[^.;:]{0,30}(?:pulmonary|lung))')
           AND NOT REGEXP_LIKE(s, '(?is)(?:(?<![a-zA-Z])no(?![a-zA-Z])|without|negative for|absence of|(?:rules?|ruled) out|excludes?|denies?)[^.;:]*(?:(?:pulmonary|lung)[^.;:]{0,30}(?:nodul(?:es?|ar)|mass(?:es)?|lesion)|(?:nodul(?:es?|ar)|mass(?:es)?|lesion)[^.;:]{0,30}(?:pulmonary|lung))')))
    OR (COALESCE(TRIM(report_section_impression), '') = ''
        AND COALESCE(TRIM(report_section_findings), '') = ''
        AND COALESCE(TRIM(report_section_addendum), '') = ''
        AND (REGEXP_LIKE(report_text, '(?is)(?:(?:pulmonary|lung)[^.;:]{0,30}(?:nodul(?:es?|ar)|mass(?:es)?|lesion)|(?:nodul(?:es?|ar)|mass(?:es)?|lesion)[^.;:]{0,30}(?:pulmonary|lung))')
         AND any_match(split(report_text, '.'), s -> REGEXP_LIKE(s, '(?is)(?:(?:pulmonary|lung)[^.;:]{0,30}(?:nodul(?:es?|ar)|mass(?:es)?|lesion)|(?:nodul(?:es?|ar)|mass(?:es)?|lesion)[^.;:]{0,30}(?:pulmonary|lung))')
               AND NOT REGEXP_LIKE(s, '(?is)(?:(?<![a-zA-Z])no(?![a-zA-Z])|without|negative for|absence of|(?:rules?|ruled) out|excludes?|denies?)[^.;:]*(?:(?:pulmonary|lung)[^.;:]{0,30}(?:nodul(?:es?|ar)|mass(?:es)?|lesion)|(?:nodul(?:es?|ar)|mass(?:es)?|lesion)[^.;:]{0,30}(?:pulmonary|lung))'))))
  )
```

Use the same positive pattern in every check, so each section is matched and vetoed the same way.

## References

Read the ones that match the question before writing SQL, and use their patterns as written. Add a variant only if a sample shows a miss, and say so.

- `references/liver.md`: liver: LI-RADS (LR and US categories), HCC, liver surveillance and treatment response. Categories need their own drop cues and the reference legend cut.
- `references/neuro.md`: neuro: stroke (which infarct ages count, reports that mix positive and negative regions, stroke codes).
- `references/longitudinal.md`: comparing a patient's exams over time: A then B, within N days, progression between categories, follow-up imaging. Use it with the clinical domain reference for the events.
