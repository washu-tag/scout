package trino_test

import data.trino
import rego.v1

# Run with `opa test policy/`.
#
# Test strategy: the policy fetches user attributes from Keycloak via
# http.send. Mocking the network round-trips per test is noisy, so each
# test overrides `trino.user_attrs` directly with `with` — this is the
# Rego-supported way to replace a rule's value during evaluation. The
# integration test against a deployed OPA exercises the http.send path
# end-to-end.

# === Fixtures =================================================================

fixture_filtered_tables := [{"catalog": "delta", "schema": "default", "table": "reports"}]

fixture_attribute_filters := {"allowed_facilities": {"column": "sending_facility"}}

# Two-attribute fixture for tests exercising the AND composition (e.g.
# facility + modality), proving that adding a dimension is a data
# update rather than a policy edit.
fixture_two_attribute_filters := {
	"allowed_facilities": {"column": "sending_facility"},
	"allowed_modalities": {"column": "modality"},
}

# View-only fixture for testing direct-access denial.
fixture_hidden_tables := [{"catalog": "delta", "schema": "default", "table": "reports_report_patient_mapping"}]

# View-owner principals: identities whose underlying-table reads bypass
# row filters and column masks (since they're materializing a DEFINER
# view on behalf of an invoker whose AuthZ applies at the view level).
fixture_view_owner_principals := ["trino"]

fixture_masked_columns := ["patient_name", "full_patient_name", "zip_or_postal_code"]

# Standard `with data.*` clauses every test injects. Concatenated inline below.

# === Input builders ===========================================================

select_input(user, groups, catalog, schema, table) := {
	"context": {"identity": {"user": user, "groups": groups, "extraCredentials": {"zone": "clinical"}}},
	"action": {
		"operation": "SelectFromColumns",
		"resource": {"table": {"catalogName": catalog, "schemaName": schema, "tableName": table}},
	},
}

batch_mask_input(user, groups, catalog, schema, table, column_names) := {
	"context": {"identity": {"user": user, "groups": groups, "extraCredentials": {"zone": "clinical"}}},
	"action": {
		"operation": "GetColumnMask",
		"filterResources": [{"column": {
			"catalogName": catalog,
			"schemaName": schema,
			"tableName": table,
			"columnName": col,
			"columnType": "varchar",
		}} |
		col := column_names[_]
		],
	},
}

# Variant of batch_mask_input that lets each column carry its own SQL
# type. Used by the type-dispatch mask tests where varchar columns
# get '[REDACTED]' and everything else gets bare NULL.
batch_mask_input_typed(user, groups, catalog, schema, table, columns) := {
	"context": {"identity": {"user": user, "groups": groups, "extraCredentials": {"zone": "clinical"}}},
	"action": {
		"operation": "GetColumnMask",
		"filterResources": [{"column": {
			"catalogName": catalog,
			"schemaName": schema,
			"tableName": table,
			"columnName": c.name,
			"columnType": c.type,
		}} |
		c := columns[_]
		],
	},
}

execute_query_input(user, groups) := {
	"context": {"identity": {"user": user, "groups": groups, "extraCredentials": {"zone": "clinical"}}},
	"action": {"operation": "ExecuteQuery"},
}

# === Allow =================================================================

test_unauthenticated_denied if {
	inp := {
		"context": {"identity": {"user": "", "groups": []}},
		"action": {"operation": "SelectFromColumns", "resource": {"table": {"catalogName": "delta", "schemaName": "default", "tableName": "reports"}}},
	}
	not trino.allow with input as inp
}

test_missing_identity_denied if {
	inp := {"action": {"operation": "SelectFromColumns", "resource": {"table": {"catalogName": "delta", "schemaName": "default", "tableName": "reports"}}}}
	not trino.allow with input as inp
}

# The two tests above deny because the default user_attrs ({"enabled": false})
# fails user_enabled — NOT because of the identity_present gate. To actually
# exercise identity_present, force user_attrs to enabled+approved so
# user_enabled passes; an empty identity.user must then still be denied. Without
# these, dropping `identity_present` from the allow rules goes uncaught.

test_empty_identity_denied_even_when_attrs_enabled if {
	inp := select_input("", ["scout-user"], "delta", "default", "reports")
	not trino.allow with input as inp
		with trino.user_attrs as{"enabled": true, "groups": ["scout-user"]}
}

test_empty_identity_denied_on_catalogless_op if {
	# Same isolation for the catalog-less allow rule (ExecuteQuery).
	inp := execute_query_input("", ["scout-user"])
	not trino.allow with input as inp
		with trino.user_attrs as{"enabled": true, "groups": ["scout-user"]}
}

test_user_select_on_delta_allowed if {
	inp := select_input("alice", ["scout-user"], "delta", "default", "reports")
	trino.allow with input as inp with trino.user_attrs as{"enabled": true, "groups": ["scout-user"]}
}

test_admin_select_on_delta_allowed if {
	inp := select_input("admin", ["scout-admin"], "delta", "default", "reports")
	trino.allow with input as inp with trino.user_attrs as{"enabled": true, "groups": ["scout-user"]}
}

test_information_schema_allowed if {
	inp := select_input("alice", ["scout-user"], "delta", "information_schema", "tables")
	trino.allow with input as inp with trino.user_attrs as{"enabled": true, "groups": ["scout-user"]}
}

test_system_catalog_allowed if {
	inp := select_input("alice", ["scout-user"], "system", "runtime", "queries")
	trino.allow with input as inp with trino.user_attrs as{"enabled": true, "groups": ["scout-user"]}
}

test_execute_query_no_resource_allowed if {
	inp := execute_query_input("alice", ["scout-user"])
	trino.allow with input as inp with trino.user_attrs as{"enabled": true, "groups": ["scout-user"]}
}

test_access_catalog_delta_allowed if {
	inp := {
		"context": {"identity": {"user": "alice", "groups": ["scout-user"]}},
		"action": {"operation": "AccessCatalog", "resource": {"catalog": {"name": "delta"}}},
	}
	trino.allow with input as inp with trino.user_attrs as{"enabled": true, "groups": ["scout-user"]}
}

test_filter_catalogs_delta_allowed if {
	# Trino calls FilterCatalogs once per catalog (or batched) when answering
	# SHOW CATALOGS. Resource shape is `catalog.name`, not table.catalogName,
	# which is what tripped up the import job before the rule refactor.
	inp := {
		"context": {"identity": {"user": "alice", "groups": ["scout-user"]}},
		"action": {"operation": "FilterCatalogs", "resource": {"catalog": {"name": "delta"}}},
	}
	trino.allow with input as inp with trino.user_attrs as{"enabled": true, "groups": ["scout-user"]}
}

test_filter_catalogs_system_allowed if {
	inp := {
		"context": {"identity": {"user": "alice", "groups": ["scout-user"]}},
		"action": {"operation": "FilterCatalogs", "resource": {"catalog": {"name": "system"}}},
	}
	trino.allow with input as inp with trino.user_attrs as{"enabled": true, "groups": ["scout-user"]}
}

test_filter_catalogs_unknown_denied if {
	inp := {
		"context": {"identity": {"user": "alice", "groups": ["scout-user"]}},
		"action": {"operation": "FilterCatalogs", "resource": {"catalog": {"name": "iceberg"}}},
	}
	not trino.allow with input as inp with trino.user_attrs as{"enabled": true, "groups": ["scout-user"]}
}

# Catalog-allowlist deny coverage for the schema- and table-level rules.
# FilterCatalogs (catalog-level rule) already had a negative case, but the
# separate `in allowed_catalogs` checks on the schema-level (ShowTables/
# FilterSchemas) and table-level (SelectFromColumns/...) rules had no
# unknown-catalog deny test. An unguarded catalog (iceberg) must be denied.

test_show_tables_unknown_catalog_denied if {
	inp := {
		"context": {"identity": {"user": "alice", "groups": ["scout-user"]}},
		"action": {"operation": "ShowTables", "resource": {"schema": {"catalogName": "iceberg", "schemaName": "default"}}},
	}
	not trino.allow with input as inp with trino.user_attrs as{"enabled": true, "groups": ["scout-user"]}
}

test_select_unknown_catalog_denied if {
	inp := select_input("alice", ["scout-user"], "iceberg", "default", "reports")
	not trino.allow with input as inp with trino.user_attrs as{"enabled": true, "groups": ["scout-user"]}
}

