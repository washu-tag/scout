---
name: scout-report-search
description: How to search radiology report text for findings, diseases and scored categories: synonym and proximity patterns, handling negated and historical mentions, and clinical domain references. Use whenever answering depends on what reports say, including before a chart or a comparison of a patient's exams over time.
---

# Searching report text

The core rules cover which columns to search, the `report_text` fallback, `\b` on short abbreviations, and one backslash in SQL strings. This skill covers building the pattern and excluding negated mentions.

## Building the pattern

Use `REGEXP_LIKE` with `(?is)` (case-insensitive, dotall) and two ingredients:

1. **Synonym alternation:** non-capturing groups covering the medically equivalent terms, with optional groups for singular, plural and adjective forms.
2. **Proximity:** `(?:A[^.;:]{0,N}B|B[^.;:]{0,N}A)`, N 30 to 60. Never `.{0,N}`: it runs past the sentence end, where the negation can't follow. Put both word orders in the one alternation; as two patterns, only one ends up negated.

Synonyms to build from:

```
Pulmonary              (?:pulmonary|lung)
Nodule                 (?:nodul(?:es?|ar))
Mass or lesion         (?:mass(?:es)?|lesions?)
Cancer                 (?:cancer|carcinoma|maligna(?:nt|ncy)|neoplas(?:m|tic))
Suspicious             (?:suspicious|concerning|worrisome)
Metastasis             (?:metasta(?:sis|ses|tic)?|mets)
Pulmonary embolism     (?:pulmonary embol(?:ism|i|us)|\bPE\b)
```

Brain metastasis, both word orders:

```
(?is)(?:(?:metasta(?:sis|ses|tic)?|mets)[^.;:]{0,50}(?:brain|cerebr(?:al|um)|intracranial)|(?:brain|cerebr(?:al|um)|intracranial)[^.;:]{0,50}(?:metasta(?:sis|ses|tic)?|mets))
```

## Excluding negated mentions

Reports often state that a finding is absent ("No evidence of pulmonary nodule", "Negative for mass"). Those match the positive pattern, so exclude them:

- **The negation pattern** is a cue, then anything up to the sentence end, then the positive pattern: `(?is)(?:<cue>)[^.;:]*<positive>`. Use `[^.;:]*`, never a counted window: "No intracranial mass, hemorrhage or ischemic infarct" puts 43 characters between the cue and "infarct".
- **Cues:** `(?<![a-zA-Z])no(?![a-zA-Z])`, `without`, `negative for`, `absence of`, `(?:rules?|ruled) out`, `excludes?`, `denies?`. Bare `no` matches inside "node" and "noted", so it needs the letter lookarounds. Trino allows only fixed-width lookbehind, which these are.
- **Each source gets its own veto.** Never one `AND NOT` covering every section: it can't see the `report_text` fallback, and a negated mention in findings would discard a positive impression.
- **Diagnosis codes bypass the veto.** A row with a matching code is positive whatever the text says; "no acute infarct" may describe this exam while another exam confirmed the diagnosis.

## Template

```sql
WHERE (
  any_match(diagnoses, d -> d.diagnosis_code LIKE '<code>%')
  OR (REGEXP_LIKE(COALESCE(report_section_impression, ''), '(?is)<positive>')
      AND NOT REGEXP_LIKE(COALESCE(report_section_impression, ''), '(?is)(?:<cues>)[^.;:]*<positive>'))
  OR (REGEXP_LIKE(COALESCE(report_section_findings, ''), '(?is)<positive>')
      AND NOT REGEXP_LIKE(COALESCE(report_section_findings, ''), '(?is)(?:<cues>)[^.;:]*<positive>'))
  OR (REGEXP_LIKE(COALESCE(report_section_addendum, ''), '(?is)<positive>')
      AND NOT REGEXP_LIKE(COALESCE(report_section_addendum, ''), '(?is)(?:<cues>)[^.;:]*<positive>'))
  OR (COALESCE(TRIM(report_section_impression), '') = ''
      AND COALESCE(TRIM(report_section_findings), '') = ''
      AND COALESCE(TRIM(report_section_addendum), '') = ''
      AND REGEXP_LIKE(report_text, '(?is)<positive>')
      AND NOT REGEXP_LIKE(report_text, '(?is)(?:<cues>)[^.;:]*<positive>'))
)
```

Paste the same `<positive>` everywhere it appears, so every source is matched and vetoed the same way.

## Full example

Chest CTs showing a pulmonary nodule, mass or lesion, or coded R91.1:

