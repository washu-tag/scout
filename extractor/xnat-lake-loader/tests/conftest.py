import pyarrow as pa
import pytest

from xnatlake.sink import DeltaSink
from xnatlake.sources.base import Feed
from xnatlake.tables import TableSpec

ITEMS = TableSpec("t/items", ("item_key",), "unit")


class FakeSource:
    """Units held in memory: {unit: {"changed": timestamp, "items": {item_key: value}}}."""

    name = "fake"

    def __init__(self):
        self.units: dict[str, dict] = {}
        self.deleted: dict[str, str] = {}
        self.extracted: list[list[str]] = []

    def put(self, unit: str, changed: str, **items):
        self.units[unit] = {"changed": changed, "items": items}

    def delete(self, unit: str, changed: str):
        del self.units[unit]
        self.deleted[unit] = changed

    def _changes(self) -> dict[str, str]:
        return {**self.deleted, **{u: v["changed"] for u, v in self.units.items()}}

    def _changed_units(self, since, after, limit):
        pool = (
            self.units
            if since is None
            else {u for u, c in self._changes().items() if c > since}
        )
        return sorted(u for u in pool if after is None or u > after)[:limit]

    def _extract(self, units):
        self.extracted.append(list(units))
        rows = [
            (u, k, v)
            for u in units
            if u in self.units
            for k, v in self.units[u]["items"].items()
        ]
        return {
            ITEMS.name: pa.table(
                {
                    "unit": pa.array([r[0] for r in rows], pa.string()),
                    "item_key": pa.array([r[1] for r in rows], pa.string()),
                    "value": pa.array([r[2] for r in rows], pa.string()),
                }
            )
        }

    def _watermark(self, since):
        return max(
            (c for c in self._changes().values() if since is None or c > since),
            default=None,
        )

    def feeds(self):
        return [
            Feed(
                "items",
                [ITEMS],
                self._changed_units,
                self._extract,
                self._watermark,
                lambda: pa.table({"unit": pa.array(sorted(self.units), pa.string())}),
            )
        ]

    def snapshots(self):
        return {}

    def close(self):
        pass


@pytest.fixture
def sink(tmp_path):
    return DeltaSink(str(tmp_path / "lake"))


def stored(sink, spec, *columns):
    """The table's rows as sorted tuples of the given columns."""
    dt = sink.table(spec)
    if dt is None:
        return None
    t = pa.table(dt.scan(columns=list(columns)))
    return sorted(zip(*(t.column(c).to_pylist() for c in columns)))


def version(sink, spec):
    return sink.table(spec).version()
