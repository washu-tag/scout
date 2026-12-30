"""Installs and checks the XNAT data contract.

    python -m xnatlake.contract install   as the database owner: creates the views, grants them to the reader
    python -m xnatlake.contract check     as the reader: the contract is readable and XNAT's tables are not

Connection settings come from XNAT_DB_HOST, XNAT_DB_PORT, XNAT_DB_NAME, XNAT_DB_USER and
XNAT_DB_PASSWORD, or XNAT_DB_IAM_USER in place of the last two for an RDS IAM login
(config.pg_connect_args). The reader role (CONTRACT_READER_ROLE, default scout_reader) must already exist.
"""

import os
import sys

# The package requires Python 3.12.
# nosemgrep: python.lang.compatibility.python37.python37-compatibility-importlib2
from importlib import resources

import psycopg
from psycopg import sql

from .config import pg_connect_args
from .sources.xnat_contract import CONTRACT_VERSION


def install(con: psycopg.Connection, reader: str) -> None:
    views = (
        resources.files("xnatlake").joinpath("contract/xnat_contract.sql").read_text()
    )
    role = sql.Identifier(reader)
    with con.transaction():
        con.execute(views)
        # psycopg quotes the role name as an identifier.
        # nosemgrep: python.sqlalchemy.security.sqlalchemy-execute-raw-query.sqlalchemy-execute-raw-query
        con.execute(sql.SQL("GRANT USAGE ON SCHEMA scout TO {}").format(role))
        # nosemgrep: python.sqlalchemy.security.sqlalchemy-execute-raw-query.sqlalchemy-execute-raw-query
        con.execute(
            sql.SQL("GRANT SELECT ON ALL TABLES IN SCHEMA scout TO {}").format(role)
        )


# XNAT itself grants this table, which tracks its cached searches, to every database role.
XNAT_PUBLIC_TABLES = ["xdat_searches"]


def check(con: psycopg.Connection) -> None:
    version = con.execute("SELECT version FROM scout.contract_version").fetchone()[0]
    if version != CONTRACT_VERSION:
        raise SystemExit(f"contract version {version}, expected {CONTRACT_VERSION}")
    readable = con.execute(
        """SELECT n.nspname || '.' || c.relname
           FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace
           WHERE n.nspname NOT IN ('scout', 'pg_catalog', 'information_schema')
             AND c.relkind IN ('r', 'v', 'm', 'p')
             AND has_schema_privilege(n.oid, 'USAGE') AND has_table_privilege(c.oid, 'SELECT')
             AND NOT (n.nspname = 'public' AND c.relname = ANY(%s))
           ORDER BY 1""",
        (XNAT_PUBLIC_TABLES,),
    ).fetchall()
    if readable:
        names = ", ".join(r[0] for r in readable[:10])
        raise SystemExit(
            f"the reader can read {len(readable)} of XNAT's own tables ({names}); "
            "it should read only the contract"
        )


def main():
    command = sys.argv[1] if len(sys.argv) > 1 else ""
    with psycopg.connect(**pg_connect_args("XNAT_DB")) as con:
        if command == "install":
            install(con, os.environ.get("CONTRACT_READER_ROLE", "scout_reader"))
        elif command == "check":
            check(con)
        else:
            raise SystemExit(__doc__)
    print(f"contract {CONTRACT_VERSION}: {command} ok")


if __name__ == "__main__":
    main()
