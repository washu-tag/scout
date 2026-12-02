package trino_test

import data.trino
import rego.v1

# Tests for scopes.rego. `select_input` comes from main_test.rego (same package).

scope_user_attrs := {"enabled": true, "groups": ["scout-user"]}

scope_filters(user, schema, table) := filters if {
	filters := trino.rowFilters with input as select_input(user, [], "delta", schema, table)
		with trino.user_attrs as scope_user_attrs
		with data.view_owner_principals as ["trino"]
}

owned_grants(user) := sprintf("(SELECT concat(m.scope_id, '|', m.data_type) FROM delta.access.scope_members m WHERE m.username IN ('%s', '*') AND m.owned)", [user])

shared_grants(user) := sprintf("(SELECT concat(m.scope_id, '|', m.data_type) FROM delta.access.scope_members m WHERE m.username IN ('%s', '*') AND m.shared)", [user])

fact_filter(user, item_column, item_kind) := sprintf(
	"concat(access_scope, '|', access_type) IN %s OR %s IN (SELECT i.item_key FROM delta.access.scope_items i WHERE i.item_kind = '%s' AND concat(i.scope_id, '|', i.data_type) IN %s)",
	[owned_grants(user), item_column, item_kind, shared_grants(user)],
)

test_session_tables_are_filtered_by_owned_grants_or_shares_of_the_study if {
	every table in ["studies", "series", "series_headers"] {
		scope_filters("alice", "imaging", table) == {{"expression": fact_filter("alice", "study_key", "study")}}
	}
}

test_subjects_are_filtered_by_owned_grants_or_shares_of_the_subject if {
	scope_filters("alice", "imaging", "subjects") == {{"expression": fact_filter("alice", "subject_key", "subject")}}
}

test_keycloak_style_usernames_are_accepted if {
	scope_filters("a.user-1@example.org", "imaging", "studies") == {{"expression": fact_filter("a.user-1@example.org", "study_key", "study")}}
}

test_a_username_that_could_break_out_of_the_sql_string_gets_no_rows if {
	every user in ["x' OR '1'='1", "a b", "semi;colon", ""] {
		every t in [["imaging", "studies"], ["access", "scope_members"], ["access", "scope_items"], ["access", "scopes"]] {
			scope_filters(user, t[0], t[1]) == {{"expression": "1=0"}}
		}
	}
}

test_a_table_in_either_schema_without_a_rule_returns_no_rows if {
	scope_filters("alice", "imaging", "instances") == {{"expression": "1=0"}}
	scope_filters("alice", "access", "audit") == {{"expression": "1=0"}}
}

test_users_see_only_their_own_grants if {
	scope_filters("alice", "access", "scope_members") == {{"expression": "username IN ('alice', '*')"}}
}

test_shares_are_visible_only_with_a_shared_grant_on_the_scope_and_type if {
	expected := sprintf("concat(scope_id, '|', data_type) IN %s", [shared_grants("alice")])
	scope_filters("alice", "access", "scope_items") == {{"expression": expected}}
}

test_private_scopes_are_listed_only_to_users_with_a_grant_there if {
	expected := "accessibility <> 'private' OR scope_id IN (SELECT m.scope_id FROM delta.access.scope_members m WHERE m.username IN ('alice', '*'))"
	scope_filters("alice", "access", "scopes") == {{"expression": expected}}
}

test_other_schemas_and_catalogs_get_no_scope_filter if {
	count(scope_filters("alice", "default", "studies")) == 0
	other := trino.rowFilters with input as select_input("alice", [], "other", "imaging", "studies")
		with trino.user_attrs as scope_user_attrs
	count(other) == 0
}

test_the_view_owner_is_not_filtered if {
	count(scope_filters("trino", "imaging", "studies")) == 0
}

test_scope_filters_do_not_depend_on_static_data if {
	filters := trino.rowFilters with input as select_input("alice", [], "delta", "imaging", "studies")
		with trino.user_attrs as scope_user_attrs
		with data.filtered_tables as []
		with data.attribute_filters as {}
	filters == {{"expression": fact_filter("alice", "study_key", "study")}}
}

scope_allowed(user, attrs, schema, table) if {
	trino.allow with input as select_input(user, [], "delta", schema, table)
		with trino.user_attrs as attrs
}

test_metadata_tables_of_scoped_schemas_are_hidden if {
	every table in ["studies$history", "studies$partitions", "studies$files", "series_headers$properties"] {
		not scope_allowed("alice", scope_user_attrs, "imaging", table)
	}
	not scope_allowed("alice", scope_user_attrs, "access", "scope_members$history")
	scope_allowed("alice", scope_user_attrs, "imaging", "studies")
	scope_allowed("alice", scope_user_attrs, "access", "scope_members")
}

test_a_metadata_table_reached_through_a_bypass_still_returns_no_rows if {
	bypass := {"enabled": true, "groups": ["scout-user"], "bypass_hidden_tables": ["true"]}
	scope_allowed("alice", bypass, "imaging", "studies$partitions")
	scope_filters("alice", "imaging", "studies$partitions") == {{"expression": "1=0"}}
	scope_allowed("report_viewer_svc", {}, "imaging", "studies$history")
	scope_filters("report_viewer_svc", "imaging", "studies$history") == {{"expression": "1=0"}}
}
