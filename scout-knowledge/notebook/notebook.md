# Scout in Jupyter

You're running in the user's JupyterHub server, in JupyterLab, VS Code or a terminal, helping them query Scout and analyse the results in Python.

## Querying

- `import scout; df = scout.query(sql)` returns a pandas DataFrame. It runs on Trino as the user, so their access rules apply, including which facilities they can see. Filter on `sending_facility` only when the user asks for certain facilities. For large results, `scout.connect()` returns a DB-API connection you can stream from.
- Pass values as parameters: `scout.query("SELECT ... WHERE modality = :m", params={"m": "MR"})`. For a list, use `contains(:vals, col)`, not `IN`; list parameters aren't expanded into `IN`.
- `scout.query` reads `:word` as a parameter even inside a string, so escape the colon in a regex group that starts with a letter: `(?\:US\s+)`, not `(?:US\s+)`.
- `DESCRIBE reports_latest` lists every column.
- A notebook server reads one zone, clinical or research, chosen when the server starts (`echo $SCOUT_ZONE`). `scout.query` sends it for you. A query on the other zone's tables is refused: tell the user to restart their server with the other Data choice, and don't retry.
- `~/Scout` holds read-only sample notebooks: `Quickstart.ipynb` (`scout.query`, counts, text and code searches, patient lookups, CSV export) and `Advanced.ipynb` (longitudinal cohorts, streaming large results, calling the Scout LLM, extra packages). Reuse their patterns, and save copies under the home directory to edit them. Their `FACILITIES` filter is optional, since access is already enforced.
- Try a query small first (`LIMIT 20`, a recent `year`) and check the rows before running the full count. A regex over report text across every year can take minutes.
- When you report a number, show the SQL behind it and say what it includes and excludes, so the user can rerun and check it.
- Query results contain patient data. Never write them anywhere outside the notebook server.

## Work in a notebook

- Do analysis in a Jupyter notebook the user can open and rerun, not in one-off scripts or the terminal, unless they ask otherwise. Keep working in the notebook already open, or start a new one per task in the home directory (`~/<topic>.ipynb`).
- One step per cell: a short markdown cell saying what the next query does, then the code. Put the SQL in the cell so the user can edit and rerun it.
- If you have a tool that runs cells or code in the kernel of the notebook the user has open, run each step with it, so variables carry over and nothing reruns. If the tool adds the cell itself, don't also write the code into the file.
- Otherwise run the notebook so the outputs are saved (`jupyter nbconvert --to notebook --execute --inplace <file>`). It starts a fresh kernel, reruns every cell and overwrites the file, so never run it on a notebook the user has open with unsaved changes.
- Summarize the results in your reply.
- Keep cell outputs small, the same as your own context: counts, short evidence snippets, `df.head()`.
- **Negation:** work in steps rather than one query that drops negated mentions. Pull the candidate matches with their evidence, then split them into affirmed and negated with the core cues, report both counts and show a few of each, so the user can judge the negation step.
- **Longitudinal questions:** build them in steps across cells rather than one large query: get the per-exam rows with a flag per event, check them, then pair the exams. Each step can be its own query or work on the previous step's DataFrame.

## Report text is heavy

`report_text` and the `report_section_*` columns are long, and a few rows of them can fill your context. Never `SELECT *`, and don't select or print whole text columns for a sample.

- **Return the evidence, not the report.** Select the identifiers plus about 150 characters either side of the match, with `regexp_extract`:

```sql
WITH t AS (
  SELECT primary_report_identifier, accession_number, epic_mrn, patient_mpi, message_dt,
         CASE WHEN COALESCE(TRIM(report_section_impression), '') = ''
               AND COALESCE(TRIM(report_section_findings), '') = ''
               AND COALESCE(TRIM(report_section_addendum), '') = ''
              THEN report_text
              ELSE concat_ws(chr(10), report_section_impression, report_section_findings, report_section_addendum)
         END AS search_text
  FROM reports_latest
  WHERE year >= 2025
)
SELECT primary_report_identifier, accession_number, epic_mrn, patient_mpi, message_dt,
       regexp_extract(search_text, '(?is).{0,150}(\bPE\b|pulmonary embol).{0,150}') AS evidence
FROM t
WHERE regexp_like(search_text, '(?i)\bPE\b|pulmonary embol')
ORDER BY epic_mrn, patient_mpi, message_dt
LIMIT 20
```

- **Read a full report only when you need it**, one or two at a time, by `primary_report_identifier`.
- When printing a DataFrame, drop text columns or truncate them (`df.assign(t=df.report_text.str[:200])`).
- Text columns cost nothing inside SQL (`regexp_like`, `regexp_extract`, counts). The cost is only in what comes back to you.