test_show_catalogs_no_resource_allowed if {
	inp := {
		"context": {"identity": {"user": "alice", "groups": ["scout-user"]}},
		"action": {"operation": "ShowCatalogs"},
	}
	trino.allow with input as inp with trino.user_attrs as{"enabled": true, "groups": ["scout-user"]}
}

test_show_tables_schema_allowed if {
	inp := {
		"context": {"identity": {"user": "alice", "groups": ["scout-user"], "extraCredentials": {"zone": "clinical"}}},
		"action": {"operation": "ShowTables", "resource": {"schema": {"catalogName": "delta", "schemaName": "default"}}},
	}
	trino.allow with input as inp with trino.user_attrs as{"enabled": true, "groups": ["scout-user"]}
}

test_filter_schemas_allowed if {
	inp := {
		"context": {"identity": {"user": "alice", "groups": ["scout-user"], "extraCredentials": {"zone": "clinical"}}},
		"action": {"operation": "FilterSchemas", "resource": {"schema": {"catalogName": "delta", "schemaName": "default"}}},
	}
	trino.allow with input as inp with trino.user_attrs as{"enabled": true, "groups": ["scout-user"]}
}

# === View-only tables =========================================================
# Tables on data.hidden_tables are denied for direct access — both
# SELECT and SHOW TABLES — so a user can only reach the data via views
# defined over them (with SECURITY DEFINER, so the view's reads aren't
# re-checked against the user's permissions).

test_select_from_hidden_table_denied if {
	inp := select_input("alice", ["scout-user"], "delta", "default", "reports_report_patient_mapping")
	not trino.allow with input as inp
		with trino.user_attrs as{"enabled": true, "groups": ["scout-user"]}
		with data.hidden_tables as fixture_hidden_tables
}

hidden_metadata_allowed(user, attrs, table) if {
	trino.allow with input as select_input(user, [], "delta", "default", table)
		with trino.user_attrs as attrs
}

test_hidden_tables_metadata_tables_are_hidden if {
	attrs := {"enabled": true, "groups": ["scout-user"]}
	not hidden_metadata_allowed("alice", attrs, "reports_report_patient_mapping$history")
	not hidden_metadata_allowed("alice", attrs, "reports_report_patient_mapping$files")
	not hidden_metadata_allowed("alice", attrs, "reports_report_patient_mapping$partitions")
}

test_report_viewer_reads_only_a_hidden_tables_history if {
	hidden_metadata_allowed("service-account-report_viewer_svc", {}, "reports_report_patient_mapping$history")
	not hidden_metadata_allowed("service-account-report_viewer_svc", {}, "reports_report_patient_mapping$files")
	not hidden_metadata_allowed("service-account-report_viewer_svc", {}, "reports_report_patient_mapping")
}

# Each identity can read the table itself, so the denials below come from the
# metadata table alone.
test_metadata_tables_are_denied if {
	identities := [
		["alice", {"enabled": true, "groups": ["scout-user"]}],
		["alice", {"enabled": true, "groups": ["scout-user"], "allowed_facilities": ["*"], "redact_select_identifiers": ["true"]}],
		["alice", {"enabled": true, "groups": ["scout-user"], "bypass_hidden_tables": ["true"]}],
		["service-account-superset_svc", {}],
		["trino", {}],
	]
	every identity in identities {
		metadata_allowed_for_view_owner_fixture(identity, "reports")
		every table in ["reports$history", "reports$properties", "reports$partitions", "reports$transactions", "reports_latest$history", "reports$files", "reports$anything_new"] {
			not metadata_allowed_for_view_owner_fixture(identity, table)
		}
	}
}

metadata_allowed_for_view_owner_fixture(identity, table) if {
	hidden_metadata_allowed(identity[0], identity[1], table) with data.view_owner_principals as fixture_view_owner_principals
}

test_bypass_does_not_open_hidden_tables_metadata_tables if {
	attrs := {"enabled": true, "groups": ["scout-user"], "bypass_hidden_tables": ["true"]}
	hidden_metadata_allowed("alice", attrs, "reports_report_patient_mapping")
	not hidden_metadata_allowed("alice", attrs, "reports_report_patient_mapping$history")
}

test_report_viewer_reads_only_history if {
	hidden_metadata_allowed("service-account-report_viewer_svc", {}, "reports_latest$history")
	every table in ["reports_latest$properties", "reports_latest$partitions", "reports_latest$transactions"] {
		not hidden_metadata_allowed("service-account-report_viewer_svc", {}, table)
	}
}

metadata_listing_allowed(operation, table) if {
	inp := object.union(
		select_input("alice", ["scout-user"], "delta", "default", table),
		{"action": {"operation": operation}},
	)
	trino.allow with input as inp
		with trino.user_attrs as {"enabled": true, "groups": ["scout-user"]}
}

test_metadata_tables_are_not_listed if {
	every operation in ["ShowColumns", "FilterTables", "FilterColumns"] {
		metadata_listing_allowed(operation, "reports")
		not metadata_listing_allowed(operation, "reports$history")
		not metadata_listing_allowed(operation, "reports$partitions")
	}
}

test_filter_tables_hides_hidden_table if {
	# FilterTables is what populates SHOW TABLES. Denying it for a
	# view-only table drops the table from the listing.
	inp := {
		"context": {"identity": {"user": "alice", "groups": ["scout-user"]}},
		"action": {
			"operation": "FilterTables",
			"resource": {"table": {"catalogName": "delta", "schemaName": "default", "tableName": "reports_report_patient_mapping"}},
		},
	}
	not trino.allow with input as inp
		with trino.user_attrs as{"enabled": true, "groups": ["scout-user"]}
		with data.hidden_tables as fixture_hidden_tables
}

test_show_columns_on_hidden_table_denied if {
	inp := {
		"context": {"identity": {"user": "alice", "groups": ["scout-user"]}},
		"action": {
			"operation": "ShowColumns",
			"resource": {"table": {"catalogName": "delta", "schemaName": "default", "tableName": "reports_report_patient_mapping"}},
		},
	}
	not trino.allow with input as inp
		with trino.user_attrs as{"enabled": true, "groups": ["scout-user"]}
		with data.hidden_tables as fixture_hidden_tables
}

test_baseline_hidden_table_blocked_without_inventory if {
	# Baseline (patient mapping) is hardcoded in policy/trino/main.rego;
	# direct SELECT must be denied even when data.hidden_tables is empty
	# (a partner deployment that hasn't added any site-specific entries).
	inp := select_input("alice", ["scout-user"], "delta", "default", "reports_report_patient_mapping")
	not trino.allow with input as inp
		with trino.user_attrs as {"enabled": true, "groups": ["scout-user"]}
		with data.hidden_tables as []
}

test_inventory_hidden_table_blocked if {
	# Inventory-added hidden tables are unioned on top of the baseline.
	# A site-specific custom join table not in the baseline still gets
	# blocked when listed in data.hidden_tables.
	inp := select_input("alice", ["scout-user"], "delta", "default", "site_custom_join")
	not trino.allow with input as inp
		with trino.user_attrs as {"enabled": true, "groups": ["scout-user"]}
		with data.hidden_tables as [{"catalog": "delta", "schema": "default", "table": "site_custom_join"}]
}

test_derived_mapping_table_hidden_when_report_table_renamed if {
	# When the operator sets a non-default report_delta_table_name, the opa
	# role renders the derived mapping-table names into
	# data.baseline_hidden_tables (`<name>_report_patient_mapping` + _history).
	# The rego must consume that data key so the renamed mapping table stays
	# hidden — the default `reports_*` literal would no longer match it.
	derived := [
		{"catalog": "delta", "schema": "default", "table": "myreports_report_patient_mapping"},
		{"catalog": "delta", "schema": "default", "table": "myreports_report_patient_mapping_history"},
	]
	mapping := select_input("alice", ["scout-user"], "delta", "default", "myreports_report_patient_mapping")
	history := select_input("alice", ["scout-user"], "delta", "default", "myreports_report_patient_mapping_history")
	not trino.allow with input as mapping
		with trino.user_attrs as {"enabled": true, "groups": ["scout-user"]}
		with data.baseline_hidden_tables as derived
		with data.hidden_tables as []
	not trino.allow with input as history
		with trino.user_attrs as {"enabled": true, "groups": ["scout-user"]}
		with data.baseline_hidden_tables as derived
		with data.hidden_tables as []
}

