"""Registers the lake tables with Hive Metastore, through the write-capable Trino, so the user-facing
Trino can read them."""

import trino

from .config import Config
from .sink import DeltaSink
from .tables import TableSpec


def register(cfg: Config, sink: DeltaSink, specs: tuple[TableSpec, ...]) -> list[str]:
    """Register tables that exist in the lake and aren't registered yet. Returns the ones it registered."""
    con = trino.dbapi.connect(
        host=cfg.trino_host,
        port=cfg.trino_port,
        user="xnat-lake-loader",
        catalog=cfg.trino_catalog,
    )
    cur = con.cursor()
    done = []
    try:
        for schema in sorted({s.schema for s in specs}):
            cur.execute(
                f"CREATE SCHEMA IF NOT EXISTS {schema} WITH (location = '{sink.root}/{schema}')"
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
                    "CALL system.register_table(schema_name => ?, table_name => ?, table_location => ?)",
                    (spec.schema, spec.table, sink.uri(spec)),
                )
                cur.fetchall()
                done.append(spec.name)
    finally:
        con.close()
    return done
