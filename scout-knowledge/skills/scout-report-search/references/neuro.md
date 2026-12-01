# Neuro

## Stroke

1. **Ask which infarct ages count.** Hyperacute, acute, subacute and chronic infarcts answer different questions, and "stroke" alone may or may not include old infarcts. If the user didn't say, ask or say which you counted. Match each stage as its own word: `\bacute` skips hyperacute and subacute, and `(?:hyper|sub)?acute` takes all three. Diffusion wording is noisy (technique lines, "no restricted diffusion"), so match the infarct or stroke itself.
2. **Reports mix positive and negative regions.** A report can say "no acute infarction" for some regions and "acute infarction" for another, so a veto on the whole section drops real positives. Remove negated and chronic sentences, then match what's left, as in the example below.
3. **Diagnosis Codes:** `I63` acute ischemic stroke, `I61`/`I62` hemorrhage, `G45` TIA, `I69` sequelae of a past stroke (history, not an acute event). Tell the user which you used.
4. **Body part:** add a brain or head `service_name` predicate; on cardiac MR, "infarct" means a heart attack.

## Example: acute infarct on brain CT or MRI since 2025

```sql
WITH s AS (
  SELECT primary_report_identifier,
         CASE WHEN COALESCE(TRIM(report_section_impression), '') = ''
               AND COALESCE(TRIM(report_section_findings), '') = ''
               AND COALESCE(TRIM(report_section_addendum), '') = ''
              THEN report_text
              ELSE concat_ws(chr(10), report_section_impression, report_section_findings, report_section_addendum)
         END AS search_text
  FROM reports_latest
  WHERE year >= 2025
    AND modality IN ('CT', 'MR')
    AND REGEXP_LIKE(service_name, '(?i)(brain|head)')
    AND REGEXP_LIKE(report_text, '(?i)infarct|stroke')
), acute AS (
  SELECT primary_report_identifier
  FROM s
  WHERE REGEXP_LIKE(
          regexp_replace(search_text,
            '(?i)[^.]*((?<![a-zA-Z])no(?![a-zA-Z])|\bnot\b|without|free of|negative for|absence of|(?:rules?|ruled) out|chronic|remote|prior infarct|sequela)[^.]*', ''),
          '(?is)(?:\bacute[^.;:]{0,40}(?:infarct|stroke)|(?:infarct|stroke)[^.;:]{0,40}\bacute)')
)
SELECT primary_report_identifier, accession_number, epic_mrn, patient_mpi,
       requested_dt, observation_dt, message_dt, modality, service_name
FROM reports_latest
WHERE year >= 2025
  AND primary_report_identifier IN (SELECT primary_report_identifier FROM acute)
  AND (REGEXP_LIKE(COALESCE(report_section_impression, ''), '(?is)\bacute[^.;:]{0,40}(?:infarct|stroke)|(?:infarct|stroke)[^.;:]{0,40}\bacute')
       OR REGEXP_LIKE(COALESCE(report_section_findings, ''), '(?is)\bacute[^.;:]{0,40}(?:infarct|stroke)|(?:infarct|stroke)[^.;:]{0,40}\bacute')
       OR REGEXP_LIKE(COALESCE(report_section_addendum, ''), '(?is)\bacute[^.;:]{0,40}(?:infarct|stroke)|(?:infarct|stroke)[^.;:]{0,40}\bacute')
       OR (COALESCE(TRIM(report_section_impression), '') = ''
           AND COALESCE(TRIM(report_section_findings), '') = ''
           AND COALESCE(TRIM(report_section_addendum), '') = ''
           AND REGEXP_LIKE(report_text, '(?is)\bacute[^.;:]{0,40}(?:infarct|stroke)|(?:infarct|stroke)[^.;:]{0,40}\bacute')))
```

Add `OR any_match(diagnoses, d -> d.diagnosis_code LIKE 'I63%')` to both `WHERE` clauses if the user wants coded strokes too.