# === bypass_hidden_tables ==================================================
# Per-user escape hatch from the view-only block. Setting Keycloak
# attribute bypass_hidden_tables: ["true"] permits direct SELECT
# on tables listed in data.hidden_tables. Default (attribute unset
# or "false") preserves the deny-everyone behavior tested above.

test_select_hidden_table_allowed_with_bypass if {
	# Admin user with bypass_hidden_tables: ["true"] can SELECT from
	# reports_report_patient_mapping directly.
	inp := select_input("admin", ["scout-admin"], "delta", "default", "reports_report_patient_mapping")
	trino.allow with input as inp
		with trino.user_attrs as{"enabled": true, "groups": ["scout-user"], "bypass_hidden_tables": ["true"]}
		with data.hidden_tables as fixture_hidden_tables
}

test_filter_tables_shows_hidden_table_with_bypass if {
	# SHOW TABLES surfaces the view-only table for bypass-enabled users.
	inp := {
		"context": {"identity": {"user": "admin", "groups": ["scout-admin"], "extraCredentials": {"zone": "clinical"}}},
		"action": {
			"operation": "FilterTables",
			"resource": {"table": {"catalogName": "delta", "schemaName": "default", "tableName": "reports_report_patient_mapping"}},
		},
	}
	trino.allow with input as inp
		with trino.user_attrs as{"enabled": true, "groups": ["scout-user"], "bypass_hidden_tables": ["true"]}
		with data.hidden_tables as fixture_hidden_tables
}

test_bypass_false_does_not_unlock if {
	# Explicit "false" — same as unset — still blocks. Defense against
	# accidental string-typo bypass (e.g. ["yes"] or [""]).
	inp := select_input("alice", ["scout-user"], "delta", "default", "reports_report_patient_mapping")
	not trino.allow with input as inp
		with trino.user_attrs as{"enabled": true, "groups": ["scout-user"], "bypass_hidden_tables": ["false"]}
		with data.hidden_tables as fixture_hidden_tables
}

test_bypass_unset_does_not_unlock if {
	# Default deny remains when the user just doesn't have the attribute.
	inp := select_input("alice", ["scout-user"], "delta", "default", "reports_report_patient_mapping")
	not trino.allow with input as inp
		with trino.user_attrs as{"enabled": true, "groups": ["scout-user"]}
		with data.hidden_tables as fixture_hidden_tables
}

test_bypass_non_true_value_does_not_unlock if {
	# Only the literal "true" unlocks. test_bypass_false_does_not_unlock's
	# comment claims a typo'd ["yes"] is defended against, but only ["false"]
	# was actually exercised — so loosening val[0] == "true" to != "false"
	# went uncaught. Pin it: ["yes"] must NOT bypass the hidden-table block.
	inp := select_input("alice", ["scout-user"], "delta", "default", "reports_report_patient_mapping")
	not trino.allow with input as inp
		with trino.user_attrs as{"enabled": true, "groups": ["scout-user"], "bypass_hidden_tables": ["yes"]}
		with data.hidden_tables as fixture_hidden_tables
}

test_bypass_only_unlocks_hidden_tables if {
	# Bypass doesn't affect anything else — row filters, masks, and the
	# enabled gate still apply. Disabled user with bypass is still denied.
	inp := select_input("alice", ["scout-user"], "delta", "default", "reports_report_patient_mapping")
	not trino.allow with input as inp
		with trino.user_attrs as{"enabled": false, "bypass_hidden_tables": ["true"]}
		with data.hidden_tables as fixture_hidden_tables
}

test_non_hidden_table_still_allowed if {
	# Regression: adding a hidden_tables entry doesn't accidentally
	# affect tables outside the list.
	inp := select_input("alice", ["scout-user"], "delta", "default", "reports")
	trino.allow with input as inp
		with trino.user_attrs as{"enabled": true, "groups": ["scout-user"]}
		with data.hidden_tables as fixture_hidden_tables
}

# === Prefix matching ==========================================================
# Table-list entries support {catalog, schema, table_prefix} in addition
# to the exact {catalog, schema, table} shape. Prefix matching covers a
# family of derivative tables (e.g. reports_*) without enumerating each.

test_hidden_prefix_match_denies_direct_select if {
	# A `secrets_` prefix entry in hidden_tables denies any
	# `secrets_*` table, not just one named "secrets_".
	inp := select_input("alice", ["scout-user"], "delta", "default", "secrets_pii")
	not trino.allow with input as inp
		with trino.user_attrs as{"enabled": true, "groups": ["scout-user"]}
		with data.hidden_tables as [{"catalog": "delta", "schema": "default", "table_prefix": "secrets_"}]
}

test_hidden_prefix_match_does_not_overreach_to_other_schema if {
	# A prefix entry is scoped to its catalog/schema — same prefix in
	# a different schema should NOT be matched.
	inp := select_input("alice", ["scout-user"], "delta", "audit", "secrets_pii")
	trino.allow with input as inp
		with trino.user_attrs as{"enabled": true, "groups": ["scout-user"]}
		with data.hidden_tables as [{"catalog": "delta", "schema": "default", "table_prefix": "secrets_"}]
}

test_row_filter_emitted_via_prefix_match if {
	# A prefix entry in filtered_tables emits row filters for every
	# matching table the same way an exact entry would.
	inp := select_input("alice", ["scout-user"], "delta", "default", "reports_curated")
	expected := {{"expression": "sending_facility IN ('WUSM')"}}
	trino.rowFilters == expected with input as inp
		with trino.user_attrs as{"enabled": true, "groups": ["scout-user"], "allowed_facilities": ["WUSM"]}
		with data.attribute_filters as fixture_attribute_filters
		with data.filtered_tables as [{"catalog": "delta", "schema": "default", "table_prefix": "reports_"}]
}

test_row_filter_not_emitted_for_hidden_table_even_if_prefix_matches if {
	# The hidden_tables exclusion in attribute_scopes_table makes
	# sure a `reports_` prefix doesn't accidentally emit a filter
	# referencing a column that hidden mapping tables don't have.
	# Without the exclusion the filter would be emitted (then never
	# fire in practice due to the layered carve-outs), but it'd be a
	# latent footgun. Test the explicit guarantee.
	inp := select_input("alice", ["scout-user"], "delta", "default", "reports_report_patient_mapping")
	count(trino.rowFilters) == 0 with input as inp
		with trino.user_attrs as{"enabled": true, "groups": ["scout-user"], "allowed_facilities": ["WUSM"]}
		with data.attribute_filters as fixture_attribute_filters
		with data.filtered_tables as [{"catalog": "delta", "schema": "default", "table_prefix": "reports_"}]
		with data.hidden_tables as [{"catalog": "delta", "schema": "default", "table": "reports_report_patient_mapping"}]
}

test_row_filter_not_emitted_for_non_prefixed_table if {
	# Tables outside the prefix get no row filter, just like with
	# explicit entries.
	inp := select_input("alice", ["scout-user"], "delta", "default", "audit_log")
	count(trino.rowFilters) == 0 with input as inp
		with trino.user_attrs as{"enabled": true, "groups": ["scout-user"], "allowed_facilities": ["WUSM"]}
		with data.attribute_filters as fixture_attribute_filters
		with data.filtered_tables as [{"catalog": "delta", "schema": "default", "table_prefix": "reports_"}]
}

test_create_view_with_select_bypasses_hidden_table_block if {
	# Trino calls CreateViewWithSelectFromColumns when validating a view's
	# underlying reads; identity is the view OWNER. This must succeed even
	# for tables in hidden_tables — otherwise SELECTing from any
	# DEFINER view over those tables fails.
	inp := {
		"context": {"identity": {"user": "trino", "groups": []}},
		"action": {
			"operation": "CreateViewWithSelectFromColumns",
			"resource": {"table": {"catalogName": "delta", "schemaName": "default", "tableName": "reports_report_patient_mapping"}},
		},
	}
	trino.allow with input as inp
		with trino.user_attrs as{"enabled": true, "groups": ["scout-user"]}
		with data.hidden_tables as fixture_hidden_tables
}

test_select_from_hidden_table_still_denied_for_invoker if {
	# Companion to the rule above: while the view's underlying read of a
	# view-only table is permitted (via CreateViewWithSelectFromColumns),
	# a direct SelectFromColumns by the invoker is still blocked.
	inp := {
		"context": {"identity": {"user": "alice", "groups": ["scout-user"]}},
		"action": {
			"operation": "SelectFromColumns",
			"resource": {"table": {"catalogName": "delta", "schemaName": "default", "tableName": "reports_report_patient_mapping"}},
		},
	}
	not trino.allow with input as inp
		with trino.user_attrs as{"enabled": true, "groups": ["scout-user"]}
		with data.hidden_tables as fixture_hidden_tables
}

