import pyarrow as pa

from xnatlake import catalog, tables


class FakeCursor:
    """Records statements. Like Trino, takes no parameters."""

    def __init__(self, registered):
        self.registered, self.statements, self.rows = registered, [], []

    def execute(self, sql):
        self.statements.append(sql)
        self.rows = []
        if sql.startswith("SHOW TABLES FROM "):
            self.rows = [[t] for t in self.registered.get(sql.split()[-1], [])]

    def fetchall(self):
        return self.rows


def calls(cur):
    return [s for s in cur.statements if s.startswith("CALL")]


def test_registers_the_tables_that_exist_and_are_not_registered_yet(sink):
    rows = pa.table({"scope_id": ["P1"], "name": ["one"]})
    sink.overwrite(tables.SCOPES, rows)
    sink.overwrite(
        tables.SCOPE_MEMBERS,
        pa.table({"scope_id": ["P1"], "username": ["u"], "data_type": ["t"]}),
    )
    cur = FakeCursor({"access": ["scope_members"]})

    done = catalog.register_missing(cur, sink, tables.ALL)

    assert done == ["access/scopes"]
    assert (
        cur.statements[0]
        == f"CREATE SCHEMA IF NOT EXISTS access WITH (location = '{sink.root}/access')"
    )
    assert calls(cur) == [
        "CALL system.register_table(schema_name => 'access', table_name => 'scopes', "
        f"table_location => '{sink.root}/access/scopes')"
    ]


def test_a_table_shared_by_two_writers_is_registered_once(sink):
    rows = pa.table(
        {"scope_id": ["P1"], "item_kind": ["study"], "item_key": ["xnat:E1"]}
    )
    sink.replace_units(tables.SESSION_SHARES, ["xnat:E1"], rows)
    cur = FakeCursor({})

    catalog.register_missing(cur, sink, (tables.SESSION_SHARES, tables.SUBJECT_SHARES))

    assert len(calls(cur)) == 1


def test_nothing_is_registered_when_everything_already_is(sink):
    sink.overwrite(tables.SCOPES, pa.table({"scope_id": ["P1"]}))
    cur = FakeCursor({"access": ["scopes"]})
    assert catalog.register_missing(cur, sink, tables.ALL) == []
    assert calls(cur) == []
