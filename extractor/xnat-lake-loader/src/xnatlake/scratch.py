"""DuckDB connections for in-process SQL over Arrow tables. Anything that doesn't fit in memory spills
to the temp directory, which is writable when the rest of the filesystem is not."""

import os
import tempfile

import duckdb


def connect() -> duckdb.DuckDBPyConnection:
    return duckdb.connect(
        config={
            "temp_directory": os.path.join(tempfile.gettempdir(), "xnatlake-duckdb")
        }
    )