```sql
SELECT primary_report_identifier, accession_number, epic_mrn, patient_mpi,
       requested_dt, observation_dt, message_dt, modality, service_name
FROM reports_latest
WHERE modality = 'CT'
  AND REGEXP_LIKE(service_name, '(?i)(chest|thorax|lung)')
  AND (
    any_match(diagnoses, d -> d.diagnosis_code LIKE 'R91.1%')
    OR (REGEXP_LIKE(COALESCE(report_section_impression, ''), '(?is)(?:(?:pulmonary|lung)[^.;:]{0,30}(?:nodul(?:es?|ar)|mass(?:es)?|lesion)|(?:nodul(?:es?|ar)|mass(?:es)?|lesion)[^.;:]{0,30}(?:pulmonary|lung))')
        AND NOT REGEXP_LIKE(COALESCE(report_section_impression, ''), '(?is)(?:(?<![a-zA-Z])no(?![a-zA-Z])|without|negative for|absence of|(?:rules?|ruled) out|excludes?|denies?)[^.;:]*(?:(?:pulmonary|lung)[^.;:]{0,30}(?:nodul(?:es?|ar)|mass(?:es)?|lesion)|(?:nodul(?:es?|ar)|mass(?:es)?|lesion)[^.;:]{0,30}(?:pulmonary|lung))'))
    OR (REGEXP_LIKE(COALESCE(report_section_findings, ''), '(?is)(?:(?:pulmonary|lung)[^.;:]{0,30}(?:nodul(?:es?|ar)|mass(?:es)?|lesion)|(?:nodul(?:es?|ar)|mass(?:es)?|lesion)[^.;:]{0,30}(?:pulmonary|lung))')
        AND NOT REGEXP_LIKE(COALESCE(report_section_findings, ''), '(?is)(?:(?<![a-zA-Z])no(?![a-zA-Z])|without|negative for|absence of|(?:rules?|ruled) out|excludes?|denies?)[^.;:]*(?:(?:pulmonary|lung)[^.;:]{0,30}(?:nodul(?:es?|ar)|mass(?:es)?|lesion)|(?:nodul(?:es?|ar)|mass(?:es)?|lesion)[^.;:]{0,30}(?:pulmonary|lung))'))
    OR (REGEXP_LIKE(COALESCE(report_section_addendum, ''), '(?is)(?:(?:pulmonary|lung)[^.;:]{0,30}(?:nodul(?:es?|ar)|mass(?:es)?|lesion)|(?:nodul(?:es?|ar)|mass(?:es)?|lesion)[^.;:]{0,30}(?:pulmonary|lung))')
        AND NOT REGEXP_LIKE(COALESCE(report_section_addendum, ''), '(?is)(?:(?<![a-zA-Z])no(?![a-zA-Z])|without|negative for|absence of|(?:rules?|ruled) out|excludes?|denies?)[^.;:]*(?:(?:pulmonary|lung)[^.;:]{0,30}(?:nodul(?:es?|ar)|mass(?:es)?|lesion)|(?:nodul(?:es?|ar)|mass(?:es)?|lesion)[^.;:]{0,30}(?:pulmonary|lung))'))
    OR (COALESCE(TRIM(report_section_impression), '') = ''
        AND COALESCE(TRIM(report_section_findings), '') = ''
        AND COALESCE(TRIM(report_section_addendum), '') = ''
        AND REGEXP_LIKE(report_text, '(?is)(?:(?:pulmonary|lung)[^.;:]{0,30}(?:nodul(?:es?|ar)|mass(?:es)?|lesion)|(?:nodul(?:es?|ar)|mass(?:es)?|lesion)[^.;:]{0,30}(?:pulmonary|lung))')
        AND NOT REGEXP_LIKE(report_text, '(?is)(?:(?<![a-zA-Z])no(?![a-zA-Z])|without|negative for|absence of|(?:rules?|ruled) out|excludes?|denies?)[^.;:]*(?:(?:pulmonary|lung)[^.;:]{0,30}(?:nodul(?:es?|ar)|mass(?:es)?|lesion)|(?:nodul(?:es?|ar)|mass(?:es)?|lesion)[^.;:]{0,30}(?:pulmonary|lung))'))
  )
```

## References

Read the ones that match the question before writing SQL:

- `references/liver.md`: liver: LI-RADS (LR and US categories), HCC, liver surveillance and treatment response. Categories need whole-sentence removal instead of the negation veto above, and the reference block cut.
- `references/longitudinal.md`: comparing a patient's exams over time: A then B, within N days, progression between categories, follow-up imaging. Use it with the clinical domain reference for the events.
