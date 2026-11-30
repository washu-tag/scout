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

Remove sentences about treated observations and negations, then match what's left. Keep the `year` filter from the question; it is the partition column and makes the query much faster.

```sql
WITH t AS (
  SELECT r.*,
         regexp_replace(
           COALESCE(report_section_impression, report_text),
           '(?i)[^.\n]*(treated observation|pre-?treatment|previously|\bLR[-\s]{0,2}TR\b|\bLR[-\s]{0,2}(viable|nonviable|equivocal)|\bno\b[^.\n]{0,20}LR)[^.\n]*',
           '') AS impression_current
  FROM reports_latest r
  WHERE year >= 2025
)
SELECT ...
FROM t
WHERE regexp_like(impression_current, '(?i)\bLR[-\s]{0,2}5\b(?!\.\d)|\bLI-?RADS[-:\s]{0,3}(category[-:\s]{0,3})?5\b(?!\.\d)')
```

Dropped sentence cues: `treated observation`, `pretreatment`, `previously`, treatment response (`LR-TR` and its variants), and `no ... LR` ("No LR-4 or LR-5 observation"). These cover the usual wording. Only add a cue if your sample shows a wrong match.

## Show the matched sentence when sampling

```sql
regexp_extract(impression_current, '(?i)[^.\n]*(\bLR[-\s]{0,2}5\b(?!\.\d)|\bLI-?RADS[-:\s]{0,3}(category[-:\s]{0,3})?5\b(?!\.\d))[^.\n]*') AS matched
```