# The CreateViewWithSelectFromColumns rule gates on user_enabled, but the
# bypass test above uses owner `trino` (enabled via injected attrs, and it
# serves as the positive case), so it can't catch a *dropped* enabled gate.
# This negative pins it: a non-system, disabled invoker must be denied.
test_create_view_denied_for_disabled_invoker if {
	inp := {
		"context": {"identity": {"user": "alice", "groups": ["scout-user"]}},
		"action": {
			"operation": "CreateViewWithSelectFromColumns",
			"resource": {"table": {"catalogName": "delta", "schemaName": "default", "tableName": "reports"}},
		},
	}
	not trino.allow with input as inp
		with trino.user_attrs as{"enabled": false, "groups": ["scout-user"]}
}

# === Row filters: facility-driven ============================================

test_no_attrs_emits_zero_row_clamp if {
	inp := select_input("alice", ["scout-user"], "delta", "default", "reports")
	expected := {{"expression": "1=0"}}
	trino.rowFilters == expected with input as inp
		with trino.user_attrs as{"enabled": true, "groups": ["scout-user"]}
		with data.attribute_filters as fixture_attribute_filters
		with data.filtered_tables as fixture_filtered_tables
}

test_single_facility_emits_in_clause if {
	inp := select_input("alice", ["scout-user"], "delta", "default", "reports")
	expected := {{"expression": "sending_facility IN ('WUSM')"}}
	trino.rowFilters == expected with input as inp
		with trino.user_attrs as{"enabled": true, "groups": ["scout-user"], "allowed_facilities": ["WUSM"]}
		with data.attribute_filters as fixture_attribute_filters
		with data.filtered_tables as fixture_filtered_tables
}

test_multi_facility_emits_in_clause if {
	inp := select_input("alice", ["scout-user"], "delta", "default", "reports")
	expected := {{"expression": "sending_facility IN ('WUSM','BJH')"}}
	trino.rowFilters == expected with input as inp
		with trino.user_attrs as{"enabled": true, "groups": ["scout-user"], "allowed_facilities": ["WUSM", "BJH"]}
		with data.attribute_filters as fixture_attribute_filters
		with data.filtered_tables as fixture_filtered_tables
}

test_wildcard_facility_emits_no_filter if {
	inp := select_input("alice", ["scout-user"], "delta", "default", "reports")
	count(trino.rowFilters) == 0 with input as inp
		with trino.user_attrs as{"enabled": true, "groups": ["scout-user"], "allowed_facilities": ["*"]}
		with data.attribute_filters as fixture_attribute_filters
		with data.filtered_tables as fixture_filtered_tables
}

test_wildcard_mixed_with_codes_emits_no_filter if {
	# `*` short-circuits before the regex pass — any other value is ignored
	# in the presence of the wildcard.
	inp := select_input("alice", ["scout-user"], "delta", "default", "reports")
	count(trino.rowFilters) == 0 with input as inp
		with trino.user_attrs as{"enabled": true, "groups": ["scout-user"], "allowed_facilities": ["WUSM", "*"]}
		with data.attribute_filters as fixture_attribute_filters
		with data.filtered_tables as fixture_filtered_tables
}

# Admins are treated identically to users — no group bypass. An admin who
# wants unrestricted access sets allowed_facilities: ["*"].
test_admin_without_wildcard_gets_filter if {
	inp := select_input("admin", ["scout-admin"], "delta", "default", "reports")
	expected := {{"expression": "sending_facility IN ('WUSM')"}}
	trino.rowFilters == expected with input as inp
		with trino.user_attrs as{"enabled": true, "groups": ["scout-user"], "allowed_facilities": ["WUSM"]}
		with data.attribute_filters as fixture_attribute_filters
		with data.filtered_tables as fixture_filtered_tables
}

test_admin_without_attrs_gets_zero_row_clamp if {
	inp := select_input("admin", ["scout-admin"], "delta", "default", "reports")
	expected := {{"expression": "1=0"}}
	trino.rowFilters == expected with input as inp
		with trino.user_attrs as{"enabled": true, "groups": ["scout-user"]}
		with data.attribute_filters as fixture_attribute_filters
		with data.filtered_tables as fixture_filtered_tables
}

# Injection defense: bad values are dropped, not interpolated.

test_injection_attempt_dropped if {
	inp := select_input("mallory", ["scout-user"], "delta", "default", "reports")
	expected := {{"expression": "sending_facility IN ('WUSM')"}}
	trino.rowFilters == expected with input as inp
		with trino.user_attrs as{"enabled": true, "groups": ["scout-user"], "allowed_facilities": ["WUSM", "'); DROP TABLE reports; --"]}
		with data.attribute_filters as fixture_attribute_filters
		with data.filtered_tables as fixture_filtered_tables
}

test_only_invalid_values_emits_zero_row_clamp if {
	inp := select_input("mallory", ["scout-user"], "delta", "default", "reports")
	expected := {{"expression": "1=0"}}
	trino.rowFilters == expected with input as inp
		with trino.user_attrs as{"enabled": true, "groups": ["scout-user"], "allowed_facilities": ["bad;value", "$%^"]}
		with data.attribute_filters as fixture_attribute_filters
		with data.filtered_tables as fixture_filtered_tables
}

# A facility value with spaces (e.g. "HOME CARE SERVICES") is valid — the value
# pattern allows spaces and it can't break out of the single-quoted IN list.
test_facility_with_spaces_is_allowed if {
	inp := select_input("alice", ["scout-user"], "delta", "default", "reports")
	expected := {{"expression": "sending_facility IN ('HOME CARE SERVICES')"}}
	trino.rowFilters == expected with input as inp
		with trino.user_attrs as{"enabled": true, "groups": ["scout-user"], "allowed_facilities": ["HOME CARE SERVICES"]}
		with data.attribute_filters as fixture_attribute_filters
		with data.filtered_tables as fixture_filtered_tables
}

# Empty-string / null entries inside a user's facility list ============
# The value regex requires at least one character, so an empty string is
# dropped from the IN list; a null yields undefined from regex.match and is
# likewise dropped. In both cases the remaining valid values still produce a
# filter — malformed list entries never widen access (fail-closed).

test_empty_string_facility_dropped_but_valid_kept if {
	inp := select_input("alice", ["scout-user"], "delta", "default", "reports")
	expected := {{"expression": "sending_facility IN ('WUSM')"}}
	trino.rowFilters == expected with input as inp
		with trino.user_attrs as{"enabled": true, "groups": ["scout-user"], "allowed_facilities": ["WUSM", ""]}
		with data.attribute_filters as fixture_attribute_filters
		with data.filtered_tables as fixture_filtered_tables
}

test_null_facility_dropped_but_valid_kept if {
	inp := select_input("alice", ["scout-user"], "delta", "default", "reports")
	expected := {{"expression": "sending_facility IN ('WUSM')"}}
	trino.rowFilters == expected with input as inp
		with trino.user_attrs as{"enabled": true, "groups": ["scout-user"], "allowed_facilities": ["WUSM", null]}
		with data.attribute_filters as fixture_attribute_filters
		with data.filtered_tables as fixture_filtered_tables
}

test_only_empty_or_null_facilities_clamps_to_zero_rows if {
	# A list containing only empty-string / null entries leaves no valid
	# values, so the 1=0 clamp fires — the user sees nothing, not everything.
	inp := select_input("alice", ["scout-user"], "delta", "default", "reports")
	expected := {{"expression": "1=0"}}
	trino.rowFilters == expected with input as inp
		with trino.user_attrs as{"enabled": true, "groups": ["scout-user"], "allowed_facilities": [""]}
		with data.attribute_filters as fixture_attribute_filters
		with data.filtered_tables as fixture_filtered_tables
	trino.rowFilters == expected with input as inp
		with trino.user_attrs as{"enabled": true, "groups": ["scout-user"], "allowed_facilities": [null]}
		with data.attribute_filters as fixture_attribute_filters
		with data.filtered_tables as fixture_filtered_tables
}

