"""One activity per sync step. Each builds what it needs and closes it, so a step can run on any
worker, and extends the lease so a run that has stopped can't block the next one for long.
"""

import contextvars
import threading
from contextlib import contextmanager
from datetime import timedelta

from temporalio import activity
from temporalio.exceptions import ApplicationError

from . import catalog, tables
from .config import Config
from .loader import Loader
from .model import BatchInput, Begun, FeedPlan, FinishInput
from .sink import DeltaSink
from .sources.dicom_files import DicomFileSource
from .sources.xnat_contract import XnatContractSource
from .state import PostgresState

LEASE_SECONDS = 1800
HEARTBEAT_SECONDS = 20


@contextmanager
def _heartbeating():
    stop = threading.Event()
    ctx = contextvars.copy_context()

    def beat():
        while not stop.wait(HEARTBEAT_SECONDS):
            ctx.run(activity.heartbeat)

    thread = threading.Thread(target=beat, daemon=True)
    thread.start()
    try:
        yield
    finally:
        stop.set()
        thread.join()


class Activities:
    def __init__(self, cfg: Config):
        self.cfg = cfg
        self.state = PostgresState(cfg.state_connect_args)
        self.sink = DeltaSink(cfg.lake_root)

    @contextmanager
    def _loader(self):
        """The lease is checked first: a step whose run lost it must not write."""
        if not self.state.acquire(activity.info().workflow_id, LEASE_SECONDS):
            raise ApplicationError(
                "another sync holds the lease", type="LeaseLost", non_retryable=True
            )
        cfg = self.cfg
        xnat = XnatContractSource(
            cfg.xnat_dsn, cfg.auth_method or None, cfg.auth_provider or None
        )
        sources = [
            xnat,
            DicomFileSource(self.sink, xnat.sessions_feed(), cfg.parse_workers),
        ]
        try:
            with _heartbeating():
                yield Loader(
                    sources,
                    self.sink,
                    self.state,
                    cfg.batch_units,
                    timedelta(minutes=cfg.overlap_minutes),
                )
        finally:
            xnat.close()

    @activity.defn
    def begin(self, mode: str) -> Begun:
        holder = activity.info().workflow_id
        if not self.state.acquire(holder, LEASE_SECONDS):
            if mode == "incremental":
                return Begun(acquired=False)
            raise ApplicationError(
                "waiting for the running sync to finish", type="LeaseHeld"
            )
        try:
            with self._loader() as loader:
                return Begun(True, loader.plan(mode))
        except Exception:
            self.state.release(holder)
            raise

    @activity.defn
    def snapshots(self) -> list[dict]:
        with self._loader() as loader:
            return loader.snapshots()

    @activity.defn
    def load_batch(self, batch: BatchInput) -> dict:
        with self._loader() as loader:
            return loader.load_batch(batch.plan, batch.after)

    @activity.defn
    def prune(self, plan: FeedPlan) -> dict:
        with self._loader() as loader:
            return loader.prune(plan)

    @activity.defn
    def commit(self, plan: FeedPlan) -> None:
        with self._loader() as loader:
            loader.commit(plan)

    @activity.defn
    def maintain(self) -> list[dict]:
        with _heartbeating():
            return [
                self.sink.maintain(spec, self.cfg.vacuum_retention_hours)
                for spec in tables.ALL
            ]

    @activity.defn
    def register(self, mode: str) -> list[str]:
        if not self.cfg.trino_host:
            return []
        return catalog.register(
            lambda: catalog.connect(self.cfg),
            self.sink,
            self.state,
            tables.ALL,
            verify=mode != "incremental",
        )

    @activity.defn
    def finish(self, done: FinishInput) -> None:
        holder = activity.info().workflow_id
        self.state.record_run(
            holder, done.mode, done.status, done.started_at, done.stats
        )
        self.state.release(holder)

    def all(self):
        return [
            self.begin,
            self.snapshots,
            self.load_batch,
            self.prune,
            self.commit,
            self.maintain,
            self.register,
            self.finish,
        ]
