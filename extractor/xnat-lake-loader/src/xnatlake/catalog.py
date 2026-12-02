"""Registers the lake tables with Hive Metastore, through the write-capable Trino, so the user-facing
Trino can read them."""

import trino

from .config import Config
from .sink import DeltaSink
from .tables import TableSpec


def _lit(value: str) -> str:
    return "'" + value.replace("'", "''") + "'"


def register_missing(cur, sink: DeltaSink, specs: tuple[TableSpec, ...]) -> list[str]:
    """Register tables that exist in the lake and aren't registered yet. Returns the ones it registered.
    Values are written into the statements: Trino takes no bound parameters in a CALL.
    """
    done = []
    for schema in sorted({s.schema for s in specs}):
        cur.execute(
            f"CREATE SCHEMA IF NOT EXISTS {schema} WITH (location = {_lit(sink.root + '/' + schema)})"
        )
        cur.fetchall()
        cur.execute(f"SHOW TABLES FROM {schema}")
        registered = {r[0] for r in cur.fetchall()}
        for spec in specs:
            if (
                spec.schema != schema
                or spec.table in registered
                or sink.table(spec) is None
            ):
                continue
            cur.execute(
                f"CALL system.register_table(schema_name => {_lit(spec.schema)}, "
                f"table_name => {_lit(spec.table)}, table_location => {_lit(sink.uri(spec))})"
            )
            cur.fetchall()
            registered.add(spec.table)
            done.append(spec.name)
    return done


def register(cfg: Config, sink: DeltaSink, specs: tuple[TableSpec, ...]) -> list[str]:
    con = trino.dbapi.connect(
        host=cfg.trino_host,
        port=cfg.trino_port,
        user="xnat-lake-loader",
        catalog=cfg.trino_catalog,
    )
    try:
        return register_missing(con.cursor(), sink, specs)
    finally:
        con.close()
