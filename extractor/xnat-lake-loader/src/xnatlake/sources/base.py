"""What a source implements. The loader does the rest: watermarks, batching, merging, deletes and
reconciliation are the same for every source.

A source has one or more feeds. A feed is a set of tables that change together, keyed by a change unit
(an XNAT session, an XNAT subject). For a list of units, `extract` returns every row of every table for
those units; a unit with no rows was deleted. A source may also have snapshot tables that are small
enough to recompute whole every cycle (access grants).
"""

from dataclasses import dataclass
from typing import Callable, Protocol

import pyarrow as pa

from ..tables import TableSpec


@dataclass
class Feed:
    name: str
    tables: list[TableSpec]
    # Up to `limit` units after the cursor `after`, in the source's own order. With `since`, only units
    # changed after it, including deleted ones; without, every unit that exists.
    changed_units: Callable[[str | None, str | None, int], list[str]]
    # Rows per table name for the units. Called with no units, returns empty tables with the right columns.
    extract: Callable[[list[str]], dict[str, pa.Table]]
    # The newest change time in the feed (after `since`, when given), in the clock the source stamps with.
    watermark: Callable[[str | None], str | None]
    # Every unit that exists, as one column named `unit`.
    all_units: Callable[[], pa.Table]


class Source(Protocol):
    name: str

    def feeds(self) -> list[Feed]: ...

    def snapshots(self) -> dict[TableSpec, Callable[[], pa.Table]]: ...

    def close(self) -> None: ...