# Rows whose sending_facility is NULL ==================================
# The policy only ever emits the row filter; the SQL engine applies it.
# These two tests pin the emitted expression, which fixes the null-facility
# row outcome by SQL three-valued logic:
#   * A facility-scoped user gets `sending_facility IN (...)`. `NULL IN (...)`
#     evaluates to NULL (not TRUE), so rows with no sending_facility are
#     excluded — hidden from facility-restricted users.
#   * A wildcard (full-access) user gets no filter at all, so no predicate
#     constrains sending_facility and null-facility rows are returned.

test_scoped_user_in_clause_excludes_null_facility_rows if {
	inp := select_input("alice", ["scout-user"], "delta", "default", "reports")
	expected := {{"expression": "sending_facility IN ('WUSM')"}}
	trino.rowFilters == expected with input as inp
		with trino.user_attrs as{"enabled": true, "groups": ["scout-user"], "allowed_facilities": ["WUSM"]}
		with data.attribute_filters as fixture_attribute_filters
		with data.filtered_tables as fixture_filtered_tables
}

test_wildcard_user_sees_null_facility_rows if {
	inp := select_input("alice", ["scout-user"], "delta", "default", "reports")
	count(trino.rowFilters) == 0 with input as inp
		with trino.user_attrs as{"enabled": true, "groups": ["scout-user"], "allowed_facilities": ["*"]}
		with data.attribute_filters as fixture_attribute_filters
		with data.filtered_tables as fixture_filtered_tables
}

# Autocomplete safety: filters must not apply to information_schema or other
# tables outside the allowlist.

test_no_filter_on_information_schema if {
	inp := select_input("alice", ["scout-user"], "delta", "information_schema", "tables")
	count(trino.rowFilters) == 0 with input as inp
		with trino.user_attrs as{"enabled": true, "groups": ["scout-user"], "allowed_facilities": ["WUSM"]}
		with data.attribute_filters as fixture_attribute_filters
		with data.filtered_tables as fixture_filtered_tables
}

test_no_filter_on_unscoped_delta_table if {
	# A delta.default table not in the attribute_filters allowlist gets no filter
	# — even when the user has attributes that would otherwise filter.
	inp := select_input("alice", ["scout-user"], "delta", "default", "other_table")
	count(trino.rowFilters) == 0 with input as inp
		with trino.user_attrs as{"enabled": true, "groups": ["scout-user"], "allowed_facilities": ["WUSM"]}
		with data.attribute_filters as fixture_attribute_filters
		with data.filtered_tables as fixture_filtered_tables
}

test_no_filter_on_system_catalog if {
	inp := select_input("alice", ["scout-user"], "system", "runtime", "queries")
	count(trino.rowFilters) == 0 with input as inp
		with trino.user_attrs as{"enabled": true, "groups": ["scout-user"], "allowed_facilities": ["WUSM"]}
		with data.attribute_filters as fixture_attribute_filters
		with data.filtered_tables as fixture_filtered_tables
}

# === Row filters: multi-attribute (generic mechanism) ========================
# These tests cover what the refactor enables — adding a new restriction
# dimension (modality) is a data-only change. The rego doesn't know about
# modality specifically; it loops over data.attribute_filters.

test_two_attributes_emit_two_filters if {
	# With both facility and modality configured, a user constrained on
	# both dimensions gets two AND-composed row filters.
	inp := select_input("alice", ["scout-user"], "delta", "default", "reports")
	expected := {
		{"expression": "sending_facility IN ('WUSM')"},
		{"expression": "modality IN ('CT')"},
	}
	trino.rowFilters == expected with input as inp
		with trino.user_attrs as{"enabled": true, "groups": ["scout-user"], "allowed_facilities": ["WUSM"], "allowed_modalities": ["CT"]}
		with data.attribute_filters as fixture_two_attribute_filters
		with data.filtered_tables as fixture_filtered_tables
}

test_wildcard_one_attribute_still_filters_other if {
	# allowed_facilities=["*"] disables only the facility filter; the
	# modality filter still applies.
	inp := select_input("alice", ["scout-user"], "delta", "default", "reports")
	expected := {{"expression": "modality IN ('CT','MR')"}}
	trino.rowFilters == expected with input as inp
		with trino.user_attrs as{"enabled": true, "groups": ["scout-user"], "allowed_facilities": ["*"], "allowed_modalities": ["CT", "MR"]}
		with data.attribute_filters as fixture_two_attribute_filters
		with data.filtered_tables as fixture_filtered_tables
}

test_missing_attribute_clamps_to_zero_rows if {
	# User has facility values but never set allowed_modalities. The
	# modality dimension has no wildcard and no valid values, so the
	# 1=0 clamp fires — defense-in-depth against forgetting to set
	# attributes on a new restriction dimension.
	inp := select_input("alice", ["scout-user"], "delta", "default", "reports")
	expected := {
		{"expression": "sending_facility IN ('WUSM')"},
		{"expression": "1=0"},
	}
	trino.rowFilters == expected with input as inp
		with trino.user_attrs as{"enabled": true, "groups": ["scout-user"], "allowed_facilities": ["WUSM"]}
		with data.attribute_filters as fixture_two_attribute_filters
		with data.filtered_tables as fixture_filtered_tables
}

# View-owner principals bypass row filters and column masks because
# Trino re-evaluates the view's underlying reads against the view's
# OWNER identity for SECURITY DEFINER views. The invoker's AuthZ is
# still enforced at the view level (the view is itself in filtered_tables).

test_view_owner_bypasses_row_filter if {
	# 'trino' is the view-owner service principal; its underlying-table
	# reads must NOT be clamped, even though `trino` has no Keycloak
	# attributes (which would normally trigger the 1=0 clamp).
	inp := select_input("trino", [], "delta", "default", "reports")
	count(trino.rowFilters) == 0 with input as inp
		with trino.user_attrs as{"enabled": true, "groups": ["scout-user"]}
		with data.attribute_filters as fixture_attribute_filters
		with data.filtered_tables as fixture_filtered_tables
		with data.view_owner_principals as fixture_view_owner_principals
}

test_view_owner_bypasses_column_mask if {
	# Same exemption for column masks: a DEFINER view's underlying read
	# of a PHI column must surface the raw value so the invoker's mask
	# (applied at the view-level read) can substitute the redaction.
	inp := batch_mask_input("trino", [], "delta", "default", "reports",
		["patient_name"])
	count(trino.batchColumnMasks) == 0 with input as inp
		with trino.user_attrs as{"enabled": true, "groups": ["scout-user"], "redact_select_identifiers": ["true"]}
		with data.masked_columns as fixture_masked_columns
		with data.view_owner_principals as fixture_view_owner_principals
}

test_non_view_owner_still_gets_row_filter if {
	# Regression: declaring a view-owner principal doesn't accidentally
	# exempt other users (the invoker) from row filters.
	inp := select_input("alice", ["scout-user"], "delta", "default", "reports")
	expected := {{"expression": "1=0"}}
	trino.rowFilters == expected with input as inp
		with trino.user_attrs as{"enabled": true, "groups": ["scout-user"]}
		with data.attribute_filters as fixture_attribute_filters
		with data.filtered_tables as fixture_filtered_tables
		with data.view_owner_principals as fixture_view_owner_principals
}

# Per-attribute `tables` override: when an attribute filter declares its
# own tables list, that subset wins over the global filtered_tables.
# Used when a column only exists on a subset of the filtered tables.

test_attribute_tables_override_scopes_filter if {
	# Filter applies to the override's table, not the global list.
	override_filters := {"allowed_facilities": {
		"column": "sending_facility",
		"tables": [{"catalog": "delta", "schema": "default", "table": "reports"}],
	}}
	inp := select_input("alice", ["scout-user"], "delta", "default", "reports")
	expected := {{"expression": "sending_facility IN ('WUSM')"}}
	trino.rowFilters == expected with input as inp
		with trino.user_attrs as{"enabled": true, "groups": ["scout-user"], "allowed_facilities": ["WUSM"]}
		with data.attribute_filters as override_filters
		with data.filtered_tables as [{"catalog": "delta", "schema": "default", "table": "other"}]
}

test_attribute_tables_override_skips_unscoped_table if {
	# Other tables in the global filtered_tables list don't pick up a
	# filter from an attribute that explicitly scopes to a subset.
	override_filters := {"allowed_facilities": {
		"column": "sending_facility",
		"tables": [{"catalog": "delta", "schema": "default", "table": "reports"}],
	}}
	inp := select_input("alice", ["scout-user"], "delta", "default", "reports_dx")
	count(trino.rowFilters) == 0 with input as inp
		with trino.user_attrs as{"enabled": true, "groups": ["scout-user"], "allowed_facilities": ["WUSM"]}
		with data.attribute_filters as override_filters
		with data.filtered_tables as [{"catalog": "delta", "schema": "default", "table": "reports_dx"}]
}

