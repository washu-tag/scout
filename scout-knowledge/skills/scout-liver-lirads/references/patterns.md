# LI-RADS patterns (Trino regex)

In SQL string literals, write one backslash: `'\bLR'`. A doubled backslash (`'\\bLR'`) matches nothing.

## Category mentions

LR-5:
```
(?i)\bLR[-\s]{0,2}5\b(?!\.\d)|\bLI-?RADS[-:\s]{0,3}(category[-:\s]{0,3})?5\b(?!\.\d)
```

Reports write LR-5 as `LR-5`, `LR 5`, `LR5`, `LR- 5`, `LI-RADS 5`, `LIRADS-5`, `LI-RADS: 5`, `LI-RADS category: LR-5`. The `(?!\.\d)` skips measurements labelled LR (left-right), like `LR 5.2 cm`.

LR-4 or LR-5:
```
(?i)\bLR[-\s]{0,2}[45]\b(?!\.\d)|\bLI-?RADS[-:\s]{0,3}(category[-:\s]{0,3})?[45]\b(?!\.\d)
```

LR-M: `(?i)\bLR[-\s]{0,2}M\b` · LR-TIV: `(?i)\bLR[-\s]{0,2}TIV\b` · US-3: `(?i)\bUS-?3\b`

Treatment response, also written `LR TR`, `LRTR`, `LI-RADS-TR`, or shortened to `LR-Viable`, `LR-Nonviable`, `LR-Equivocal`:
```
(?i)\bLR[-\s]{0,2}TR\b|\bLI-?RADS[-\s]TR\b|\bLR[-\s]{0,2}(viable|nonviable|equivocal)
```


## Current-exam LR-5, per sentence

Remove sentences about treated observations and negations, then match what's left. Removing sentences is slow, so only do it for reports that mention the category at all (the `WHERE` in `s`). Keep the `year` filter from the question; it is the partition column and makes the query much faster.

End on the table itself, not a CTE: keep the sentence logic in the `IN (...)` and repeat the category pattern on the section columns in the outer `WHERE`. That last part changes no rows, and it is what lets the chat's report viewer show each row's match.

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

Dropped sentence cues: treatment (`treated`, `TACE`, `TARE`, ablation, radioembolization, `status post`, `s/p`), `pretreatment`, `previously`, treatment response (`LR-TR` and its variants), and `no ... LR` ("No LR-4 or LR-5 observation"). Sentences end at periods only, since report text has hard line breaks mid-sentence. Only add a cue if your sample shows a wrong match.

## Show the evidence when sampling

```sql
regexp_extract(search_text, '(?is).{0,150}(\bLR[-\s]{0,2}5\b(?!\.\d)|\bLI-?RADS[-:\s]{0,3}(category[-:\s]{0,3})?5\b(?!\.\d)).{0,150}') AS evidence
```
