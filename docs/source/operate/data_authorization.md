# Configuring Data Authorization

This page is for Scout administrators. The per-user row filtering and column masking described in [Data Authorization](../user/data_authorization.md) are configured as attributes on each user's Keycloak account.

Scout's authorization model is **attribute-driven**, not group-driven. Permissions are stored as attributes on each user's Keycloak account; you set them once per user and they take effect for every Trino-backed surface — Analytics, Notebooks, Chat.

## The shipped attributes

Set per-user in the Keycloak admin console, in the **scout** realm (Scout's users live there, not in the default **master** realm), under **Users → \[user\] → Attributes**. All live in the **scout** attribute group.

| Attribute | Type | Default if unset | Effect |
|---|---|---|---|
| `allowed_facilities` | multivalued (codes or `*`) | empty → no rows | Row filter on `sending_facility`. Multiple values OR together. `*` is a wildcard. |
| `redact_select_identifiers` | single, `"true"` or `"false"` | `"false"` (no masking) | Redacts the columns in `trino_masked_columns` for this user. Off by default; set to `"true"` to redact those identifier columns for a user who should not see them. |
| `bypass_hidden_tables` | single, `"true"` or `"false"` | `"false"` (block) | Lets the user `SELECT` directly from join-target tables (patient mapping). See [View-only tables](#view-only-tables) below. |

```{important}
Empty `allowed_facilities` means **deny-all rows**, not "see everything." Newly approved users have no attributes set and will see zero rows from filtered tables until an admin grants them values. Use `*` to grant "see all facilities." The same deny-by-default rule applies to any additional row-filter dimensions a deployment adds (see [Adding a new restriction dimension](#adding-a-new-restriction-dimension)).
```

```{note}
**Rows with no sending facility.** Some reports carry no `sending_facility` value. A facility-scoped user (any `allowed_facilities` value other than the `*` wildcard) does **not** see these rows: the emitted `sending_facility IN (...)` filter is false for a NULL facility, so they are excluded. A user with the `*` wildcard has no facility filter applied and **does** see them. Malformed `allowed_facilities` entries — an empty string or a stray null in the list — are dropped from the filter rather than matched; if that leaves the user with no valid values, they see zero rows (fail-closed), never all rows.
```

## Setting attributes — example walkthrough

A new user needs to query reports from the HOSP1 facility:

1. Open the Keycloak admin console (`https://keycloak.<your-scout-host>/admin`)
2. Switch to the **scout** realm (realm selector, top-left — the console opens in **master** by default)
3. **Users → \[the user\]** → **Attributes** tab
4. Add:
   - `allowed_facilities`: `HOSP1`
5. **Save**

Within 5-15 seconds, the user's next Analytics query will reflect the new permissions. No restart, no logout, no cache clear required.

Identifier columns are visible by default — masking is opt-in. To redact the `trino_masked_columns` set for this user, also add `redact_select_identifiers`: `true`.

(how-propagation-works)=
## How propagation works

Scout's policy engine ([OPA](https://www.openpolicyagent.org/)) doesn't query Keycloak at decision time — it consumes a periodically refreshed snapshot of all users' attributes. When you save an attribute change in Keycloak, the in-cluster listener picks up the admin event, republishes the user-attribute bundle within ~1 second, and OPA's bundle plugin re-pulls within its 5-10s polling interval. Total propagation: **5-15 seconds**.

This means user disable (toggling **Enabled** off on the user) also propagates within seconds — a disabled user's next Trino query is denied. See ADR 0021 in the internal docs for the implementation.

## Verifying what a user sees — `decision_context`

If a user reports unexpected query results, you can ask OPA directly — via its [REST Data API](https://www.openpolicyagent.org/docs/latest/rest-api/) — what it computed for that user against a specific table. The `decision_context` endpoint returns the user's attributes, computed row filters, and computed mask state in a single response.

From a workstation with cluster access:

```bash
kubectl -n scout-analytics port-forward svc/opa-trino 8181:8181 &

curl -sX POST http://localhost:8181/v1/data/trino/decision_context \
  -H 'Content-Type: application/json' \
  -d '{
    "input": {
      "action": {
        "operation": "SelectFromColumns",
        "resource": {"table": {
          "catalogName": "delta",
          "schemaName": "default",
          "tableName": "reports_latest"
        }}
      },
      "context": {"identity": {"user": "<USERNAME>", "groups": []}}
    }
  }' | jq .result
```

Example output:

```json
{
  "user": "alice",
  "enabled": true,
  "groups": [],
  "attribute_values": {
    "allowed_facilities": ["HOSP1"]
  },
  "redact_select_identifiers": ["unset"],
  "bypass_hidden_tables": false,
  "row_filters": [
    {"expression": "sending_facility IN ('HOSP1')"}
  ]
}
```

The full response also includes `approved` (approval-group membership) and `bundle_groups` (the groups OPA received in its attribute bundle), omitted above for brevity. Pass a different `tableName` to see the filters that would apply to a different table. Unfiltered tables (anything not in the inventory's `trino_filtered_tables` list) return an empty `row_filters` array.

## Troubleshooting

**"I see zero rows from `reports_latest`."**
Run `decision_context` for the user. If `row_filters` includes `1=0`, the user is missing values for one of the configured attribute dimensions (`allowed_facilities` by default, plus whatever your deployment has added via `trino_attribute_filters`). Either the user has no values set, or the configured values don't match the regex `^[A-Za-z0-9_-]+$` (rare — usually caused by a space, comma, or other unsupported character).

**"I see `[REDACTED]` in the masked identifier columns; I should be able to see them in the clear."**
Check the user's `redact_select_identifiers` attribute. Masking is off by default, so absence of the attribute = no masking. If the columns are redacted, the user has `redact_select_identifiers` set to `"true"`; remove the attribute (or set it to `"false"`, lowercase, as a string) to show those columns in the clear.

**"`SELECT * FROM reports_report_patient_mapping` says permission denied."**
The patient mapping table and its history variant are blocked from direct access for everyone — they let a facility-scoped user enumerate cross-facility patient identifiers, defeating the row-filter restriction. Use one of the `*_epic_view` join views instead (`reports_curated_epic_view`, `reports_latest_epic_view`, `reports_dx_epic_view`); these expose mapping data filtered to the invoker's permitted facilities. See [View-only tables](#view-only-tables) below if a specific admin user does need direct access.

**"The user logged in, but their permission changes haven't taken effect."**
Attribute changes propagate on the bundle-refresh cycle (5-15 seconds; see [How propagation works](#how-propagation-works)), and Trino re-evaluates authorization for every query at planning time — there is no per-connection decision cache. The next query the user runs after propagation reflects the new attributes, with no logout or reconnect required. If results still look stale after ~15 seconds, confirm the change saved in Keycloak and run `decision_context` for the user.

(view-only-tables)=
## View-only tables

A small number of tables in the data lake are designated **view-only**: direct `SELECT` is denied for all users, but `SECURITY DEFINER` views over them work normally. Today these are:

* `reports_report_patient_mapping` — the canonical cross-facility patient-ID resolution table.
* `reports_report_patient_mapping_history` — the historical record of patient-ID changes.

Why? These tables key on `scout_patient_id` and carry cross-facility identifiers (`mpi`, `epic_mrn`, etc.). A user restricted to one facility could otherwise `SELECT` directly from them and enumerate every patient ever resolved across all facilities — defeating the row-filter design.

The joined `*_epic_view` views (created by the HL7 transformer with `SECURITY DEFINER`) read the underlying mapping table as the view's owner and then apply the invoker's row filters to the output. Use these views for any cross-reference query — they cover the legitimate use cases without exposing the raw join target.

For administrators who legitimately need direct mapping-table access (e.g., for cross-facility patient-ID reconciliation), set `bypass_hidden_tables` to `"true"` on that specific user. Use sparingly — every user with this attribute can enumerate the full cross-facility patient population.

## Metadata tables

Trino serves metadata tables next to every Delta table, such as `reports$history` and `reports$partitions`. Column masks do not reach the column values some of them hold, so all of them are denied to every user, including users with `bypass_hidden_tables`. The one exception is Report Viewer, which reads `$history` under its own service account to key its query cache.

(app-views)=
## App views

Everything above governs what a person sees, including through a Pluggable App that queries as its signed-in user. An app can also query as itself, with no person behind the query: to look up a patient's identifiers in a background job, for example. With no user, there are no attributes to filter by, so such an app can't read the report tables at all. It reads **app views** instead: views that Scout's ingest creates in the `app_views` schema, each holding only the columns one kind of app needs. [Data Schema](../reference/dataschema.md#app-views) lists them.

An app reads an app view only when both of these hold:

* **The app asks for it.** The app's chart declares which views it reads, in an [AppPrincipal](../customize/service-authentication.md#an-appprincipal-your-app-acting-as-itself). Installing the app approves what it declares.
* **Your site offers it.** Scout offers every app view by default, including views a later release of Scout adds.

An app reads its app views in full: every row, from every facility, with no masked columns. `patient_id_links`, for example, holds the same cross-facility identifiers as the view-only mapping table above. No user can query an app view, with or without `bypass_hidden_tables`.

To withdraw some views or all of them, narrow the offer in your inventory ({ref}`Pluggable Apps' Access to Trino <pluggable-apps-trino>`). An app that declares a view you don't offer loses all its app views until it declares only offered ones.

To see which apps declare which views:

```bash
kubectl get configmap -A -l keycloak.scout.xnat.org/fragment=true -o json \
  | jq -r '.items[] | .metadata.namespace as $ns | .data[]
           | select(test("kind: *AppPrincipal")) | "# \($ns)\n\(.)"'
```

(adding-a-new-restriction-dimension)=
## Adding a new restriction dimension

The set of row-filter dimensions is configured per-deployment in the Ansible inventory under `trino_attribute_filters` (default: `allowed_facilities` only). Adding a new dimension (e.g., `allowed_modalities` → `modality`, or `allowed_departments`) is a one-line inventory edit; the Keycloak realm template auto-renders the new user-profile attribute, and the rego policy auto-fires the new row filter. See [Inventory](inventory.md) for the configuration shape.

(configuring-masked-columns)=
## Configuring which columns are masked

Which identifier columns are redacted is configured per-deployment in the Ansible inventory under `trino_masked_columns` (default: `patient_name`, `full_patient_name`, `zip_or_postal_code`). Adding a column is a one-line inventory edit — no policy change. The mask applies to that column name across every `delta` table that projects it, but only for a user whose `redact_select_identifiers` is explicitly `"true"` (masking is off by default). `varchar` columns render as `[REDACTED]`; other types (arrays, rows, decimals, timestamps) render as `NULL`. The per-user `redact_select_identifiers` attribute toggles whether this masking applies to a given user; `trino_masked_columns` controls *which* columns it covers. This is a targeted redaction of the listed columns, not a full de-identification pass — columns such as date of birth, medical record number, and the free-text report body are never masked here.

## Filtering a family of tables by prefix

`trino_filtered_tables` and `trino_hidden_tables` entries accept either an exact table name or a `table_prefix` that matches every table in the catalog/schema whose name starts with that prefix:

```yaml
trino_filtered_tables:
  - { catalog: delta, schema: default, table_prefix: reports_ }  # row filter applies to every reports_* table

trino_hidden_tables:
  - { catalog: delta, schema: default, table: reports_report_patient_mapping }
  - { catalog: delta, schema: default, table: reports_report_patient_mapping_history }
```

Useful when the transformer adds new derivative tables sharing a naming convention — one prefix covers the whole family instead of an inventory edit per table.

**Caveat for `trino_filtered_tables`:** the row filter emits `<column> IN (...)` based on `trino_attribute_filters`, so every table matched by the prefix must have those columns or queries error with `COLUMN_NOT_FOUND`. Tables that match the prefix but are also in `trino_hidden_tables` are automatically excluded from row-filter scoping (no filter is emitted for them) — that's the safety latch keeping `reports_report_patient_mapping` correct under a `reports_` prefix.

## Research tables follow XNAT's permissions

The `research` tables that the {ref}`XNAT lake loader <xnat_lake_ref>` writes are not filtered by Keycloak
attributes. Their rows are filtered by XNAT's own permissions, which the loader copies into the `access`
tables on every run:

- A user reads a row when XNAT gives them read access to that data type in the project that owns the row,
  or in a project the session or subject is shared into.
- A project that is public in XNAT is readable by every approved Scout user.
- Users are matched to XNAT accounts through XNAT's identity provider link, so an XNAT account that was
  never signed in to through Keycloak has no access in the lake.
- A user sees only their own rows of `access.scope_members`, the shares they may read in
  `access.scope_items`, and in `access.scopes` the projects that are not private or that they belong to.

There is nothing to configure in the inventory: the rules ship with the policy
(`helm/scout-opa/files/scopes.rego`), and any table added to either schema returns no rows until it has a
rule. To change what someone can read, change it in XNAT; the lake follows on the loader's next run. The
attribute filters above still decide which report rows a user sees, so a join between reports and the
research tables returns only rows the user may read on both sides.

The metadata tables of these schemas (`studies$history` and the like) are hidden.

## See also

* [Data Authorization](../user/data_authorization.md) — the end-user view of these restrictions
* [Inventory](inventory.md) — Ansible configuration for per-deployment filter dimensions and view-only tables
* [Data Schema](../reference/dataschema.md) — column-level details of the report tables and app views
