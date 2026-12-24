"""The steps of a sync, the same for every source and sink. Each step is independent and safe to
repeat, so Temporal runs one per activity.

Modes:
- incremental: units changed since the feed's watermark, less `overlap`. XNAT stamps a change when it is
  saved, not when it commits, so the overlap re-reads late commits; unchanged rows aren't rewritten.
  The overlap stops being re-read once the watermark has stood for that long.
- reconcile: every unit, compared with what is stored, then units the source no longer has are removed.
  Anything it inserts, updates or deletes is something the incremental path missed.
- bulk: every unit, rewritten without comparing.

The watermark is the newest change time the feed held before extraction started, taken from the
source's own stamps so it shares their clock. It is saved only after the feed's last batch.
"""

from datetime import datetime, timedelta


from . import scratch
from .model import FeedPlan
from .sink import Sink
from .sources.base import Feed, Source
from .state import State


def _minus(ts: str, delta: timedelta) -> str:
    return (datetime.fromisoformat(ts) - delta).isoformat(sep=" ")


class Loader:
    def __init__(
        self,
        sources: list[Source],
        sink: Sink,
        state: State,
        batch_units: int = 5000,
        overlap: timedelta = timedelta(minutes=10),
    ):
        self.sources = {s.name: s for s in sources}
        self.sink, self.state = sink, state
        self.batch_units, self.overlap = batch_units, overlap

    def _feed(self, source: str, feed: str) -> Feed:
        return next(f for f in self.sources[source].feeds() if f.name == feed)

    def plan(self, mode: str) -> list[FeedPlan]:
        plans = []
        for source in self.sources.values():
            for feed in source.feeds():
                key = f"{source.name}/{feed.name}"
                stored = self.state.get(key)
                # A feed that has never loaded has nothing to compare with.
                feed_mode = "bulk" if stored is None and mode == "incremental" else mode
                since = None
                if feed_mode == "incremental":
                    # Once the watermark has stood for the whole overlap, every change stamped
                    # before it has committed and been read, so nothing is re-read.
                    settled = self.state.settled(key, self.overlap.total_seconds())
                    since = stored if settled else _minus(stored, self.overlap)
                plans.append(
                    FeedPlan(
                        source.name,
                        feed.name,
                        feed_mode,
                        since,
                        feed.watermark(since) or stored,
                    )
                )
        return plans

    def load_batch(self, plan: FeedPlan, after: str | None) -> dict:
        """Load the next batch of units after the cursor. `last` is the next cursor, None when done."""
        feed = self._feed(plan.source, plan.feed)
        units = feed.changed_units(plan.since, after, self.batch_units)
        out = {
            "feed": plan.feed,
            "units": len(units),
            "last": units[-1] if len(units) == self.batch_units else None,
            "tables": [],
        }
        if not units and (plan.mode == "incremental" or after is not None):
            return out
        rows = feed.extract(units)
        for spec in feed.tables:
            out["tables"].append(
                self.sink.replace_units(
                    spec, units, rows[spec.name], rewrite=plan.mode == "bulk"
                )
            )
        return out

    def prune(self, plan: FeedPlan) -> dict:
        """Remove units the source no longer has. Runs while no other sync is writing."""
        feed = self._feed(plan.source, plan.feed)
        con = scratch.connect()
        con.register("source_units", feed.all_units())
        out = {"feed": plan.feed, "tables": []}
        empty = None
        for spec in feed.tables:
            con.register("stored_units", self.sink.units(spec))
            gone = [
                r[0]
                for r in con.sql(
                    "SELECT unit FROM stored_units EXCEPT SELECT unit FROM source_units"
                ).fetchall()
            ]
            if gone and empty is None:
                empty = feed.extract([])
            for i in range(0, len(gone), self.batch_units):
                out["tables"].append(
                    self.sink.replace_units(
                        spec, gone[i : i + self.batch_units], empty[spec.name]
                    )
                )
        return out

    def commit(self, plan: FeedPlan) -> None:
        if plan.watermark is not None:
            self.state.set(f"{plan.source}/{plan.feed}", plan.watermark)

    def snapshots(self) -> list[dict]:
        out = []
        for source in self.sources.values():
            for spec, fn in source.snapshots().items():
                out.append(self.sink.overwrite(spec, fn()))
        return out
