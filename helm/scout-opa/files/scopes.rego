package trino

# Row filters for lake tables whose rows carry an access scope (schema `imaging`), and for the grants
# tables they are checked against (schema `access`). Evaluated together with main.rego.
#
# Every `imaging` row carries `access_scope` (the project that owns it) and `access_type` (the data type
# access is granted by). A user may read a row when access.scope_members gives them an owned grant on
# that (scope, type), or when the row is shared into a scope where they hold a shared grant on its
# type. Username '*' rows are grants to everyone.
#
# The subqueries run as the querying user, so the grants tables carry filters of their own. Anything in
# either schema that has no rule here returns no rows, so a table registered before its rule exists is
# never readable.

import rego.v1

scope_catalog := "delta"

scope_fact_schema := "imaging"

scope_grant_schema := "access"

# imaging table -> the column holding the key that access.scope_items rows point at, and their kind.
scope_fact_tables := {
	"studies": {"item_column": "study_key", "item_kind": "study"},
	"series": {"item_column": "study_key", "item_kind": "study"},
	"series_headers": {"item_column": "study_key", "item_kind": "study"},
	"subjects": {"item_column": "subject_key", "item_kind": "subject"},
}

scope_username_pattern := `^[A-Za-z0-9._@-]+$`

scope_schema := input.action.resource.table.schemaName if {
	input.action.resource.table.catalogName == scope_catalog
	input.action.resource.table.schemaName in {scope_fact_schema, scope_grant_schema}
}

scope_table := input.action.resource.table.tableName if scope_schema

scope_user := u if {
	u := input.context.identity.user
	regex.match(scope_username_pattern, u)
}

scope_grants(u, kind) := sprintf(
	concat(" ", [
		"(SELECT concat(m.scope_id, '|', m.data_type) FROM %s.%s.scope_members m",
		"WHERE m.username IN ('%s', '*') AND m.%s)",
	]),
	[scope_catalog, scope_grant_schema, u, kind],
)

scope_expression := sprintf(
	concat(" ", [
		"concat(access_scope, '|', access_type) IN %s",
		"OR %s IN (SELECT i.item_key FROM %s.%s.scope_items i",
		"WHERE i.item_kind = '%s' AND concat(i.scope_id, '|', i.data_type) IN %s)",
	]),
	[scope_grants(scope_user, "owned"), e.item_column, scope_catalog, scope_grant_schema, e.item_kind, scope_grants(scope_user, "shared")],
) if {
	scope_schema == scope_fact_schema
	e := scope_fact_tables[scope_table]
}

# A user sees only their own grants.
scope_expression := sprintf("username IN ('%s', '*')", [scope_user]) if {
	scope_schema == scope_grant_schema
	scope_table == "scope_members"
}

# A share is visible only to users who may read the shared item there: a shared grant on that scope for
# the item's data type.
scope_expression := sprintf("concat(scope_id, '|', data_type) IN %s", [scope_grants(scope_user, "shared")]) if {
	scope_schema == scope_grant_schema
	scope_table == "scope_items"
}

# Scopes that aren't private are listed to everyone; private ones only to users with a grant in them.
scope_expression := sprintf(
	concat(" ", [
		"accessibility <> 'private' OR scope_id IN",
		"(SELECT m.scope_id FROM %s.%s.scope_members m WHERE m.username IN ('%s', '*'))",
	]),
	[scope_catalog, scope_grant_schema, scope_user],
) if {
	scope_schema == scope_grant_schema
	scope_table == "scopes"
}

rowFilters contains {"expression": scope_expression} if {
	not is_view_owner
	scope_schema
}

rowFilters contains {"expression": "1=0"} if {
	not is_view_owner
	scope_schema
	not scope_expression
}

# Metadata tables (`studies$history`, `studies$partitions`, ...) describe files and column ranges without
# passing through a row filter.
is_hidden_table if {
	scope_schema
	contains(scope_table, "$")
}
