"""Where rows are written. Sources never see this module; the loader hands a sink the rows a source
produced.

A sink has two write operations:

- `replace_units`: for each change unit given, the unit's rows become exactly the given rows. Changed
  rows update (only when content_hash differs), new rows insert, and rows of those units missing from
  the batch delete. A unit with no rows was deleted at the source.
- `overwrite`: the table becomes exactly the given rows, for small tables recomputed every cycle.

Neither commits when nothing changed.
"""

import time
from typing import Protocol

import pyarrow as pa
import pyarrow.compute as pc
from deltalake import DeltaTable, write_deltalake

from . import scratch
from .tables import TableSpec

BOOKKEEPING = ("content_hash", "loaded_at")


class Sink(Protocol):
    def read(
        self, spec: TableSpec, units: list[str], columns: list[str] | None = None
    ) -> pa.Table | None: ...

    def units(self, spec: TableSpec) -> pa.Table: ...

    def replace_units(
        self, spec: TableSpec, units: list[str], rows: pa.Table, rewrite: bool = False
    ) -> dict: ...

    def overwrite(self, spec: TableSpec, rows: pa.Table) -> dict: ...


def with_hash(t: pa.Table) -> pa.Table:
    """content_hash over every non-bookkeeping column, independent of column order (ADR 0032's rule)."""
    t = t.drop_columns([c for c in BOOKKEEPING if c in t.column_names])
    cols = sorted(t.column_names)
    con = scratch.connect()
    con.register("t", t)
    expr = (
        "md5(CAST(struct_pack("
        + ", ".join(f'"{c}" := "{c}"' for c in cols)
        + ") AS VARCHAR))"
    )
    out = con.sql(
        f"SELECT *, {expr} AS content_hash, now()::TIMESTAMPTZ AS loaded_at FROM t"
    ).to_arrow_table()
    return out.cast(
        pa.schema(
            [
                (
                    f.with_type(pa.timestamp("us", tz="UTC"))
                    if f.name == "loaded_at"
                    else f
                )
                for f in out.schema
            ]
        )
    )


def _lit(value) -> str:
    return "'" + str(value).replace("'", "''") + "'"


def _all(*parts: str | None) -> str | None:
    return " AND ".join(p for p in parts if p) or None


def _owner_sql(spec: TableSpec, alias: str = "") -> str | None:
    return (
        None
        if spec.owner is None
        else f"{alias}{spec.owner[0]} = {_lit(spec.owner[1])}"
    )


def _units_sql(spec: TableSpec, units: list[str], alias: str = "") -> str:
    return f"{alias}{spec.unit} IN ({', '.join(_lit(u) for u in units)})"


def _without_views(t: pa.DataType) -> pa.DataType:
    """The reader returns view types, which DuckDB and pyarrow's kernels don't all accept."""
    if pa.types.is_string_view(t):
        return pa.string()
    if pa.types.is_binary_view(t):
        return pa.binary()
    if pa.types.is_list(t) or pa.types.is_large_list(t) or pa.types.is_list_view(t):
        return pa.list_(t.value_field.with_type(_without_views(t.value_type)))
    if pa.types.is_struct(t):
        return pa.struct([f.with_type(_without_views(f.type)) for f in t])
    return t


