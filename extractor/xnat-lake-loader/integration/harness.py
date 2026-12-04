"""Runs the loader in-process and reads what it wrote through Trino."""

from datetime import datetime, timedelta, timezone

import trino

from xnatlake import catalog, tables
from xnatlake.config import Config
from xnatlake.loader import Loader
from xnatlake.sink import DeltaSink
from xnatlake.sources.dicom_files import DicomFileSource
from xnatlake.sources.xnat_contract import XnatContractSource
from xnatlake.state import PostgresState

XNAT_OWNER_DSN = "postgresql://xnat:xnat@db/xnat"
_runs = 0


class _AsTrinoSeesIt:
    """The sink's tables under the locations Trino's local file system knows them by."""

    root = "local:///tables"

    def __init__(self, sink: DeltaSink):
        self.table = sink.table

    def uri(self, spec: tables.TableSpec) -> str:
        return f"{self.root}/{spec.name}"


def _query(host: str, user: str, sql: str, zone: str | None = None) -> list[list]:
    con = trino.dbapi.connect(
        host=host,
        port=8080,
        user=user,
        catalog="delta",
        extra_credential=[("zone", zone)] if zone else None,
    )
    try:
        cur = con.cursor()
        cur.execute(sql)
        return cur.fetchall()
    finally:
        con.close()


def lake(sql: str) -> list[list]:
    """Every row, through the Trino that has no access control."""
    return _query("trino-rw", "xnat-lake-loader", sql)


def as_user(user: str, sql: str, zone: str | None = "research") -> list[list]:
    """What the user may read on a connection in `zone`, through the Trino that asks OPA."""
    return _query("trino", user, sql, zone)


def _no_trino():
    raise ConnectionRefusedError("the write-capable Trino is down")


def sync(mode: str, trino_up: bool = True) -> list[dict]:
    """One run: the steps in XnatLakeSyncWorkflow's order, wired as Activities._loader wires them.
    Returns the result of every table write."""
    global _runs
    _runs += 1
    cfg = Config()
    sink = DeltaSink(cfg.lake_root)
    state = PostgresState(cfg.state_dsn)
    state.ensure_schema()
    holder, started = f"integration-{_runs}-{mode}", datetime.now(timezone.utc)
    assert state.acquire(holder, 600)
    xnat = XnatContractSource(
        cfg.xnat_dsn, cfg.auth_method or None, cfg.auth_provider or None
    )
    try:
        loader = Loader(
            [xnat, DicomFileSource(sink, xnat.sessions_feed(), cfg.parse_workers)],
            sink,
            state,
            cfg.batch_units,
            timedelta(minutes=cfg.overlap_minutes),
        )
        plans = loader.plan(mode)
        writes = loader.snapshots()
        for plan in plans:
            after = None
            while True:
                batch = loader.load_batch(plan, after)
                writes += batch["tables"]
                after = batch["last"]
                if after is None:
                    break
            if plan.mode != "incremental":
                writes += loader.prune(plan)["tables"]
            loader.commit(plan)
    finally:
        xnat.close()
    if mode == "reconcile":
        for spec in tables.ALL:
            sink.maintain(spec, cfg.vacuum_retention_hours)
    try:
        catalog.register(
            (lambda: catalog.connect(cfg)) if trino_up else _no_trino,
            _AsTrinoSeesIt(sink),
            state,
            tables.ALL,
            verify=mode != "incremental",
        )
    except Exception:
        state.record_run(holder, mode, "failed", started.isoformat(), {})
        state.release(holder)
        raise
    state.record_run(holder, mode, "completed", started.isoformat(), {"writes": writes})
    state.release(holder)
    return writes


def rows_written(writes: list[dict]) -> dict[str, int]:
    """Rows inserted, updated, deleted or rewritten per table, leaving out tables with none."""
    out: dict[str, int] = {}
    for w in writes:
        n = sum(w.get(k, 0) for k in ("inserted", "updated", "deleted", "rewritten"))
        if n:
            out[w["table"]] = out.get(w["table"], 0) + n
    return out


def versions() -> dict[str, int]:
    """Each table's Delta version: a write of any kind moves it."""
    sink = DeltaSink(Config().lake_root)
    return {spec.name: sink.table(spec).version() for spec in tables.ALL}
