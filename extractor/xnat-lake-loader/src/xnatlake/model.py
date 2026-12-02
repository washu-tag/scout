"""What crosses the workflow boundary. Imports nothing heavy, so workflow code can load it."""

from dataclasses import dataclass, field

WORKFLOW = "XnatLakeSyncWorkflow"
MODES = ("bulk", "incremental", "reconcile")


@dataclass
class FeedPlan:
    source: str
    feed: str
    mode: str
    since: str | None = None
    watermark: str | None = None


@dataclass
class Begun:
    acquired: bool
    plans: list[FeedPlan] = field(default_factory=list)


@dataclass
class BatchInput:
    plan: FeedPlan
    after: str | None = None


@dataclass
class Progress:
    """Where a sync is, carried across continue-as-new."""

    started_at: str
    plans: list[FeedPlan]
    index: int = 0
    after: str | None = None
    stats: dict = field(default_factory=dict)


@dataclass
class SyncInput:
    mode: str = "incremental"
    progress: Progress | None = None


@dataclass
class FinishInput:
    mode: str
    status: str
    started_at: str
    stats: dict