# === Column masks ============================================================

test_phi_columns_unmasked_when_default_unset if {
	# Opt-in: redact_select_identifiers unset -> no mask. Redaction is an admin grant,
	# not a default (a new user's projected identifier columns come through
	# in the clear until an admin sets redact_select_identifiers="true").
	inp := batch_mask_input("alice", ["scout-user"], "delta", "default", "reports",
		["patient_name", "modality", "sending_facility"])
	count(trino.batchColumnMasks) == 0 with input as inp
		with trino.user_attrs as{"enabled": true, "groups": ["scout-user"]}
		with data.masked_columns as fixture_masked_columns
}

test_phi_columns_masked_when_explicit_true if {
	inp := batch_mask_input("alice", ["scout-user"], "delta", "default", "reports",
		["patient_name"])
	expected := {{"index": 0, "viewExpression": {"expression": "'[REDACTED]'"}}}
	trino.batchColumnMasks == expected with input as inp
		with trino.user_attrs as{"enabled": true, "groups": ["scout-user"], "redact_select_identifiers": ["true"]}
		with data.masked_columns as fixture_masked_columns
}

test_phi_columns_unmasked_when_explicit_false if {
	inp := batch_mask_input("alice", ["scout-user"], "delta", "default", "reports",
		["patient_name", "full_patient_name", "zip_or_postal_code"])
	count(trino.batchColumnMasks) == 0 with input as inp
		with trino.user_attrs as{"enabled": true, "groups": ["scout-user"], "redact_select_identifiers": ["false"]}
		with data.masked_columns as fixture_masked_columns
}

test_phi_columns_unmasked_when_empty_list if {
	# redact_select_identifiers present but [] (e.g. an admin-API PUT that bypasses the
	# user-profile options validation) leaves columns unmasked — only an
	# explicit ["true"] enables masking under the opt-in default.
	inp := batch_mask_input("alice", ["scout-user"], "delta", "default", "reports",
		["patient_name"])
	count(trino.batchColumnMasks) == 0 with input as inp
		with trino.user_attrs as {"enabled": true, "groups": ["scout-user"], "redact_select_identifiers": []}
		with data.masked_columns as fixture_masked_columns
}

test_phi_columns_unmasked_when_value_not_true if {
	# Only the literal "true" in attributes[0] enables masking. A leading
	# value that isn't "true" leaves columns unmasked and doesn't fall
	# through to a later "true" in the array.
	inp := batch_mask_input("alice", ["scout-user"], "delta", "default", "reports",
		["patient_name"])
	count(trino.batchColumnMasks) == 0 with input as inp
		with trino.user_attrs as {"enabled": true, "groups": ["scout-user"], "redact_select_identifiers": ["", "true"]}
		with data.masked_columns as fixture_masked_columns
}

test_admin_phi_unmasked_when_explicit_false if {
	# Admins use the same opt-in as users — set redact_select_identifiers: "false"
	inp := batch_mask_input("admin", ["scout-admin"], "delta", "default", "reports",
		["patient_name"])
	count(trino.batchColumnMasks) == 0 with input as inp
		with trino.user_attrs as{"enabled": true, "groups": ["scout-user"], "redact_select_identifiers": ["false"]}
		with data.masked_columns as fixture_masked_columns
}

test_admin_phi_unmasked_when_default if {
	# Admins use the same opt-in as users — without an explicit
	# redact_select_identifiers="true" no mask is applied.
	inp := batch_mask_input("admin", ["scout-admin"], "delta", "default", "reports",
		["patient_name"])
	count(trino.batchColumnMasks) == 0 with input as inp
		with trino.user_attrs as{"enabled": true, "groups": ["scout-user"]}
		with data.masked_columns as fixture_masked_columns
}

test_multiple_phi_columns_in_batch_all_masked if {
	inp := batch_mask_input("alice", ["scout-user"], "delta", "default", "reports",
		["patient_name", "modality", "zip_or_postal_code"])
	expected := {
		{"index": 0, "viewExpression": {"expression": "'[REDACTED]'"}},
		{"index": 2, "viewExpression": {"expression": "'[REDACTED]'"}},
	}
	trino.batchColumnMasks == expected with input as inp
		with trino.user_attrs as{"enabled": true, "groups": ["scout-user"], "redact_select_identifiers": ["true"]}
		with data.masked_columns as fixture_masked_columns
}

test_no_masked_columns_in_batch_emits_empty if {
	# Masking on, but the projection has no PHI-named columns -> no masks.
	inp := batch_mask_input("alice", ["scout-user"], "delta", "default", "reports",
		["modality", "sending_facility"])
	count(trino.batchColumnMasks) == 0 with input as inp
		with trino.user_attrs as{"enabled": true, "groups": ["scout-user"], "redact_select_identifiers": ["true"]}
		with data.masked_columns as fixture_masked_columns
}

test_mask_only_in_delta_catalog if {
	# A PHI-named column outside delta gets no mask, even with masking on.
	inp := batch_mask_input("alice", ["scout-user"], "system", "runtime", "queries",
		["patient_name"])
	count(trino.batchColumnMasks) == 0 with input as inp
		with trino.user_attrs as{"enabled": true, "groups": ["scout-user"], "redact_select_identifiers": ["true"]}
		with data.masked_columns as fixture_masked_columns
}

test_mask_applies_to_any_delta_table if {
	# Mask is column-scoped within delta — same column on a different delta
	# table is also masked.
	inp := batch_mask_input("alice", ["scout-user"], "delta", "default", "reports_latest",
		["patient_name"])
	expected := {{"index": 0, "viewExpression": {"expression": "'[REDACTED]'"}}}
	trino.batchColumnMasks == expected with input as inp
		with trino.user_attrs as{"enabled": true, "groups": ["scout-user"], "redact_select_identifiers": ["true"]}
		with data.masked_columns as fixture_masked_columns
}

# Mask expression depends on column type: varchar columns get the
# literal '[REDACTED]', everything else gets bare NULL so Trino's
# analyzer can coerce it to the column's declared type.

test_complex_type_masked_with_null if {
	# full_patient_name is array(row(...)) in Scout's schema. The mask
	# is bare NULL — relies on Trino's analyzer to type-coerce.
	complex_type := "array(row(family_name varchar, given_name varchar))"
	inp := batch_mask_input_typed("alice", ["scout-user"], "delta", "default", "reports",
		[{"name": "full_patient_name", "type": complex_type}])
	expected := {{"index": 0, "viewExpression": {"expression": "NULL"}}}
	trino.batchColumnMasks == expected with input as inp
		with trino.user_attrs as{"enabled": true, "groups": ["scout-user"], "redact_select_identifiers": ["true"]}
		with data.masked_columns as fixture_masked_columns
}

test_varchar_with_length_masked_with_redacted if {
	# varchar(255) still gets the visible '[REDACTED]' mask — the
	# startswith("varchar") check covers parameterized varchars too.
	inp := batch_mask_input_typed("alice", ["scout-user"], "delta", "default", "reports",
		[{"name": "patient_name", "type": "varchar(255)"}])
	expected := {{"index": 0, "viewExpression": {"expression": "'[REDACTED]'"}}}
	trino.batchColumnMasks == expected with input as inp
		with trino.user_attrs as{"enabled": true, "groups": ["scout-user"], "redact_select_identifiers": ["true"]}
		with data.masked_columns as fixture_masked_columns
}

test_mixed_types_in_batch if {
	# A batch with one varchar and one complex column emits the right
	# mask for each.
	inp := batch_mask_input_typed("alice", ["scout-user"], "delta", "default", "reports", [
		{"name": "patient_name", "type": "varchar"},
		{"name": "full_patient_name", "type": "array(row(family_name varchar))"},
	])
	expected := {
		{"index": 0, "viewExpression": {"expression": "'[REDACTED]'"}},
		{"index": 1, "viewExpression": {"expression": "NULL"}},
	}
	trino.batchColumnMasks == expected with input as inp
		with trino.user_attrs as{"enabled": true, "groups": ["scout-user"], "redact_select_identifiers": ["true"]}
		with data.masked_columns as fixture_masked_columns
}

