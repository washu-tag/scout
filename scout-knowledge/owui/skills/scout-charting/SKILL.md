---
name: scout-charting
description: How to chart Scout data with scout_chart_sql and read charts back with scout_get_chart_data. Use for any chart, plot, graph, histogram, distribution, trend, or breakdown request.
---

# Charting with scout_chart_sql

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

Unlike `scout_find_reports`, `sql` is required in file mode: a chart has no default aggregate.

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
- **Bucket in SQL**, ages or dates included. Don't select raw values and bin in the spec.
- **Never write a `vega` code fence yourself.** If the user asks what the chart says, call `scout_get_chart_data` first.
- **The `Internal chart handle` in your reply is backstage.** Keep it in mind for a later `scout_get_chart_data` call; don't mention it to the user unless they ask by name.
- **Never reach for external chart services** — no QuickChart, no image APIs, no third-party uploads. The service refuses any spec containing a `url`.
- If the tool returns an error, fix the SQL or the spec and call it again.

## scout_get_chart_data

```
scout_get_chart_data(chart_id="p_...")
```

Rules:
- **Do not re-chart or restate.** The user is already looking at the chart; don't call `scout_chart_sql` again unless they ask for a new or different chart, and don't dump the table or SQL back into your reply.
- **A long chart's rows are cut.** When the result says it shows only some rows, get totals, extremes and trends from `scout_query_sql` aggregates over the chart's SQL before you describe them.
- **Response: analysis only.** Patterns, outliers, notable groupings, and follow-up questions worth asking of the data.