class DeltaSink:
    def __init__(self, root: str, storage_options: dict[str, str] | None = None):
        self.root = str(root).rstrip("/")
        self.storage_options = storage_options

    def uri(self, spec: TableSpec) -> str:
        return f"{self.root}/{spec.name}"

    def table(self, spec: TableSpec) -> DeltaTable | None:
        uri = self.uri(spec)
        if not DeltaTable.is_deltatable(uri, storage_options=self.storage_options):
            return None
        return DeltaTable(uri, storage_options=self.storage_options)

    def _scan(
        self, dt: DeltaTable, spec: TableSpec, columns, where: str | None = None
    ) -> pa.Table:
        t = pa.table(dt.scan(columns=columns, predicate=_all(_owner_sql(spec), where)))
        return t.cast(
            pa.schema([f.with_type(_without_views(f.type)) for f in t.schema])
        )

    def read(
        self, spec: TableSpec, units: list[str], columns: list[str] | None = None
    ) -> pa.Table | None:
        dt = self.table(spec)
        if dt is None:
            return None
        return self._scan(dt, spec, columns, _units_sql(spec, units))

    def units(self, spec: TableSpec) -> pa.Table:
        dt = self.table(spec)
        if dt is None:
            return pa.table({"unit": pa.array([], pa.string())})
        t = self._scan(dt, spec, [spec.unit])
        return pa.table({"unit": pc.unique(t.column(0))})

    def _write(self, spec: TableSpec, rows: pa.Table, **kwargs):
        write_deltalake(
            self.uri(spec), rows, storage_options=self.storage_options, **kwargs
        )

    def _unchanged(self, spec: TableSpec, existing: pa.Table, rows: pa.Table) -> bool:
        if existing.num_rows != rows.num_rows:
            return False
        cols = ", ".join(f'"{c}"' for c in (*spec.keys, "content_hash"))
        con = scratch.connect()
        con.register("a", existing)
        con.register("b", rows)
        return (
            con.sql(
                f"SELECT count(*) FROM (SELECT {cols} FROM b EXCEPT SELECT {cols} FROM a)"
            ).fetchone()[0]
            == 0
        )

    def _merge(self, spec: TableSpec, rows: pa.Table, units: list[str] | None) -> dict:
        """Make the writer's rows for `units` (None: all of its rows) equal `rows`."""
        t0 = time.perf_counter()
        rows = with_hash(rows)
        out = {"table": spec.name, "inserted": 0, "updated": 0, "deleted": 0}
        dt = self.table(spec)
        if dt is None:
            self._write(spec, rows, mode="append")
            out["inserted"] = rows.num_rows
        elif not self._unchanged(
            spec,
            self._scan(
                dt,
                spec,
                [*spec.keys, "content_hash"],
                units and _units_sql(spec, units),
            ),
            rows,
        ):
            on = _all(
                " AND ".join(f"t.{k} = s.{k}" for k in spec.keys),
                _owner_sql(spec, "t."),
            )
            stats = (
                dt.merge(
                    rows, on, source_alias="s", target_alias="t", merge_schema=True
                )
                .when_matched_update_all(predicate="t.content_hash <> s.content_hash")
                .when_not_matched_insert_all()
                .when_not_matched_by_source_delete(
                    predicate=_all(
                        _owner_sql(spec, "t."), units and _units_sql(spec, units, "t.")
                    )
                )
                .execute()
            )
            out.update(
                inserted=stats.get("num_target_rows_inserted", 0),
                updated=stats.get("num_target_rows_updated", 0),
                deleted=stats.get("num_target_rows_deleted", 0),
            )
        out["s"] = round(time.perf_counter() - t0, 3)
        return out

    def replace_units(
        self, spec: TableSpec, units: list[str], rows: pa.Table, rewrite: bool = False
    ) -> dict:
        """`rewrite` skips the comparison with what is stored and rewrites the units' rows, which is
        cheaper when most of them are new (a bulk load). With no units, only makes sure the table exists.
        """
        if not units:
            if self.table(spec) is None:
                self._write(spec, with_hash(rows), mode="append")
            return {"table": spec.name}
        if not rewrite:
            return self._merge(spec, rows, units)
        t0 = time.perf_counter()
        rows = with_hash(rows)
        dt = self.table(spec)
        scope = _all(_owner_sql(spec), _units_sql(spec, units))
        if dt is None:
            self._write(spec, rows, mode="append")
        elif rows.num_rows == 0:
            dt.delete(scope)
        else:
            self._write(
                spec, rows, mode="overwrite", predicate=scope, schema_mode="merge"
            )
        return {
            "table": spec.name,
            "rewritten": rows.num_rows,
            "s": round(time.perf_counter() - t0, 3),
        }

    def overwrite(self, spec: TableSpec, rows: pa.Table) -> dict:
        return self._merge(spec, rows, None)

    def maintain(self, spec: TableSpec, retention_hours: int) -> dict:
        """Compact small files and remove files no version inside the retention window needs."""
        dt = self.table(spec)
        if dt is None:
            return {"table": spec.name}
        t0 = time.perf_counter()
        compacted = dt.optimize.compact()
        removed = dt.vacuum(
            retention_hours=retention_hours,
            dry_run=False,
            enforce_retention_duration=False,
        )
        dt.create_checkpoint()
        dt.cleanup_metadata()
        return {
            "table": spec.name,
            "files_added": compacted.get("numFilesAdded", 0),
            "files_compacted": compacted.get("numFilesRemoved", 0),
            "files_vacuumed": len(removed),
            "s": round(time.perf_counter() - t0, 3),
        }