# === ImpersonateUser ==========================================================
# Only the three configured Trino service principals may impersonate. End users
# (scout-user, scout-admin) cannot — they connect with their own JWT and that's
# the identity Trino checks.

impersonate_input(principal, target_user) := {
	"context": {"identity": {"user": principal, "groups": []}},
	"action": {
		"operation": "ImpersonateUser",
		"resource": {"user": {"user": target_user}},
	},
}

superset_principal := "service-account-superset_svc"

report_viewer_principal := "service-account-report_viewer_svc"

test_superset_svc_can_impersonate if {
	trino.allow with input as impersonate_input(superset_principal, "alice@example.org")
}

# The retired Voilà principal's Keycloak client can outlive it on a site's realm.
test_voila_svc_cannot_impersonate if {
	not trino.allow with input as impersonate_input("service-account-voila_svc", "alice@example.org")
}

test_report_viewer_svc_can_impersonate if {
	trino.allow with input as impersonate_input(report_viewer_principal, "alice@example.org")
}

test_random_user_cannot_impersonate if {
	not trino.allow with input as impersonate_input("alice@example.org", "bob@example.org")
}

test_service_principal_cannot_impersonate_a_service_principal if {
	not trino.allow with input as impersonate_input(superset_principal, report_viewer_principal)
	not trino.allow with input as impersonate_input(report_viewer_principal, superset_principal)
}

test_service_principal_cannot_impersonate_a_view_owner if {
	not trino.allow with input as impersonate_input(superset_principal, "trino")
		with data.view_owner_principals as fixture_view_owner_principals
}

# Trino identities keep `service-account-`, so a name that matches a
# trusted principal only after adding or dropping the prefix is a stranger.
test_a_near_name_is_not_the_principal_it_resembles if {
	not trino.allow with input as impersonate_input("superset_svc", "alice@example.org")
	not trino.allow with input as select_input("service-account-trino", [], "delta", "default", "reports")
		with data.view_owner_principals as fixture_view_owner_principals
	not trino.allow with input as execute_query_input("service-account-trino", [])
		with data.view_owner_principals as fixture_view_owner_principals
}

test_an_app_principal_is_inert_without_a_grant if {
	not trino.allow with input as execute_query_input("service-account-subject-broker", [])
	not trino.allow with input as select_input("service-account-subject-broker", [], "delta", "default", "reports")
}

test_admin_cannot_impersonate if {
	# Even scout-admin members can't impersonate from a regular user identity —
	# only the dedicated service principals are on the allowlist.
	not trino.allow with input as impersonate_input("admin@example.org", "bob@example.org")
}

# === Bundle-driven user attributes (data.users) ==============================
# ADR 0021: per-user attributes come from OPA's data document (populated
# by the Keycloak SPI listener via a MinIO-hosted bundle), not from
# http.send. Tests below verify the end-to-end /allow gate honors the
# bundle's `enabled` flag and treats absent-from-bundle as deny.

test_user_attrs_reads_from_data_users if {
	# The end-to-end rule: identity → data.users[user] → attrs map.
	# Tests for downstream rules use `with trino.user_attrs as{...}`
	# directly; this one nails down that the lookup path itself works.
	inp := select_input("alice", ["scout-user"], "delta", "default", "reports")
	expected := {"enabled": true, "groups": ["scout-user"], "allowed_facilities": ["WUSM"]}
	trino.user_attrs == expected with input as inp
		with data.users as {"alice": expected, "bob": {"enabled": false}}
}

test_user_attrs_defaults_to_disabled_when_absent_from_bundle if {
	# A user not in the bundle gets the default {"enabled": false}.
	# This is the "newly onboarded but not yet provisioned" case, and
	# also the "listener hasn't published a bundle yet" case during
	# the very first deploy.
	inp := select_input("alice", ["scout-user"], "delta", "default", "reports")
	trino.user_attrs == {"enabled": false} with input as inp
		with data.users as {"bob": {"enabled": true, "groups": ["scout-user"]}}
}

test_user_attrs_default_when_data_users_missing_entirely if {
	# Pre-bundle-load (OPA pod just started, bundle plugin hasn't
	# finished its first pull): data.users key may not exist yet.
	# Default must still resolve cleanly.
	inp := select_input("alice", ["scout-user"], "delta", "default", "reports")
	trino.user_attrs == {"enabled": false} with input as inp
}

test_enabled_user_in_bundle_can_select if {
	inp := select_input("alice", ["scout-user"], "delta", "default", "reports")
	trino.allow with input as inp
		with data.users as {"alice": {"enabled": true, "groups": ["scout-user"], "allowed_facilities": ["WUSM"]}}
}

test_enabled_user_not_in_approved_group_denied if {
	# Federated user that landed in Keycloak via the upstream IdP but
	# hasn't gone through Scout's approval flow yet (not in scout-user).
	# Bundle reflects enabled=true but groups=[] — the approval gate
	# should still deny.
	inp := select_input("federated", ["scout-user"], "delta", "default", "reports")
	not trino.allow with input as inp
		with data.users as {"federated": {"enabled": true, "groups": [], "allowed_facilities": ["WUSM"]}}
}

test_enabled_user_in_scout_admin_can_select if {
	# scout-admin is in the hardcoded approved_groups set in main.rego;
	# a user in scout-admin but not scout-user is still approved.
	inp := select_input("admin", ["scout-admin"], "delta", "default", "reports")
	trino.allow with input as inp
		with data.users as {"admin": {"enabled": true, "groups": ["scout-admin"], "allowed_facilities": ["*"]}}
}

test_disabled_user_in_bundle_denied_at_allow if {
	# An admin disabling alice in Keycloak → listener publishes
	# enabled:false → next decision after bundle pull denies at /allow,
	# not just at row-filter level. Defense in depth over the 1=0
	# zero-row clamp.
	inp := select_input("alice", ["scout-user"], "delta", "default", "reports")
	not trino.allow with input as inp
		with data.users as {"alice": {"enabled": false, "allowed_facilities": ["WUSM"]}}
}

test_unknown_user_denied_at_allow if {
	# Identity is set, but the user isn't in data.users. Could be a
	# typo'd JWT, a service principal not on the impersonation
	# allowlist, or a user provisioned in Keycloak but not yet
	# published to the bundle. Deny.
	inp := select_input("ghost", ["scout-user"], "delta", "default", "reports")
	not trino.allow with input as inp with data.users as {}
}

test_disabled_user_denied_on_show_catalogs if {
	# Catalog-less ops also gate on user_enabled — a disabled user
	# can't even enumerate catalogs.
	inp := {
		"context": {"identity": {"user": "alice", "groups": ["scout-user"]}},
		"action": {"operation": "ShowCatalogs"},
	}
	not trino.allow with input as inp
		with data.users as {"alice": {"enabled": false}}
}

# === System-identity carve-outs ==============================================
# View-owner principals (trino) and impersonation service principals
# (the Superset and report-viewer service accounts) aren't approved users. The
# is_system_identity carve-out exempts them from user_enabled so their
# operations don't deny by default.

test_view_owner_allowed_without_bundle_entry if {
	# `trino` is the view owner for DEFINER views created by
	# hl7-transformer. When an invoker queries one of those views,
	# Trino evaluates the underlying-table reads as `trino`. That
	# identity isn't in Keycloak's user list, so it won't be in the
	# bundle — but it must still be allowed.
	inp := select_input("trino", [], "delta", "default", "reports")
	trino.allow with input as inp
		with data.users as {}
		with data.view_owner_principals as fixture_view_owner_principals
}

test_impersonation_service_principal_allowed_without_bundle_entry if {
	# The Superset service account only ever calls ImpersonateUser; the
	# impersonated end-user is what subsequent decisions evaluate.
	not trino.user_attrs.enabled with input as impersonate_input(superset_principal, "alice@example.org")
		with data.users as {}
	trino.allow with input as impersonate_input(superset_principal, "alice@example.org")
		with data.users as {}
}

# === Report Viewer's cache version reads ======================================
# Report Viewer reads each table's latest commit from $history as its own
# identity; only that read escapes the row filters.

history_filter_check(user, table) := filters if {
	filters := trino.rowFilters with input as select_input(user, [], "delta", "default", table)
		with trino.user_attrs as {}
		with data.attribute_filters as fixture_attribute_filters
		with data.filtered_tables as [{"catalog": "delta", "schema": "default", "table_prefix": "reports"}]
}

