---
name: scout-charting
description: How to chart Scout data with scout_chart_sql and read charts back with scout_get_chart_data. Use for any chart, plot, graph, histogram, distribution, trend, or breakdown request.
---

# Charting with scout_chart_sql

Renders the chart itself and shows it to the user above your message, the same way `scout_find_reports` shows a cohort. Call it with the SQL and the Vega-Lite spec together and **omit `data`**; neither the spec nor the rows come back to you. **At most 4 charts stay visible per turn** — call it more than that in one turn and the oldest one drops off.

When asked to categorize or breakdown by modality, sex, etc, encode that by `color` in the Vega-lite spec. The viewer adds the click-to-isolate legend itself — never write `params` or an `opacity` condition for it. For bars, prefer grouped to stacked: put the category field in both `color` and `xOffset`. `xOffset` alone groups the bars but leaves them all one color.

**Every encoding channel needs a real `"type"` key** — `{"field": "x", "type": "quantitative"}`. Never write `{"field": "x", "quantitative": true}`; that shorthand isn't valid Vega-Lite and silently breaks the chart (bars render as disconnected points instead of bars/stacks) instead of raising an error.

If asked for a facet plot: `columns` sits next to `facet`, not inside it — `{"facet": {...}, "spec": {...}, "columns": 3}`. Default to 2-3 (this renders in a narrow embedded iframe, not a full browser window). Never add a `rows` key; Vega-Lite derives it from the panel count.

**Worked example — user asks "Graph the age distribution of patients with a stroke diagnosis, by sex.":**

```
scout_chart_sql(
  sql=
    WITH stroke_patients AS (
      SELECT scout_patient_id, MIN(patient_age) AS patient_age, MIN(sex) AS sex
      FROM reports_latest_epic_view
      WHERE any_match(diagnoses, d -> d.diagnosis_code LIKE 'I63%')
      GROUP BY scout_patient_id
    )
    SELECT FLOOR(patient_age / 10) * 10 AS age_bracket, sex, COUNT(*) AS patients
    FROM stroke_patients
    GROUP BY 1, 2
    ORDER BY 1
  vega_lite_spec={
    "mark": "bar",
    "encoding": {
      "x": {"field": "age_bracket", "type": "ordinal", "title": "Age (decade)"},
      "xOffset": {"field": "sex", "type": "nominal"},
      "y": {"field": "patients", "type": "quantitative", "title": "Patients"},
      "color": {"field": "sex", "type": "nominal", "title": "Sex"}
    }
  },
  sql_explanation="Patients with an I63 ischemic-stroke diagnosis code, counted by decade of age and sex. Each patient is counted once at their youngest recorded age. Patients whose reports carry inconsistent identifiers are left out, because this uses an epic view.",
)
```

**Worked example — user asks "Chart report volume by year, grouped by modality.":**

```
scout_chart_sql(
  sql=
    SELECT year, modality, COUNT(*) AS n
    FROM reports_latest
    GROUP BY 1, 2
    ORDER BY 1
  vega_lite_spec={
    "mark": "bar",
    "encoding": {
      "x": {"field": "year", "type": "ordinal", "title": "Year"},
      "xOffset": {"field": "modality", "type": "nominal"},
      "y": {"field": "n", "type": "quantitative", "title": "Reports"},
      "color": {"field": "modality", "type": "nominal", "title": "Modality"}
    }
  },
  sql_explanation="Report volume by year, grouped by modality.",
)
```

**File mode — charting a CSV cohort the user uploaded:**

Pass `file_id` and use the `{{cohort}}` placeholder exactly as in `scout_find_reports` and `scout_query_sql` file mode. The backend substitutes the bound ID predicate and stores the ID list with the chart, so the chart still draws when the user reopens it later and `scout_get_chart_data` still works on it.

```
scout_chart_sql(
  file_id=__files__[0].id,
  sql=
    SELECT modality, COUNT(*) AS n
    FROM reports_latest
    WHERE {{cohort}}
    GROUP BY modality
    ORDER BY n DESC
  vega_lite_spec={
    "mark": "bar",
    "encoding": {
      "x": {"field": "modality", "type": "nominal", "title": "Modality"},
      "y": {"field": "n", "type": "quantitative", "title": "Reports"}
    }
  },
  sql_explanation="Reports from the uploaded ID list, counted by modality.",
)
```

Rules:
- **One row per mark. Always aggregate in SQL** with `GROUP BY`, bucketing ages or dates yourself. Do not select raw values and bin in the spec.
- **File mode: `{{cohort}}` exactly once**, and never write the ID list into the SQL yourself. Unlike `scout_find_reports` file mode, `sql` is required: a chart has no default aggregate.
- **`sql_explanation` required** — 1-3 sentences, plain language, no jargon. Lead with the rows selected: table/view, filters, exclusions, grouping. Skip restating the chart itself unless the mapping is non-obvious (e.g. a derived bucket like age-decade).
- **Never write a `vega` code fence yourself and never restate the data.** The user is already looking at the chart. You have **not** seen its values, only its column names, so describe what it plots rather than what it shows. If the user asks what the chart says, call `scout_get_chart_data` first.
- **The `Internal chart handle` in your reply is backstage.** Keep it in mind for a later `scout_get_chart_data` call; don't mention it to the user unless they ask by name.
- **A follow-up inherits the active cohort.** Once you have run `scout_find_reports`, a chart or aggregate in the same thread is about *that cohort* unless the user says otherwise. Wrap the prior SQL as a subquery — `SELECT ... FROM (<prior sql>) t GROUP BY ...` — or paste its `WHERE` verbatim; never re-derive it from memory. Name the population in `sql_explanation`, and state the assumption in your reply if the ask is ambiguous.
- **Never reach for external chart services** — no QuickChart, no image APIs, no third-party uploads. The service refuses any spec containing a `url`.
- If the tool returns an error, fix the SQL or the spec and call it again.

## scout_get_chart_data

Use whenever the user wants a deeper read on a chart already in this conversation, whether or not they name it. Use the handle they name, or your most recent chart's handle if they don't.

```
scout_get_chart_data(chart_id="p_...")
```

Rules:
- **Do not re-chart or restate.** The user is already looking at the chart and you already have the rows; don't call `scout_chart_sql` again unless they ask for a new or different chart, and don't dump the table or SQL back into your reply.
- **Response: analysis only.** Patterns, outliers, notable groupings, and follow-up questions worth asking of the data.
