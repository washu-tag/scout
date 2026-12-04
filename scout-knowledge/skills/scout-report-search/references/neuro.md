# Neuro

## Stroke

1. **Ask which infarct ages count.** Hyperacute, acute, subacute and chronic infarcts answer different questions, and "stroke" alone may or may not include old infarcts. If the user didn't say, ask or say which you counted. Match each stage as its own word: `\bacute` skips hyperacute and subacute, and `(?:hyper|sub)?acute` takes all three. Diffusion wording is noisy (technique lines, "no restricted diffusion"), so match the infarct or stroke itself.
2. **Reports mix positive and negative regions.** "No acute infarct on the right; acute infarct in the left MCA territory" vetoes a whole section, so check each clause instead: split the section on periods and semicolons, and keep it if one clause has the positive with no cue before it, as in the example below. Don't split on commas, since "No hemorrhage, mass effect, or acute infarct" negates the whole list. Add the chronic, history and hedge cues (`consider`, `assess for`, `evaluate for`, `concern for`) to the core ones.
3. **Diagnosis Codes:** `I63` acute ischemic stroke, `I61`/`I62` hemorrhage, `G45` TIA, `I69` sequelae of a past stroke (history, not an acute event). Tell the user which you used.
4. **Body part:** add a brain or head `service_name` predicate; on cardiac MR, "infarct" means a heart attack.

## Example: acute infarct on brain CT or MRI since 2025

```sql
SELECT primary_report_identifier, accession_number, epic_mrn, patient_mpi,
       message_dt, modality, service_name
FROM reports_latest
WHERE year >= 2025
  AND modality IN ('CT', 'MR')
  AND REGEXP_LIKE(service_name, '(?i)(brain|head)')
  AND (
    any_match(diagnoses, d -> d.diagnosis_code LIKE 'I63%')
    OR (REGEXP_LIKE(COALESCE(report_section_impression, ''), '(?is)(?:\bacute[^.;:]{0,40}(?:infarct|stroke)|(?:infarct|stroke)[^.;:]{0,40}\bacute)')
     AND any_match(regexp_split(COALESCE(report_section_impression, ''), '[.;]'), c -> REGEXP_LIKE(c, '(?is)(?:\bacute[^.;:]{0,40}(?:infarct|stroke)|(?:infarct|stroke)[^.;:]{0,40}\bacute)')
           AND NOT REGEXP_LIKE(c, '(?is)(?:(?<![a-zA-Z])no(?![a-zA-Z])(?!\s+(?:\w+\s+)?(?:change|increase))|\bnot\b|without(?!\s+(?:IV\s+)?contrast)|free of|\bnegative\b|absence of|(?:rules?|ruled) out|excludes?|denies?|chronic|remote|prior infarct|sequela|\bassess for|\bevaluat(?:e|ion) for|\bconcern for|\bconsider\b)[^.;:]*(?:\bacute[^.;:]{0,40}(?:infarct|stroke)|(?:infarct|stroke)[^.;:]{0,40}\bacute)')))
    OR (REGEXP_LIKE(COALESCE(report_section_findings, ''), '(?is)(?:\bacute[^.;:]{0,40}(?:infarct|stroke)|(?:infarct|stroke)[^.;:]{0,40}\bacute)')
     AND any_match(regexp_split(COALESCE(report_section_findings, ''), '[.;]'), c -> REGEXP_LIKE(c, '(?is)(?:\bacute[^.;:]{0,40}(?:infarct|stroke)|(?:infarct|stroke)[^.;:]{0,40}\bacute)')
           AND NOT REGEXP_LIKE(c, '(?is)(?:(?<![a-zA-Z])no(?![a-zA-Z])(?!\s+(?:\w+\s+)?(?:change|increase))|\bnot\b|without(?!\s+(?:IV\s+)?contrast)|free of|\bnegative\b|absence of|(?:rules?|ruled) out|excludes?|denies?|chronic|remote|prior infarct|sequela|\bassess for|\bevaluat(?:e|ion) for|\bconcern for|\bconsider\b)[^.;:]*(?:\bacute[^.;:]{0,40}(?:infarct|stroke)|(?:infarct|stroke)[^.;:]{0,40}\bacute)')))
    OR (REGEXP_LIKE(COALESCE(report_section_addendum, ''), '(?is)(?:\bacute[^.;:]{0,40}(?:infarct|stroke)|(?:infarct|stroke)[^.;:]{0,40}\bacute)')
     AND any_match(regexp_split(COALESCE(report_section_addendum, ''), '[.;]'), c -> REGEXP_LIKE(c, '(?is)(?:\bacute[^.;:]{0,40}(?:infarct|stroke)|(?:infarct|stroke)[^.;:]{0,40}\bacute)')
           AND NOT REGEXP_LIKE(c, '(?is)(?:(?<![a-zA-Z])no(?![a-zA-Z])(?!\s+(?:\w+\s+)?(?:change|increase))|\bnot\b|without(?!\s+(?:IV\s+)?contrast)|free of|\bnegative\b|absence of|(?:rules?|ruled) out|excludes?|denies?|chronic|remote|prior infarct|sequela|\bassess for|\bevaluat(?:e|ion) for|\bconcern for|\bconsider\b)[^.;:]*(?:\bacute[^.;:]{0,40}(?:infarct|stroke)|(?:infarct|stroke)[^.;:]{0,40}\bacute)')))
    OR (COALESCE(TRIM(report_section_impression), '') = ''
        AND COALESCE(TRIM(report_section_findings), '') = ''
        AND COALESCE(TRIM(report_section_addendum), '') = ''
        AND (REGEXP_LIKE(report_text, '(?is)(?:\bacute[^.;:]{0,40}(?:infarct|stroke)|(?:infarct|stroke)[^.;:]{0,40}\bacute)')
         AND any_match(regexp_split(report_text, '[.;]'), c -> REGEXP_LIKE(c, '(?is)(?:\bacute[^.;:]{0,40}(?:infarct|stroke)|(?:infarct|stroke)[^.;:]{0,40}\bacute)')
               AND NOT REGEXP_LIKE(c, '(?is)(?:(?<![a-zA-Z])no(?![a-zA-Z])(?!\s+(?:\w+\s+)?(?:change|increase))|\bnot\b|without(?!\s+(?:IV\s+)?contrast)|free of|\bnegative\b|absence of|(?:rules?|ruled) out|excludes?|denies?|chronic|remote|prior infarct|sequela|\bassess for|\bevaluat(?:e|ion) for|\bconcern for|\bconsider\b)[^.;:]*(?:\bacute[^.;:]{0,40}(?:infarct|stroke)|(?:infarct|stroke)[^.;:]{0,40}\bacute)'))))
  )
ORDER BY epic_mrn, patient_mpi, message_dt
```

Drop the code arm if the user wants only what the reports say. `I63` doesn't say how old the infarct is, so mention that when the user asked for acute ones.