test_report_viewer_reads_history_unfiltered if {
	count(history_filter_check(report_viewer_principal, "reports_latest$history")) == 0
}

test_report_viewer_other_metadata_tables_stay_filtered if {
	history_filter_check(report_viewer_principal, "reports_latest$files") == {{"expression": "1=0"}}
	history_filter_check(report_viewer_principal, "reports_latest$partitions") == {{"expression": "1=0"}}
	history_filter_check(report_viewer_principal, "reports_latest") == {{"expression": "1=0"}}
}

test_other_identities_history_stays_filtered if {
	history_filter_check(superset_principal, "reports_latest$history") == {{"expression": "1=0"}}
	history_filter_check("alice", "reports_latest$history") == {{"expression": "1=0"}}
}

# === App principals ===========================================================
# A Pluggable App's principal reads only the app views its client grants, and
# only while the bundle marks it an enabled service account.

app_principal_user := "service-account-subject-broker"

app_principal_attrs := {
	"enabled": true,
	"groups": [],
	"service_account": true,
	"app_views": ["patient_id_links"],
}

schema_input(user, operation, schema) := {
	"context": {"identity": {"user": user, "groups": [], "extraCredentials": {"zone": "clinical"}}},
	"action": {"operation": operation, "resource": {"schema": {"catalogName": "delta", "schemaName": schema}}},
}

access_catalog_input(user, catalog) := {
	"context": {"identity": {"user": user, "groups": []}},
	"action": {"operation": "AccessCatalog", "resource": {"catalog": {"name": catalog}}},
}

test_app_principal_selects_its_granted_view if {
	trino.allow with input as select_input(app_principal_user, [], "delta", "app_views", "patient_id_links")
		with trino.user_attrs as app_principal_attrs
	trino.allow with input as execute_query_input(app_principal_user, [])
		with trino.user_attrs as app_principal_attrs
	trino.allow with input as access_catalog_input(app_principal_user, "delta")
		with trino.user_attrs as app_principal_attrs
}

test_app_principal_reads_nothing_else if {
	not trino.allow with input as select_input(app_principal_user, [], "delta", "app_views", "other_view")
		with trino.user_attrs as app_principal_attrs
	not trino.allow with input as select_input(app_principal_user, [], "delta", "default", "reports")
		with trino.user_attrs as app_principal_attrs
	not trino.allow with input as select_input(app_principal_user, [], "delta", "default", "reports_report_patient_mapping")
		with trino.user_attrs as app_principal_attrs
	not trino.allow with input as select_input(app_principal_user, [], "system", "runtime", "queries")
		with trino.user_attrs as app_principal_attrs
	not trino.allow with input as access_catalog_input(app_principal_user, "system")
		with trino.user_attrs as app_principal_attrs
}

test_app_principal_cannot_list_what_it_reads if {
	not trino.allow with input as schema_input(app_principal_user, "FilterSchemas", "app_views")
		with trino.user_attrs as app_principal_attrs
	not trino.allow with input as schema_input(app_principal_user, "ShowTables", "app_views")
		with trino.user_attrs as app_principal_attrs
}

test_a_grant_names_only_app_views if {
	attrs := object.union(app_principal_attrs, {"app_views": ["reports"]})
	not trino.allow with input as select_input(app_principal_user, [], "delta", "default", "reports")
		with trino.user_attrs as attrs
}

test_a_disabled_service_account_loses_its_grant if {
	attrs := object.union(app_principal_attrs, {"enabled": false})
	not trino.allow with input as select_input(app_principal_user, [], "delta", "app_views", "patient_id_links")
		with trino.user_attrs as attrs
	not trino.allow with input as execute_query_input(app_principal_user, [])
		with trino.user_attrs as attrs
}

# The listener writes the flag as a boolean after the user's attributes, so an
# attribute of the same name, which is always a list, can't stand in for it.
test_only_the_listeners_flag_makes_an_app_principal if {
	no_flag := object.remove(app_principal_attrs, ["service_account"])
	not trino.allow with input as select_input(app_principal_user, [], "delta", "app_views", "patient_id_links")
		with trino.user_attrs as no_flag
	attribute_flag := object.union(app_principal_attrs, {"service_account": ["true"]})
	not trino.allow with input as select_input(app_principal_user, [], "delta", "app_views", "patient_id_links")
		with trino.user_attrs as attribute_flag
}

test_users_cannot_see_app_views if {
	attrs := {"enabled": true, "groups": ["scout-admin"], "bypass_hidden_tables": ["true"]}
	not trino.allow with input as select_input("alice", ["scout-admin"], "delta", "app_views", "patient_id_links")
		with trino.user_attrs as attrs
	not trino.allow with input as schema_input("alice", "FilterSchemas", "app_views")
		with trino.user_attrs as attrs
	not trino.allow with input as schema_input("alice", "ShowTables", "app_views")
		with trino.user_attrs as attrs
	trino.allow with input as schema_input("alice", "FilterSchemas", "default")
		with trino.user_attrs as attrs
}

test_a_user_with_app_views_attribute_gets_nothing if {
	attrs := {"enabled": true, "groups": ["scout-user"], "app_views": ["patient_id_links"]}
	not trino.allow with input as select_input("alice", ["scout-user"], "delta", "app_views", "patient_id_links")
		with trino.user_attrs as attrs
}

test_app_principal_reads_unfiltered_and_unmasked if {
	inp := select_input(app_principal_user, [], "delta", "app_views", "patient_id_links")
	count(trino.rowFilters) == 0 with input as inp
		with trino.user_attrs as app_principal_attrs
		with data.attribute_filters as fixture_attribute_filters
		with data.filtered_tables as [{"catalog": "delta", "schema": "app_views", "table": "patient_id_links"}]
	count(trino.rowFilters) == 0 with input as inp
		with trino.user_attrs as object.union(app_principal_attrs, {"allowed_facilities": ["WUSM"]})
		with data.attribute_filters as fixture_attribute_filters
		with data.filtered_tables as [{"catalog": "delta", "schema": "app_views", "table": "patient_id_links"}]
	masks := batch_mask_input(app_principal_user, [], "delta", "app_views", "patient_id_links", ["mpi"])
	count(trino.batchColumnMasks) == 0 with input as masks
		with trino.user_attrs as object.union(app_principal_attrs, {"redact_select_identifiers": ["true"]})
		with data.masked_columns as ["mpi"]
}

test_service_accounts_cannot_be_impersonated if {
	not trino.allow with input as impersonate_input(superset_principal, app_principal_user)
	not trino.allow with input as impersonate_input(report_viewer_principal, "service-account-anything")
}

test_app_principal_cannot_impersonate if {
	not trino.allow with input as impersonate_input(app_principal_user, "alice@example.org")
		with trino.user_attrs as app_principal_attrs
}

test_app_principal_through_the_bundle if {
	trino.allow with input as select_input(app_principal_user, [], "delta", "app_views", "patient_id_links")
		with data.users as {app_principal_user: app_principal_attrs}
	not trino.allow with input as select_input(app_principal_user, [], "delta", "app_views", "patient_id_links")
		with data.users as {}
}

test_a_service_account_in_an_approved_group_is_not_a_user if {
	attrs := object.union(app_principal_attrs, {"groups": ["scout-admin"], "bypass_hidden_tables": ["true"]})
	not trino.allow with input as select_input(app_principal_user, [], "delta", "default", "reports")
		with trino.user_attrs as attrs
	not trino.allow with input as schema_input(app_principal_user, "FilterSchemas", "default")
		with trino.user_attrs as attrs
	not trino.allow with input as access_catalog_input(app_principal_user, "system")
		with trino.user_attrs as attrs
}

test_app_principal_exemptions_stop_at_app_views if {
	inp := select_input(app_principal_user, [], "delta", "default", "reports")
	trino.rowFilters == {{"expression": "1=0"}} with input as inp
		with trino.user_attrs as app_principal_attrs
		with data.attribute_filters as fixture_attribute_filters
		with data.filtered_tables as [{"catalog": "delta", "schema": "default", "table": "reports"}]
	masks := batch_mask_input(app_principal_user, [], "delta", "default", "reports", ["mpi"])
	count(trino.batchColumnMasks) == 1 with input as masks
		with trino.user_attrs as object.union(app_principal_attrs, {"redact_select_identifiers": ["true"]})
		with data.masked_columns as ["mpi"]
}
