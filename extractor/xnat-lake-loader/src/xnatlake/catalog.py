"""Registers the lake tables with Hive Metastore, through the write-capable Trino, so the user-facing
Trino can read them."""

from collections.abc import Callable

import trino

from .config import Config
from .sink import DeltaSink
from .state import State
from .tables import TableSpec


def _lit(value: str) -> str:
    return "'" + value.replace("'", "''") + "'"


def register_missing(
    cur, sink: DeltaSink, specs: tuple[TableSpec, ...]
) -> tuple[list[str], set[str]]:
    """Register tables that exist in the lake and aren't registered yet. Returns the ones it registered
    and every one of `specs` that is registered now. Values are written into the statements: Trino
    takes no bound parameters in a CALL.
    """
    done, known = [], set()
    for schema in sorted({s.schema for s in specs}):
        # Schema names are constants in tables.py; DDL takes no bound parameters, so the
        # location is quoted by _lit.
        # nosemgrep: python.sqlalchemy.security.sqlalchemy-execute-raw-query.sqlalchemy-execute-raw-query, python.lang.security.audit.formatted-sql-query.formatted-sql-query
        cur.execute(
            f"CREATE SCHEMA IF NOT EXISTS {schema} WITH (location = {_lit(sink.root + '/' + schema)})"
        )
        cur.fetchall()
        # nosemgrep: python.sqlalchemy.security.sqlalchemy-execute-raw-query.sqlalchemy-execute-raw-query, python.lang.security.audit.formatted-sql-query.formatted-sql-query
        cur.execute(f"SHOW TABLES FROM {schema}")
        registered = {r[0] for r in cur.fetchall()}
        for spec in specs:
            if spec.schema != schema:
                continue
            if spec.table in registered:
                known.add(spec.name)
                continue
            if sink.table(spec) is None:
                continue
            cur.execute(
                f"CALL system.register_table(schema_name => {_lit(spec.schema)}, "
                f"table_name => {_lit(spec.table)}, table_location => {_lit(sink.uri(spec))})"
            )
            cur.fetchall()
            registered.add(spec.table)
            known.add(spec.name)
            done.append(spec.name)
    return done, known


def connect(cfg: Config):
    return trino.dbapi.connect(
        host=cfg.trino_host,
        port=cfg.trino_port,
        user="xnat-lake-loader",
        catalog=cfg.trino_catalog,
    )


def register(
    connect: Callable,
    sink: DeltaSink,
    state: State,
    specs: tuple[TableSpec, ...],
    verify: bool,
) -> list[str]:
    """Register what is missing. Unless `verify`, Trino is asked only when a table isn't recorded as
    registered, so a routine run doesn't depend on it."""
    if not verify and {s.name for s in specs} <= state.registered():
        return []
    con = connect()
    try:
        done, known = register_missing(con.cursor(), sink, specs)
    finally:
        con.close()
    state.set_registered(frozenset(known))
    return done
