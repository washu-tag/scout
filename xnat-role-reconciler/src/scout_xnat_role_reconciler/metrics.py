"""Prometheus exposition.

Counters and histograms are updated as events happen. State gauges are
rendered from the worker's latest `Snapshot` at scrape time, so a state that
clears disappears from the scrape instead of lingering as a stale series.
"""

from collections.abc import Callable, Iterator
from dataclasses import dataclass, field

from prometheus_client import CollectorRegistry, Counter, Histogram, generate_latest
from prometheus_client.core import GaugeMetricFamily, Metric

from .model import Action

PREFIX = "scout_xnat_role_reconciler"
SERVICES = ("xnat", "keycloak")
CALLS = {
    "xnat": (
        "signin",
        "holders",
        "logins",
        "account_roles",
        "auth_links",
        "site_setting",
        "roles",
        "grant",
        "remove",
    ),
    "keycloak": ("token", "groups", "members", "user", "user_groups"),
}
# A write whose answer was lost: XNAT may or may not have applied it.
OUTCOME_UNKNOWN = "outcome_unknown"
FAILURE_REASONS = (
    "not_confirmed",
    "confirm_read_failed",
    "xnat_refused",
    "keycloak_failed",
    "bad_response",
    "protected_unreadable",
    OUTCOME_UNKNOWN,
)
READS = ("holders", "logins", "links", "settings", "roles")


@dataclass(frozen=True)
class Snapshot:
    last_check_success: float | None = None
    oldest_due_removal_age: dict[str, float] = field(default_factory=dict)
    planned: dict[tuple[str, str], int] = field(default_factory=dict)
    mapping_dry_run: dict[str, bool] = field(default_factory=dict)
    skipped: tuple[tuple[str, str, str], ...] = ()
    pending: dict[tuple[str, str], int] = field(default_factory=dict)
    counted: dict[str, int] = field(default_factory=dict)
    managed: dict[str, int] = field(default_factory=dict)
    local_holders: tuple[tuple[str, str], ...] = ()
    unreadable: int = 0
    full_read_complete: dict[str, float] = field(default_factory=dict)
    backoff: dict[str, bool] = field(default_factory=dict)
    credentials_rejected: dict[str, bool] = field(default_factory=dict)


class SnapshotCollector:
    def __init__(self, source: Callable[[], Snapshot]) -> None:
        self.source = source

    def collect(self) -> Iterator[Metric]:
        s = self.source()
        yield _gauge("up", "1 while the process runs.", [], [((), 1)])
        if s.last_check_success is not None:
            yield _gauge(
                "last_check_success_timestamp_seconds",
                "Time of the last Keycloak check that completed.",
                [],
                [((), s.last_check_success)],
            )
        yield _gauge(
            "oldest_due_removal_age_seconds",
            "Age of the oldest removal that is due and not yet confirmed.",
            ["role"],
            [((r,), v) for r, v in s.oldest_due_removal_age.items()],
        )
        yield _gauge(
            "planned_changes",
            "Changes that dry-run keeps from being applied.",
            ["action", "role"],
            [(k, v) for k, v in s.planned.items()],
        )
        yield _gauge(
            "mapping_dry_run",
            "1 while the mapping is in dry-run.",
            ["role"],
            [((r,), int(v)) for r, v in s.mapping_dry_run.items()],
        )
        yield _gauge(
            "skipped_mappings",
            "1 for each mapping the last Keycloak check skipped.",
            ["role", "group", "reason"],
            [(k, 1) for k in s.skipped],
        )
        yield _gauge(
            "pending_users",
            "Counted members whom no Keycloak auth link names.",
            ["role", "reason"],
            [(k, v) for k, v in s.pending.items()],
        )
        yield _gauge(
            "counted_members",
            "Counted members of the mapping.",
            ["role"],
            [((r,), v) for r, v in s.counted.items()],
        )
        yield _gauge(
            "managed_holders",
            "Managed accounts that hold the XNAT site role.",
            ["role"],
            [((r,), v) for r, v in s.managed.items()],
        )
        yield _gauge(
            "local_holders",
            "1 for each local account that holds a mapped XNAT site role.",
            ["role", "login"],
            [(k, 1) for k in s.local_holders],
        )
        yield _gauge(
            "unreadable_accounts",
            "Logins whose auth links XNAT cannot return.",
            [],
            [((), s.unreadable)],
        )
        yield _gauge(
            "full_read_complete_timestamp_seconds",
            "Time the last start-up fill or daily refresh completed.",
            ["kind"],
            [((k,), v) for k, v in s.full_read_complete.items()],
        )
        yield _gauge(
            "backoff",
            "1 while the back-off or the credentials stop is active.",
            ["service"],
            [((svc,), int(s.backoff.get(svc, False))) for svc in SERVICES],
        )
        yield _gauge(
            "credentials_rejected",
            "1 from a refusal of the reconciler's credentials until the next success.",
            ["service"],
            [((svc,), int(s.credentials_rejected.get(svc, False))) for svc in SERVICES],
        )


def _gauge(
    name: str, help_text: str, labels: list[str], rows: list[tuple[tuple, float]]
) -> GaugeMetricFamily:
    family = GaugeMetricFamily(f"{PREFIX}_{name}", help_text, labels=labels)
    for label_values, value in rows:
        family.add_metric(list(label_values), value)
    return family


class Metrics:
    def __init__(self, roles: list[str]) -> None:
        self.registry = CollectorRegistry()
        self.snapshot = Snapshot()
        self.changes = Counter(
            f"{PREFIX}_changes",
            "Changes applied and confirmed.",
            ["action", "role"],
            registry=self.registry,
        )
        self.change_failures = Counter(
            f"{PREFIX}_change_failures",
            "Changes XNAT refused, a read did not confirm, or whose answer was lost.",
            ["action", "role", "reason"],
            registry=self.registry,
        )
        self.read_failures = Counter(
            f"{PREFIX}_read_failures",
            "Failed XNAT reads: holder lists, login lists, auth links, site settings, role list.",
            ["call"],
            registry=self.registry,
        )
        self.auth_failures = Counter(
            f"{PREFIX}_auth_failures",
            "Sign-in or token refusals.",
            ["service", "status"],
            registry=self.registry,
        )
        self.step_errors = Counter(
            f"{PREFIX}_step_errors",
            "Unexpected errors in the worker loop.",
            registry=self.registry,
        )
        self.request_duration = Histogram(
            f"{PREFIX}_request_duration_seconds",
            "Requests to XNAT and Keycloak.",
            ["service", "call"],
            registry=self.registry,
        )
        self.check_duration = Histogram(
            f"{PREFIX}_check_duration_seconds",
            "Duration of each Keycloak check.",
            registry=self.registry,
        )
        for call in READS:
            self.read_failures.labels(call)
        for role in roles:
            for action in Action:
                self.changes.labels(action.value, role)
                for reason in FAILURE_REASONS:
                    self.change_failures.labels(action.value, role, reason)
        for service, calls in CALLS.items():
            for call in calls:
                self.request_duration.labels(service, call)
        self.registry.register(SnapshotCollector(lambda: self.snapshot))

    def observe_request(self, service: str, call: str, seconds: float) -> None:
        self.request_duration.labels(service, call).observe(seconds)

    def render(self) -> bytes:
        return generate_latest(self.registry)
