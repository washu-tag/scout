package trino_test

import data.trino
import rego.v1

# Tests for the zone rules in main.rego.

zone_user_attrs := {"enabled": true, "groups": ["scout-user"]}

in_zone(inp, zone) := json.patch(inp, [{"op": "add", "path": "/context/identity/extraCredentials", "value": {"zone": zone}}])

unmarked(operation, resource) := {
	"context": {"identity": {"user": "alice", "groups": []}},
	"action": {"operation": operation, "resource": resource},
}

zone_input(operation, resource, "") := unmarked(operation, resource)

zone_input(operation, resource, zone) := in_zone(unmarked(operation, resource), zone) if zone != ""

table_resource(schema, table) := {"table": {"catalogName": "delta", "schemaName": schema, "tableName": table}}

schema_resource(schema) := {"schema": {"catalogName": "delta", "schemaName": schema}}

zone_allows(operation, resource, zone) if {
	trino.allow with input as zone_input(operation, resource, zone)
		with trino.user_attrs as zone_user_attrs
}

table_operations := ["SelectFromColumns", "ShowColumns", "FilterTables", "FilterColumns"]

schema_operations := ["ShowTables", "FilterSchemas"]

test_a_connection_that_names_no_zone_reads_research_only if {
	every zone in ["", "research"] {
		every op in table_operations {
			zone_allows(op, table_resource("research", "studies"), zone)
			zone_allows(op, table_resource("access", "scopes"), zone)
			not zone_allows(op, table_resource("default", "reports"), zone)
		}
	}
}

test_a_clinical_connection_reads_clinical_schemas_only if {
	every op in table_operations {
		zone_allows(op, table_resource("default", "reports"), "clinical")
		not zone_allows(op, table_resource("research", "studies"), "clinical")
		not zone_allows(op, table_resource("access", "scopes"), "clinical")
	}
}

test_a_schema_nobody_listed_is_clinical if {
	zone_allows("SelectFromColumns", table_resource("site_extras", "t"), "clinical")
	not zone_allows("SelectFromColumns", table_resource("site_extras", "t"), "")
}

test_a_views_owner_reads_the_views_tables_in_any_zone if {
	every zone in ["", "research", "clinical"] {
		trino.allow with input as json.patch(
			zone_input("SelectFromColumns", table_resource("default", "reports"), zone),
			[{"op": "replace", "path": "/context/identity/user", "value": "trino"}],
		)
			with data.view_owner_principals as ["trino"]
	}
}

test_report_viewer_reads_commit_history_in_any_zone if {
	every schema in ["default", "research"] {
		trino.allow with input as json.patch(
			unmarked("SelectFromColumns", table_resource(schema, "t$history")),
			[{"op": "replace", "path": "/context/identity/user", "value": "service-account-report_viewer_svc"}],
		)
		not zone_allows("SelectFromColumns", table_resource(schema, "t$history"), "elsewhere")
	}
}

test_an_unknown_zone_reads_no_zone if {
	every schema in ["default", "research", "access"] {
		not zone_allows("SelectFromColumns", table_resource(schema, "t"), "elsewhere")
	}
}

test_schemas_of_another_zone_are_left_out_of_listings if {
	every op in schema_operations {
		zone_allows(op, schema_resource("default"), "clinical")
		not zone_allows(op, schema_resource("research"), "clinical")
		zone_allows(op, schema_resource("research"), "")
		not zone_allows(op, schema_resource("default"), "")
	}
}

test_metadata_schemas_and_catalogs_belong_to_no_zone if {
	every zone in ["", "clinical"] {
		zone_allows("SelectFromColumns", table_resource("information_schema", "tables"), zone)
		zone_allows("ShowTables", schema_resource("information_schema"), zone)
		zone_allows(
			"SelectFromColumns",
			{"table": {"catalogName": "system", "schemaName": "runtime", "tableName": "queries"}},
			zone,
		)
	}
}
