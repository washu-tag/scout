---
name: scout-report-text-search
description: Detailed patterns for searching radiology report text for findings: synonym and proximity regexes, section fallback, and excluding negated mentions. Use when a cohort or count depends on what reports say (findings, impressions), not only on codes or exam type.
---

# Searching report text

For free-text findings, do not use literal `LIKE '%term%'` — radiologists use synonyms, morphological variants, and varying word order. Use `REGEXP_LIKE` with two ingredients:

1. **Synonym alternation** — non-capturing groups covering the medically equivalent terms. Collapse morphological variants with optional groups so one regex covers the singular/plural/adjective forms.
2. **Proximity matching** — `(?:A[^.;:]{0,N}B|B[^.;:]{0,N}A)`, N 30–60. Never `.{0,N}`: it runs past the sentence end, where the negation can't follow. Both word orders go in that one alternation — as two patterns, only one ends up negated.

**Search the section columns, not `report_text`.** `report_text` is the full report including HISTORY, COMPARISON, TECHNIQUE, and dictating-physician sig — searching it picks up *"history of pulmonary nodule"* in the HISTORY of a follow-up scan and includes the case as if it were a new finding. The parsed sections (`report_section_impression`, `report_section_findings`, `report_section_addendum`) contain only the diagnostic content where radiologists call out what they actually see. Yes, this means a regex call per section instead of one — the precision win is worth it. Search **all three** sections with `OR` since radiologists may surface a finding in any of them, and an addendum can add or correct one.

**`report_section_*` can be NULL.** Search safely:

```sql
WHERE (
  -- Each source carries its OWN veto. <negation_pattern> is
  -- '(?is)(?:<cues>)[^.;:]*<positive_pattern>' — see "Excluding negated mentions" below.
  (REGEXP_LIKE(COALESCE(report_section_impression, ''), '(?is)<positive_pattern>')
   AND NOT REGEXP_LIKE(COALESCE(report_section_impression, ''), '<negation_pattern>'))
  OR (REGEXP_LIKE(COALESCE(report_section_findings, ''), '(?is)<positive_pattern>')
   AND NOT REGEXP_LIKE(COALESCE(report_section_findings, ''), '<negation_pattern>'))
  OR (REGEXP_LIKE(COALESCE(report_section_addendum, ''), '(?is)<positive_pattern>')
   AND NOT REGEXP_LIKE(COALESCE(report_section_addendum, ''), '<negation_pattern>'))
  -- Reports without parsed sections: fall back to report_text, gated the same way.
  OR (COALESCE(TRIM(report_section_impression), '') = ''
      AND COALESCE(TRIM(report_section_findings), '') = ''
      AND COALESCE(TRIM(report_section_addendum), '') = ''
      AND REGEXP_LIKE(report_text, '(?is)<positive_pattern>')
      AND NOT REGEXP_LIKE(report_text, '<negation_pattern>'))
)
```

**Test the fallback with `COALESCE(TRIM(...), '') = ''`, never `IS NULL`.** Unparsed sections are usually the empty string, not NULL, and `IS NULL` cannot see those: the query searches blank strings, the fallback never fires, and the report is invisible with no error.

**Pair each source with its own veto; never write one `AND NOT` covering all of them.** A shared veto that inspects the section columns cannot see the fallback, whose positive came from `report_text` — so every negated mention in a section-less report enters the cohort. It also stops a negated mention in *findings* discarding a genuinely positive *impression*.

Same `COALESCE` wrapper inside `NOT REGEXP_LIKE` negation arms so NULL sections don't leak through the negation gate.

