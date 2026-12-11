import pyarrow as pa
import pytest

from xnatlake import catalog, tables
from xnatlake.state import MemoryState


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

    done, known = catalog.register_missing(cur, sink, tables.ALL)

    assert done == ["access/scopes"]
    assert known == {"access/scopes", "access/scope_members"}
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
    assert catalog.register_missing(cur, sink, tables.ALL) == ([], {"access/scopes"})
    assert calls(cur) == []


class FakeTrino:
    """Counts connections. `down` makes connecting fail."""

    def __init__(self, registered=None):
        self.cur, self.connections, self.down = FakeCursor(registered or {}), 0, False

    def connect(self):
        if self.down:
            raise ConnectionRefusedError
        self.connections += 1
        return self

    def cursor(self):
        return self.cur

    def close(self):
        pass


SPECS = (tables.SCOPES, tables.SCOPE_MEMBERS)


def _write_both(sink):
    sink.overwrite(tables.SCOPES, pa.table({"scope_id": ["P1"]}))
    sink.overwrite(
        tables.SCOPE_MEMBERS,
        pa.table({"scope_id": ["P1"], "username": ["u"], "data_type": ["t"]}),
    )


def test_a_routine_run_does_not_ask_trino_once_every_table_is_registered(sink):
    _write_both(sink)
    trino, state = FakeTrino(), MemoryState()

    first = catalog.register(trino.connect, sink, state, SPECS, verify=False)
    trino.down = True
    second = catalog.register(trino.connect, sink, state, SPECS, verify=False)

    assert first == ["access/scopes", "access/scope_members"]
    assert second == []
    assert trino.connections == 1


def test_a_table_that_does_not_exist_yet_keeps_runs_asking_until_it_is_registered(
    sink,
):
    sink.overwrite(tables.SCOPES, pa.table({"scope_id": ["P1"]}))
    trino, state = FakeTrino(), MemoryState()

    assert catalog.register(trino.connect, sink, state, SPECS, verify=False) == [
        "access/scopes"
    ]
    _write_both(sink)
    trino.cur.registered = {"access": ["scopes"]}
    assert catalog.register(trino.connect, sink, state, SPECS, verify=False) == [
        "access/scope_members"
    ]
    assert trino.connections == 2


def test_a_registration_that_failed_is_tried_again_by_the_next_run(sink):
    _write_both(sink)
    trino, state = FakeTrino(), MemoryState()
    trino.down = True
    with pytest.raises(ConnectionRefusedError):
        catalog.register(trino.connect, sink, state, SPECS, verify=False)

    trino.down = False
    assert len(catalog.register(trino.connect, sink, state, SPECS, verify=False)) == 2


def test_verifying_asks_trino_and_registers_again_what_it_has_lost(sink):
    _write_both(sink)
    trino, state = FakeTrino(), MemoryState()
    catalog.register(trino.connect, sink, state, SPECS, verify=False)

    trino.cur.registered = {"access": ["scopes"]}
    done = catalog.register(trino.connect, sink, state, SPECS, verify=True)

    assert done == ["access/scope_members"]
    assert trino.connections == 2
