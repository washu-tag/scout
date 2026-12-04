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

test_a_connection_that_names_no_zone_reads_the_default_zone_only if {
	every op in table_operations {
		zone_allows(op, table_resource("default", "reports"), "")
		not zone_allows(op, table_resource("imaging", "studies"), "")
		not zone_allows(op, table_resource("access", "scopes"), "")
	}
}

test_a_research_connection_reads_research_schemas_only if {
	every op in table_operations {
		zone_allows(op, table_resource("imaging", "studies"), "research")
		zone_allows(op, table_resource("access", "scopes"), "research")
		not zone_allows(op, table_resource("default", "reports"), "research")
	}
}

test_naming_the_default_zone_is_the_same_as_naming_none if {
	zone_allows("SelectFromColumns", table_resource("default", "reports"), "clinical")
	not zone_allows("SelectFromColumns", table_resource("imaging", "studies"), "clinical")
}

test_a_schema_nobody_listed_belongs_to_the_default_zone if {
	zone_allows("SelectFromColumns", table_resource("site_extras", "t"), "")
	not zone_allows("SelectFromColumns", table_resource("site_extras", "t"), "research")
}

test_an_unknown_zone_reads_no_zone if {
	every schema in ["default", "imaging", "access"] {
		not zone_allows("SelectFromColumns", table_resource(schema, "t"), "elsewhere")
	}
}

test_schemas_of_another_zone_are_left_out_of_listings if {
	every op in schema_operations {
		zone_allows(op, schema_resource("default"), "")
		not zone_allows(op, schema_resource("imaging"), "")
		zone_allows(op, schema_resource("imaging"), "research")
		not zone_allows(op, schema_resource("default"), "research")
	}
}

test_metadata_schemas_and_catalogs_belong_to_no_zone if {
	every zone in ["", "research"] {
		zone_allows("SelectFromColumns", table_resource("information_schema", "tables"), zone)
		zone_allows("ShowTables", schema_resource("information_schema"), zone)
		zone_allows(
			"SelectFromColumns",
			{"table": {"catalogName": "system", "schemaName": "runtime", "tableName": "queries"}},
			zone,
		)
	}
}