```sql
-- Pattern construction only — synonyms + proximity, both word orders in one alternation.
-- NOT a complete cohort query: add the negation veto and fallback from above.
WHERE (
  REGEXP_LIKE(COALESCE(report_section_impression, ''), '(?is)(?:(?:pulmonary|lung)[^.;:]{0,30}(?:nodul(?:es?|ar)|mass(?:es)?|lesion)|(?:nodul(?:es?|ar)|mass(?:es)?|lesion)[^.;:]{0,30}(?:pulmonary|lung))')
  OR REGEXP_LIKE(COALESCE(report_section_findings, ''), '(?is)(?:(?:pulmonary|lung)[^.;:]{0,30}(?:nodul(?:es?|ar)|mass(?:es)?|lesion)|(?:nodul(?:es?|ar)|mass(?:es)?|lesion)[^.;:]{0,30}(?:pulmonary|lung))')
)

-- "brain metastasis"
WHERE REGEXP_LIKE(COALESCE(report_section_impression, ''), '(?is)(?:(?:metasta(?:sis|ses|tic)?|mets)[^.;:]{0,50}(?:brain|cerebr(?:al|um)|intracranial)|(?:brain|cerebr(?:al|um)|intracranial)[^.;:]{0,50}(?:metasta(?:sis|ses|tic)?|mets))')
```

Synonym/variant cheat-sheet — generate alternations from these axes when relevant:

| Concept | Alternation pattern |
|---|---|
| Pulmonary | `(?:pulmonary\|lung)` |
| Nodule (any form) | `(?:nodul(?:es?\|ar))` |
| Mass / lesion | `(?:mass(?:es)?\|lesion(?:s)?)` |
| Cancer / malignancy | `(?:cancer\|carcinoma\|maligna(?:nt\|ncy)\|neoplas(?:m\|tic))` |
| Suspicious / concerning | `(?:suspicious\|concerning\|worrisome)` |
| Metastasis | `(?:metasta(?:sis\|ses\|tic)?\|mets)` |
| Pulmonary embolism | `(?:pulmonary embolism\|p\\.?e\\.?\|emboli)` |

Use `(?is)` flags: case-insensitive plus dotall. For the bare cue `no` — see negation rules below — use explicit letter-boundary lookarounds (`(?<![a-zA-Z])no(?![a-zA-Z])`); plain `\b` is not reliable in this regex flavor, but fixed-width negative lookbehind/lookahead are supported.

