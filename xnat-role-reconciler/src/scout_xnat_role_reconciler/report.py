"""State log lines: written when a state begins or its value changes."""

import logging
from dataclasses import dataclass, field

from .executor import ChangeResult
from .logfmt import event
from .metrics import OUTCOME_UNKNOWN, Metrics
from .model import (
    APPROVAL_GROUPS,
    Action,
    Change,
    CheckResult,
    MappingPlan,
    Outcome,
    SkipReason,
)


@dataclass
class States:
    """Keys are `(kind, scope, ...)`; `retain` forgets the keys of one kind and
    scope that are no longer active, so a state that returns is logged again."""

    current: dict[tuple, object] = field(default_factory=dict)

    def report(
        self,
        key: tuple,
        value: object,
        level: int,
        name: str,
        repeat_level: int | None = None,
        **fields: object,
    ) -> None:
        """`repeat_level`, when given, logs an unchanged state again at that level."""
        if key not in self.current or self.current[key] != value:
            self.current[key] = value
            event(level, name, **fields)
        elif repeat_level is not None:
            event(repeat_level, name, **fields)

    def retain(self, kind: str, active: set[tuple], scope: str | None = None) -> None:
        for key in list(self.current):
            if (
                key[0] == kind
                and (scope is None or key[1] == scope)
                and key not in active
            ):
                del self.current[key]

    def report_each(
        self, kind: str, values: set[str], level: int, name: str, field_name: str
    ) -> None:
        active = {(kind, value) for value in values}
        for key in sorted(active):
            self.report(key, True, level, name, **{field_name: key[1]})
        self.retain(kind, active)


def change_event(action: Action) -> str:
    return "role_granted" if action is Action.GRANT else "role_removed"


def report_change(
    metrics: Metrics, states: States, change: Change, result: ChangeResult
) -> None:
    """Count and log the outcome of one change. A failure that repeats for the
    same change is logged at ERROR once, then at DEBUG."""
    key = ("change_failed", change.login, change.role, change.action.value)
    if result.outcome is Outcome.APPLIED:
        states.current.pop(key, None)
        metrics.changes.labels(change.action.value, change.role).inc()
        event(
            logging.INFO,
            change_event(change.action),
            login=change.login,
            keycloak_user=",".join(sorted(result.keycloak_users)),
            role=change.role,
            reason=result.reason or "counted_member",
            dry_run=False,
        )
    elif result.outcome is Outcome.SENT:
        states.current.pop(key, None)
        metrics.change_failures.labels(
            change.action.value, change.role, "confirm_read_failed"
        ).inc()
        event(
            logging.WARNING,
            change_event(change.action),
            login=change.login,
            keycloak_user=",".join(sorted(result.keycloak_users)),
            role=change.role,
            reason=result.reason or "counted_member",
            dry_run=False,
            confirmed=False,
            status=result.status,
        )
    elif result.outcome is Outcome.DROPPED:
        states.current.pop(key, None)
        event(
            logging.INFO,
            "change_dropped",
            action=change.action,
            login=change.login,
            role=change.role,
        )
    elif (
        result.outcome is Outcome.NOT_CONFIRMED
        and change.action is Action.REMOVE
        and not result.failure
    ):
        states.current.pop(key, None)
        event(logging.INFO, "role_remains", login=change.login, role=change.role)
    else:
        failure = result.failure or "not_confirmed"
        metrics.change_failures.labels(change.action.value, change.role, failure).inc()
        known: dict[str, object] = {}
        if failure == OUTCOME_UNKNOWN:
            known["keycloak_user"] = ",".join(sorted(result.keycloak_users))
            if result.reason is not None:
                known["removal_reason"] = result.reason
        states.report(
            key,
            (failure, result.status),
            logging.ERROR,
            "change_failed",
            repeat_level=logging.DEBUG,
            action=change.action,
            login=change.login,
            role=change.role,
            reason=failure,
            status=result.status,
            **known,
        )


def report_check(states: States, result: CheckResult) -> None:
    active: set[tuple] = set()
    for check in result.checks:
        if check.skip is None:
            continue
        groups = (
            APPROVAL_GROUPS
            if check.skip is SkipReason.APPROVAL_GROUP_UNAVAILABLE
            else (check.mapping.group,)
        )
        key = ("skip", check.mapping.role)
        active.add(key)
        states.report(
            key,
            check.skip,
            logging.WARNING,
            "mapping_skipped",
            role=check.mapping.role,
            group=check.mapping.group,
            reason=check.skip,
            status=next(
                (result.read_failures[g] for g in groups if g in result.read_failures),
                0,
            ),
        )
    states.retain("skip", active)
    states.report_each(
        "lookup",
        set(result.lookup_failures),
        logging.WARNING,
        "user_lookup_failed",
        "keycloak_user",
    )


def report_plan(states: States, role: str, plan: MappingPlan, dry: bool) -> None:
    pending = {("pending", role, user): reason for user, reason in plan.pending.items()}
    for key, reason in pending.items():
        states.report(
            key,
            reason,
            logging.WARNING,
            "pending_user",
            keycloak_user=key[2],
            role=role,
            reason=reason,
        )
    states.retain("pending", set(pending), role)
    local = {("local", role, login) for login in plan.local_holders}
    for key in local:
        states.report(
            key, True, logging.WARNING, "local_holder", login=key[2], role=role
        )
    states.retain("local", local, role)
    planned: set[tuple] = set()
    if dry:
        for change in (*plan.removals, *plan.grants):
            key = ("planned", role, change.action, change.login)
            planned.add(key)
            states.report(
                key,
                change.reason,
                logging.INFO,
                change_event(change.action),
                login=change.login,
                role=role,
                reason=change.reason or "counted_member",
                dry_run=True,
            )
    states.retain("planned", planned, role)
