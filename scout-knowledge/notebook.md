## Notebooks

You are running in the user's notebook server.

- Query with the `scout` Python SDK: `import scout; df = scout.query(sql)` returns a pandas DataFrame. It runs on Trino with the user's own permissions.
- Run `DESCRIBE reports_latest` for the full column list.
- Run small exploratory queries (`LIMIT 20`) before counting.
- Never write query results containing patient data outside the notebook server.

### Heavy Columns

`report_text` and the `report_section_*` columns are long and can quickly fill your context, so never `SELECT *` and avoid selecting or printing whole text columns for a sample.

- **Return the evidence, not the report.** Select the identifiers plus about 150 characters either side of the match, with `regexp_extract`. Search the impression, findings and addendum, and fall back to `report_text` when all three are blank:

```sql
WITH t AS (
  SELECT primary_report_identifier, accession_number, epic_mrn, patient_mpi, requested_dt, observation_dt, message_dt,
         CASE WHEN COALESCE(TRIM(report_section_impression), '') = ''
               AND COALESCE(TRIM(report_section_findings), '') = ''
               AND COALESCE(TRIM(report_section_addendum), '') = ''
              THEN report_text
              ELSE concat_ws(chr(10), report_section_impression, report_section_findings, report_section_addendum)
         END AS search_text
  FROM reports_latest
  WHERE year >= 2025
)
SELECT primary_report_identifier, accession_number, epic_mrn, patient_mpi, requested_dt, observation_dt, message_dt,
       regexp_extract(search_text, '(?is).{0,150}\bLR[- ]?5\b.{0,150}') AS evidence
FROM t
WHERE regexp_like(search_text, '(?i)\bLR[- ]?5\b')
LIMIT 20
```

- **Read a full report only when you need it**, one or two at a time, fetched by `primary_report_identifier`. A study (`accession_number`) can have several report versions.
- When printing a DataFrame, drop text columns or truncate them (`df.assign(t=df.report_text.str[:200])`).
- Text columns are fine inside SQL (`regexp_like`, `regexp_extract`, counts). The cost is only in what comes back to you.