**Word boundaries on short clinical abbreviations.** When your `REGEXP_LIKE` includes any abbreviation ≤3 letters (`PE`, `MI`, `LV`, `RV`, `AKI`, `CHF`, etc.), wrap it in `\b...\b` or it will match inside longer words ("PE" inside "pectoralis", "MI" inside "miosis"). Same with `no`/`r/o` in negation patterns (use `(?<![a-zA-Z])no(?![a-zA-Z])` since Trino's regex engine needs fixed-width lookbehinds). Multi-word phrases generally don't need boundaries.

## Excluding negated mentions ("No pulmonary nodule")

Reports often state the absence of a finding ("No evidence of pulmonary nodule", "Negative for nodule", "Ruled out mass"). These match the positive regex above and falsely inflate the cohort.

**Two important rules apply together:**

1. **Diagnosis-coded matches bypass text negation.** If a row has a matching ICD diagnosis code, treat it as POSITIVE regardless of what the text says. The clinician coded the condition; trust that signal over a phrase like "no acute infarction" that may refer to *this* exam being clean while a separate exam confirmed the diagnosis. Apply the negation exclusion *only to the text-axis branch*, not to the diagnosis-axis branch.

2. **Use letter-boundary lookarounds on `no`.** Bare `no` matches inside `non-acute`, `node`, `noted`, etc. Wrap it as `(?<![a-zA-Z])no(?![a-zA-Z])`. The other phrases (`without`, `negative for`, `absence of`, `ruled out`, `excludes`, `denies`) are distinctive enough that no boundary is needed.

Canonical structure for cohort-building queries — diagnosis bypass + boundary-anchored "no":

```sql
WHERE (
  -- Diagnosis-axis: trust ICD codes, no negation filter
  any_match(diagnoses, d -> d.diagnosis_code LIKE 'I63%')
  OR (
    -- Text-axis: each source vetoed by its own negation
    (REGEXP_LIKE(COALESCE(report_section_impression, ''), '(?is)<positive_pattern>')
     AND NOT REGEXP_LIKE(COALESCE(report_section_impression, ''),
       '(?is)(?:(?<![a-zA-Z])no(?![a-zA-Z])|without|negative for|absence of|(?:rules?|ruled) out|excludes?|denies?)[^.;:]*<positive_pattern>'))
    OR (REGEXP_LIKE(COALESCE(report_section_findings, ''), '(?is)<positive_pattern>')
     AND NOT REGEXP_LIKE(COALESCE(report_section_findings, ''),
       '(?is)(?:(?<![a-zA-Z])no(?![a-zA-Z])|without|negative for|absence of|(?:rules?|ruled) out|excludes?|denies?)[^.;:]*<positive_pattern>'))
    OR (REGEXP_LIKE(COALESCE(report_section_addendum, ''), '(?is)<positive_pattern>')
     AND NOT REGEXP_LIKE(COALESCE(report_section_addendum, ''),
       '(?is)(?:(?<![a-zA-Z])no(?![a-zA-Z])|without|negative for|absence of|(?:rules?|ruled) out|excludes?|denies?)[^.;:]*<positive_pattern>'))
    OR (COALESCE(TRIM(report_section_impression), '') = ''
        AND COALESCE(TRIM(report_section_findings), '') = ''
        AND COALESCE(TRIM(report_section_addendum), '') = ''
        AND REGEXP_LIKE(report_text, '(?is)<positive_pattern>')
        AND NOT REGEXP_LIKE(report_text, '(?is)(?:(?<![a-zA-Z])no(?![a-zA-Z])|without|negative for|absence of|(?:rules?|ruled) out|excludes?|denies?)[^.;:]*<positive_pattern>'))
  )
)
```

Three other things to know:
- **`[^.;:]*`** — any distance, but not past the sentence end. Never a counted window: "No intracranial mass, hemorrhage or ischemic infarct seen" puts 43 characters between cue and finding, so `{0,40}` lets a plainly negative report through.
- **Trino does support negative lookbehind** (Joni regex engine), but only fixed-width lookbehind. Variable-length is rejected ("invalid pattern in look-behind"), so you can't do `(?<!\b(no|without)\b\W{1,40})...`. The fixed-width `(?<![a-zA-Z])` form used above is fine.
- **Negation phrases** to include: `(?<![a-zA-Z])no(?![a-zA-Z])`, `without`, `negative for`, `absence of`, `rule out` / `rules out` / `ruled out` (`(?:rules?|ruled) out`), `excludes`, `denies`.

## Full example

**Chest CTs showing a pulmonary nodule (diagnosis OR text-axis with `report_text` NULL-safe fallback, text negation excluded):**

```
scout_find_reports(
  sql=
    SELECT primary_report_identifier, accession_number, epic_mrn, patient_mpi,
           sending_facility, modality, service_name, message_dt,
           patient_age, sex
    FROM reports_latest
    WHERE modality = 'CT'
      AND REGEXP_LIKE(service_name, '(?i)(chest|thorax|lung)')
      AND (
        -- Diagnosis-axis: ICD codes bypass text-side negation
        any_match(diagnoses, d -> d.diagnosis_code LIKE 'R91.1%')
        -- Text-axis: one alternation, reused verbatim in each veto, so both word
        -- orders are excluded as well as matched and the fallback is gated too.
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
    LIMIT 50000
  sql_explanation="These are chest CTs that call out a pulmonary nodule, mass, or lesion in the impression, findings or addendum, or that carry an R91.1 solitary-pulmonary-nodule diagnosis code. Mentions that only rule the finding out, such as 'no nodule' or 'without mass', are left out, though any report with a matching diagnosis code is always kept. You are seeing one report per study, its most recent read (reports_latest).",
)
```
