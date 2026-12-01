# Liver: LI-RADS, HCC and liver surveillance

1. **Decide what you are counting.** Reports, patients, and observations (lesions) are different numbers. SQL can count reports or patients, not lesions, since one report can describe several observations. If the user says "lesions", count reports or patients and say which or ask the user.

2. **Pick the system.**
   - Diagnostic categories: `LR-1` to `LR-5`, `LR-M`, `LR-TIV`, `LR-NC`, and treatment response `LR-TR`.
   - Surveillance categories: `US-1` negative, `US-2` subthreshold, `US-3` positive. A "concerning", "suspicious", or "positive" surveillance US means `US-3`. Ask whether `US-2` should count.
   - Don't filter on modality unless the user asks. LI-RADS categories show up on CT, MR, US, PET and NM reports, so break counts down by `modality` and let the user narrow it.

3. **Search the sections, as the core text-search rule says:** impression, findings and addendum, and `report_text` only when all three are blank.

4. **Always cut the reference legend.** Many reports append a legend that lists every category ("US LI-RADS 2024 REFERENCE: US-1 Negative … US-3 Positive …"), so it matches every category search. Remove it from the text before matching:
   ```
   regexp_replace(<text>, '(?is)\b(?:US\s+)?LI-?RADS\s+(?:v?20\d\d\s+)?REFERENCE\b.*', '')
   ```

5. **Match the category with every spelling.** Never use loose patterns like `LR.{0,20}5`, which match unrelated text. In SQL string literals, write one backslash.
   - LR-5: `(?i)\bLR[-\s]{0,2}5\b(?!\.\d)|\bLI-?RADS[-:\s]{0,3}(category[-:\s]{0,3})?5\b(?!\.\d)`. That covers `LR-5`, `LR 5`, `LR5`, `LR- 5`, `LI-RADS 5`, `LIRADS-5`, `LI-RADS: 5` and `LI-RADS category: LR-5`. The `(?!\.\d)` skips measurements labelled LR (left-right), like `LR 5.2 cm`.
   - LR-4 or LR-5: the same with `[45]` in place of `5`.
   - LR-M: `(?i)\bLR[-\s]{0,2}M\b`. LR-TIV: `(?i)\bLR[-\s]{0,2}TIV\b`.
   - US categories: `(?i)\bUS-?[123]\b(?!\s+(?:Negative|Subthreshold|Positive):)` (`3` in place of `[123]` for US-3 only). The lookahead skips the legend's own lines (`US-1 Negative:`, `US-2 Subthreshold:`, `US-3 Positive:`). Keep it even after cutting the legend: the report viewer highlights by rerunning your pattern on the full report.
   - Treatment response, also written `LR TR`, `LRTR`, `LI-RADS-TR`, `LR-Viable`, `LR-Nonviable`, `LR-Equivocal`: `(?i)\bLR[-\s]{0,2}TR\b|\bLI-?RADS[-\s]TR\b|\bLR[-\s]{0,2}(viable|nonviable|equivocal)`.

6. **Drop mentions that are not this exam's category.** Remove whole sentences about treated observations and negations, then match what's left. Sentences end at periods only, since report text has hard line breaks mid-sentence. The cues: treatment (`treated`, `TACE`, `TARE`, ablation, radioembolization, `status post`, `s/p`), `pretreatment`, `previously`, treatment response, and `no ... LR` ("No LR-4 or LR-5 observation"). Only add a cue if your sample shows a wrong match.

7. **Sample once, then count.** Run one small query (`LIMIT 10`) that returns the evidence. If the matches look right, count and answer. Only fix the pattern and sample again if a match is clearly wrong; two samples is the most you need.

8. **Don't use diagnosis codes as a stand-in.** C22.0 is liver cancer, including treated and known HCC. It is not LR-5. Only use diagnosis codes when the user asks for HCC diagnoses.

For "then", "within N days", or other questions that compare exams over time, also read `references/longitudinal.md`.

## Example: current-exam LR-5 since 2025

Removing sentences is slow, so `s` first keeps only reports that mention the category at all. The query ends on the table rather than a CTE, repeating the category pattern on the section columns, so the chat's report viewer can show each row's match; that changes no rows.

```sql
WITH s AS (
  SELECT primary_report_identifier,
         regexp_replace(
           CASE WHEN COALESCE(TRIM(report_section_impression), '') = ''
                 AND COALESCE(TRIM(report_section_findings), '') = ''
                 AND COALESCE(TRIM(report_section_addendum), '') = ''
                THEN report_text
                ELSE concat_ws(chr(10), report_section_impression, report_section_findings, report_section_addendum)
           END,
           '(?is)\b(?:US\s+)?LI-?RADS\s+(?:v?20\d\d\s+)?REFERENCE\b.*', '') AS search_text
  FROM reports_latest
  WHERE year >= 2025
    AND regexp_like(report_text, '(?i)\bLR[-\s]{0,2}5\b(?!\.\d)|\bLI-?RADS[-:\s]{0,3}(category[-:\s]{0,3})?5\b(?!\.\d)')
), current_lr5 AS (
  SELECT primary_report_identifier
  FROM s
  WHERE regexp_like(regexp_replace(search_text,
          '(?i)[^.]*(\btreated\b|\bTACE\b|\bTARE\b|ablat|radioembol|status post|\bs/p\b|pre-?treatment|previously|\bLR[-\s]{0,2}TR\b|\bLR[-\s]{0,2}(viable|nonviable|equivocal)|\bno\b[^.]{0,20}LR)[^.]*',
          ''), '(?i)\bLR[-\s]{0,2}5\b(?!\.\d)|\bLI-?RADS[-:\s]{0,3}(category[-:\s]{0,3})?5\b(?!\.\d)')
)
SELECT primary_report_identifier, accession_number, epic_mrn, patient_mpi,
       requested_dt, observation_dt, message_dt, modality, service_name
FROM reports_latest
WHERE year >= 2025
  AND primary_report_identifier IN (SELECT primary_report_identifier FROM current_lr5)
  AND (REGEXP_LIKE(COALESCE(report_section_impression, ''), '(?i)\bLR[-\s]{0,2}5\b(?!\.\d)|\bLI-?RADS[-:\s]{0,3}(category[-:\s]{0,3})?5\b(?!\.\d)')
       OR REGEXP_LIKE(COALESCE(report_section_findings, ''), '(?i)\bLR[-\s]{0,2}5\b(?!\.\d)|\bLI-?RADS[-:\s]{0,3}(category[-:\s]{0,3})?5\b(?!\.\d)')
       OR REGEXP_LIKE(COALESCE(report_section_addendum, ''), '(?i)\bLR[-\s]{0,2}5\b(?!\.\d)|\bLI-?RADS[-:\s]{0,3}(category[-:\s]{0,3})?5\b(?!\.\d)')
       OR (COALESCE(TRIM(report_section_impression), '') = ''
           AND COALESCE(TRIM(report_section_findings), '') = ''
           AND COALESCE(TRIM(report_section_addendum), '') = ''
           AND REGEXP_LIKE(report_text, '(?i)\bLR[-\s]{0,2}5\b(?!\.\d)|\bLI-?RADS[-:\s]{0,3}(category[-:\s]{0,3})?5\b(?!\.\d)')))
```

For evidence when sampling, add `regexp_extract(search_text, '(?is).{0,150}(<category pattern>).{0,150}')` to a `SELECT` over `s`.
