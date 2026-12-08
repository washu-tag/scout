"""The only loop.

Each `step` runs the Keycloak check when it is due, then at most one XNAT item.
Check work goes first: removal work (each mapping's holder read, then removals,
then auth-link reads of unread holders, each by last attempt), then grants.
Background work follows: the pending-user read, then the next request of the
start-up fill or daily refresh, taking turns with background reads, the
auth-link reads that only refresh what the in-memory copy already knows (a
failed read again, a local holder every 15 minutes). While both are due,
background work takes `Tuning.background_share` of XNAT time. Decisions come
from `rules`; this module only orders the I/O and reports it.
"""

import logging
from dataclasses import dataclass, replace
from datetime import UTC, datetime
from enum import IntEnum
from math import inf

from .errors import (
    AccessRefused,
    BadResponse,
    RequestFailed,
    SigninFailed,
    SigninRejected,
    Unavailable,
)
from .executor import ChangeResult, Executor, XnatApi
from .httpio import Clock
from .keycloak_check import KeycloakReader, run_check
from .logfmt import event
from .metrics import OUTCOME_UNKNOWN, Metrics, Snapshot
from .model import (
    Action,
    Change,
    CheckResult,
    MappingCheck,
    MappingPlan,
    Outcome,
    RoleMapping,
    SkipReason,
)
from .report import States, report_change, report_check, report_plan
from .rules import (
    changes_allowed,
    effective_dry_run,
    is_valid_login,
    plan_mapping,
    protected_logins,
)
from .shutdown import requested
from .state import FullRead, FullReadKind, InMemoryCopy, Step, StepKind
from .tuning import Tuning

log = logging.getLogger("xnat-role-reconciler")

XNAT, KEYCLOAK = "xnat", "keycloak"
AUTH_STATUSES = (401, 403)
FAILURES_BEFORE_BACKOFF = 3
# Wait.refused when the password file was unreadable at the refusal.
UNREAD = "unread"
ROLES_READ = ("roles",)
SETTINGS_READ = ("protected",)
STEP_READS = {
    StepKind.PROTECTED: "settings",
    StepKind.ROLES: "roles",
    StepKind.HOLDERS: "holders",
    StepKind.LOGINS: "logins",
}


class Order(IntEnum):
    REMOVAL_WORK = 0
    GRANT = 1
    PENDING = 2


@dataclass(frozen=True)
class Item:
    order: Order
    key: tuple
    role: str = ""
    change: Change | None = None
    login: str = ""


@dataclass
class Wait:
    """A back-off or the credentials stop. `refused` holds the
    digest of the password file XNAT refused, or UNREAD when the file could not
    be read then; the stop ends when the file changes, the pod restarts, or
    `until` passes."""

    until: float = 0.0
    delay: float | None = None
    refused: str | None = None

    def active(self, now: float) -> bool:
        return now < self.until


class Worker:
    def __init__(
        self,
        mappings: tuple[RoleMapping, ...],
        dry_run: bool,
        xnat: XnatApi,
        kc: KeycloakReader,
        tuning: Tuning,
        clock: Clock,
        metrics: Metrics,
    ) -> None:
        self.mappings = mappings
        self.dry_run = dry_run
        self.kc = kc
        self.tuning = tuning
        self.clock = clock
        self.metrics = metrics
        self.xnat = xnat
        self.copy = InMemoryCopy()
        self.executor = Executor(xnat, kc, self.copy)
        self.own = xnat.username
        now = clock.now()
        self.holders_ok: set[str] = set()
        self.roles_tried = False
        self.rejected = {XNAT: False, KEYCLOAK: False}
        self.awaiting: dict[str, MappingCheck] = {}
        self.links_read_at: dict[str, float] = {}
        self.plans: dict[str, MappingPlan] = {}
        self.queue: list[Item] = []
        self.last_attempt: dict[tuple, float] = {}
        self.due_since: dict[tuple[str, str], float] = {}
        self.waits = {XNAT: Wait(), KEYCLOAK: Wait()}
        self.streak = {XNAT: 0, KEYCLOAK: 0}
        self.result: CheckResult | None = None
        self.result_current = False
        self.next_check = now
        self.check_started = now
        self.next_pending_read = now
        self.full_read: FullRead | None = FullRead(
            FullReadKind.STARTUP_FILL, self._roles(), now
        )
        self.next_refresh = now + tuning.daily_refresh_interval
        self.full_read_complete: dict[str, float] = {}
        self.last_check_success: float | None = None
        self.protected_read = False
        self.states = States()
        self.background_turn = False
        self.background_credit = 0.0
        self.lookup_resume = ""

    def _roles(self) -> tuple[str, ...]:
        return tuple(m.role for m in self.mappings)

    @property
    def ready(self) -> bool:
        return self.last_check_success is not None

    # --- the loop -------------------------------------------------------

    def step(self) -> float:
        """Run what is due; return how long to wait before the next step."""
        head: Step | None = None
        try:
            self._resume_if_password_changed()
            if self.clock.now() >= self.next_check and not self.waits[KEYCLOAK].active(
                self.clock.now()
            ):
                self._check()
            item = self._next_item()
            if isinstance(item, StepKind):
                assert self.full_read is not None
                head = self.full_read.queue[0]
            if item is not None:
                self._run(item)
        except Exception:
            self._step_error(head)
            self._publish()
            return self.tuning.check_interval
        self._publish()
        return 0.0 if self._next_item() is not None else self._until_due()

    def run_forever(self) -> None:
        while not requested.is_set():
            if not self.clock.sleep(self.step()):
                break

    def _until_due(self) -> float:
        free = self.waits[XNAT].until
        due = [max(self.next_check, self.waits[KEYCLOAK].until)]
        if self.full_read is None:
            due.append(max(self.next_refresh, free))
        else:
            read_at = self.full_read.due_at()
            assert read_at is not None
            due.append(max(read_at, free))
        if self.queue:
            due.append(free)
        pending_at = self._pending_due_at()
        if pending_at is not None:
            due.append(max(pending_at, free))
        background = self._background()
        if background is not None:
            due.append(max(background[0], free))
        return max(0.0, min(min(due) - self.clock.now(), self.tuning.check_interval))

    def _step_error(self, head: Step | None) -> None:
        """`head` is the full-read step that the failed step ran; the full read
        moves on only while that step is still at its front."""
        log.exception("event=step_error")
        self.metrics.step_errors.inc()
        self.queue.clear()
        self.awaiting.clear()
        now = self.clock.now()
        if now >= self.next_check:
            self.next_check = now + self.tuning.check_interval
        read = self.full_read
        if head is None or read is None or not read.queue or read.queue[0] is not head:
            return
        if head.kind is StepKind.LINKS:
            self._link_read_failed(head.name, 0)
            read.done(self.copy)
            self._try_complete()
            return
        if head.kind is StepKind.ROLES:
            self._roles_tried()
        read.list_failed(
            now, self.tuning.check_interval, self.tuning.list_retry, self.copy
        )

    # --- the Keycloak check ---------------------------------------------

    def _linked_users(self) -> frozenset[str]:
        holders = frozenset().union(*self.copy.holders.values())
        return frozenset().union(
            *(self.copy.links.get(login, frozenset()) for login in holders)
        )

    def _check(self) -> None:
        keep = self._keep_queue()
        started = self.check_started = self.clock.now()
        self.protected_read = False
        self.result_current = False
        try:
            limit = self.clock.now() + self.tuning.keycloak_check_limit
            result = run_check(
                self.kc,
                lambda: self.clock.now() >= limit,
                self.mappings,
                self._linked_users(),
                self.lookup_resume,
            )
        except Unavailable as exc:
            self._drop_round()
            self._unavailable(exc)
        except (RequestFailed, BadResponse) as exc:
            self._drop_round()
            self._succeeded(KEYCLOAK)
            event(logging.ERROR, "check_failed", call=exc.call, status=exc.status)
        else:
            self._succeeded(KEYCLOAK)
            if not keep:
                self._drop_round()
            result = replace(
                result, checks=tuple(self._role_check(c) for c in result.checks)
            )
            self.result = result
            self.result_current = True
            self.lookup_resume = result.lookup_resume
            self.last_check_success = self.clock.wall()
            report_check(self.states, result)
            if self.roles_tried:
                for check in result.checks:
                    if (
                        not keep
                        or check.skip is SkipReason.ROLE_UNDEFINED
                        or check.mapping.role in self.awaiting
                    ):
                        self._plan(check)
            if keep:
                skipped = {c.mapping.role for c in result.checks if c.skip}
                self.queue = [
                    i
                    for i in self.queue
                    if i.change is None
                    or i.order is not Order.GRANT
                    or i.change.role not in skipped
                ]
            if any(c.skip is SkipReason.ROLE_UNDEFINED for c in result.checks):
                self._enqueue(Item(Order.PENDING, ROLES_READ))
            if any(self._dry(c.mapping) for c in result.checks):
                self._enqueue(Item(Order.REMOVAL_WORK, SETTINGS_READ))
            self.metrics.check_duration.observe(self.clock.now() - started)
        self.next_check = self.clock.now() + self.tuning.check_interval

    def _keep_queue(self) -> bool:
        """Keep the queued work of the last check while its holder reads,
        removals or auth-link reads of unread holders are unfinished, and for
        one check interval after a holder read while its grants are queued."""
        removal_work = any(
            i.order is Order.REMOVAL_WORK
            and (i.change is not None or i.key[0] in ("holders", "links"))
            for i in self.queue
        )
        grants = any(i.order is Order.GRANT for i in self.queue)
        read_since = any(
            self.last_attempt.get(("holders", role), -inf) >= self.check_started
            for role in self._roles()
        )
        return removal_work or (grants and read_since)

    def _drop_round(self) -> None:
        self.queue = [
            item
            for item in self.queue
            if item.change is None and item.order is not Order.REMOVAL_WORK
        ]
        self.awaiting.clear()

    def _role_check(self, check: MappingCheck) -> MappingCheck:
        """Skip a mapping whose XNAT site role XNAT does not define, whatever
        other reason it has to be skipped: such a mapping changes nothing."""
        roles = self.copy.defined_roles
        mapping = check.mapping
        if roles is None or mapping.retire or mapping.role in roles:
            return check
        return replace(check, skip=SkipReason.ROLE_UNDEFINED)

    def _plan(self, check: MappingCheck) -> None:
        """Queue the mapping's holder read; the plan follows the read. A mapping
        whose XNAT site role XNAT does not define changes nothing."""
        role = check.mapping.role
        if check.skip is SkipReason.ROLE_UNDEFINED:
            self.plans[role] = MappingPlan()
            report_plan(self.states, role, MappingPlan(), self._dry(check.mapping))
            self.awaiting.pop(role, None)
            self.queue = [
                i
                for i in self.queue
                if i.role != role and (i.change is None or i.change.role != role)
            ]
            for key in [k for k in self.due_since if k[1] == role]:
                del self.due_since[key]
            return
        self.awaiting[role] = check
        self._enqueue(Item(Order.REMOVAL_WORK, ("holders", role), role=role))

    def _dry(self, mapping: RoleMapping) -> bool:
        return effective_dry_run(self.dry_run, mapping)

    def _protected(self) -> frozenset[str]:
        return self.copy.protected_settings or protected_logins((), self.own)

    def _enqueue_plan(self, check: MappingCheck, only: str | None = None) -> None:
        """Plan one mapping from the copy and queue its changes, or only the
        changes of the login `only`."""
        assert self.result is not None
        mapping = check.mapping
        plan = plan_mapping(check, self.result.facts, self.copy, self._protected())
        if self._dry(mapping) and not self._settings_read():
            plan = replace(plan, removals=(), grants=())
        self.plans[mapping.role] = plan
        now = self.clock.now()
        due = {(c.login, mapping.role) for c in plan.removals}
        for key in [k for k in self.due_since if k[1] == mapping.role and k not in due]:
            del self.due_since[key]
        for key in due:
            self.due_since.setdefault(key, now)
        report_plan(self.states, mapping.role, plan, self._dry(mapping))
        if self._dry(mapping):
            return
        changes = [(Order.REMOVAL_WORK, c) for c in plan.removals]
        if self.copy.defined_roles is not None:
            changes += [(Order.GRANT, c) for c in plan.grants]
        for order, change in changes:
            if only is not None and change.login != only:
                continue
            self._enqueue(
                Item(order, ("change", change.login, mapping.role), change=change)
            )

    def _replan(self, login: str) -> None:
        """Queue the changes of a login whose auth links were just read."""
        if self.result is None or not self.result_current:
            return
        for check in self.result.checks:
            check = self._role_check(check)
            if check.skip is not SkipReason.ROLE_UNDEFINED:
                self._enqueue_plan(check, login)

    def _enqueue(self, item: Item) -> None:
        """Queue an item; a change waits for the next check while the Keycloak
        wait is active or once it was attempted in this check."""
        if item.change is not None and (
            self.waits[KEYCLOAK].active(self.clock.now())
            or self.last_attempt.get(item.key, -1.0) >= self.check_started
        ):
            return
        self.queue = [i for i in self.queue if i.key != item.key] + [item]

    def _enqueue_links(self, login: str, order: Order) -> None:
        self._enqueue(Item(order, ("links", login), login=login))

    # --- items ----------------------------------------------------------

    def _pending_due_at(self) -> float | None:
        if not self.copy.full_read_done or not any(
            p.pending for p in self.plans.values()
        ):
            return None
        return self.next_pending_read

    def _next_item(self) -> Item | StepKind | None:
        """Check work first; while background work is also due, background
        work takes its share of XNAT time (`Tuning.background_share`)."""
        if self.waits[XNAT].active(self.clock.now()):
            return None
        check = [i for i in self.queue if i.order is not Order.PENDING]
        if check and (
            self.background_credit <= 0 or any(i.key == SETTINGS_READ for i in check)
        ):
            return min(check, key=self._priority)
        background = self._background_item()
        if background is not None or not check:
            return background
        return min(check, key=self._priority)

    def _background_item(self) -> Item | StepKind | None:
        now = self.clock.now()
        queued = [i for i in self.queue if i.order is Order.PENDING]
        if queued:
            return min(queued, key=self._priority)
        pending_at = self._pending_due_at()
        if pending_at is not None and now >= pending_at:
            return Item(Order.PENDING, ("pending",))
        if self.full_read is None and now >= self.next_refresh:
            self.full_read = FullRead(FullReadKind.DAILY_REFRESH, self._roles(), now)
            self.next_refresh = now + self.tuning.daily_refresh_interval
        step = self.full_read.current(now) if self.full_read is not None else None
        background = self._background()
        if background is not None and background[0] > now:
            background = None
        if step is not None and (background is None or not self.background_turn):
            return step.kind
        if background is not None:
            return Item(Order.PENDING, ("links", background[1]), login=background[1])
        return None

    def _contended(self) -> bool:
        return (
            any(i.order is not Order.PENDING for i in self.queue)
            and self._background_item() is not None
        )

    def _charge(self, item: Item | StepKind, elapsed: float, failed: bool) -> None:
        if isinstance(item, Item) and item.order is not Order.PENDING:
            if failed:
                return
            share = self.tuning.background_share
            self.background_credit += elapsed * share / (1 - share)
        else:
            self.background_credit -= elapsed

    def _run(self, item: Item | StepKind) -> None:
        """While check work and background work are both due, the background
        credit grows with the time check work XNAT answered takes and shrinks
        with the time background work takes; otherwise, and once an XNAT wait
        starts, it is zero. Check work XNAT did not answer earns no credit, so
        failed check requests run back to back and reach the XNAT back-off."""
        contended, started = self._contended(), self.clock.now()
        streak = self.streak[XNAT]
        if not contended:
            self.background_credit = 0.0
        self._run_one(item)
        if self.waits[XNAT].active(self.clock.now()):
            self.background_credit = 0.0
        elif contended:
            failed = self.streak[XNAT] > streak
            self._charge(item, self.clock.now() - started, failed)

    def _run_one(self, item: Item | StepKind) -> None:
        try:
            if isinstance(item, StepKind):
                self.background_turn = True
                if not self._fill_step():
                    return
            else:
                self.background_turn = False
                self.queue = [i for i in self.queue if i.key != item.key]
                self.last_attempt[item.key] = self.clock.now()
                if not self._run_item(item):
                    return
            self._succeeded(XNAT)
        except Unavailable as exc:
            if exc.service == XNAT:
                self._read_unavailable(item, exc.status)
            self._unavailable(exc)
        except (SigninRejected, SigninFailed) as exc:
            self._signin_wait(exc)

    def _read_unavailable(self, item: Item | StepKind, status: int) -> None:
        """Record an XNAT read that timed out or got 502-504 as a failed read."""
        if isinstance(item, StepKind):
            read = self.full_read
            assert read is not None
            step = read.queue[0]
            if step.kind is StepKind.LINKS:
                self._link_read_failed(step.name, status)
                read.done(self.copy)
                self._try_complete()
            else:
                if step.kind is StepKind.ROLES:
                    self._roles_tried()
                self._list_step_failed(read, step.kind, status)
        elif item.change is not None:
            return
        elif item.login:
            self._link_read_failed(item.login, status)
        elif item.role:
            self._holder_read_failed(
                item.role, status, self.awaiting.pop(item.role, None)
            )
        elif item.key == ROLES_READ:
            self._roles_read_failed(status)
        elif item.key == SETTINGS_READ:
            return
        else:
            self.metrics.read_failures.labels("logins").inc()
            event(logging.WARNING, "login_list_failed", status=status)

    def _run_item(self, item: Item) -> bool:
        """Run one queued item; return whether it sent a request."""
        if item.change is not None:
            self._change(item.change)
        elif item.login:
            return self._link_read(item)
        elif item.role:
            self._holder_read(item.role)
        elif item.key == ROLES_READ:
            self._roles_read()
        elif item.key == SETTINGS_READ:
            self._read_protected()
        else:
            self._pending_read()
        return True

    def _holder_read(self, role: str) -> None:
        result = self.executor.holders(role)
        check = self.awaiting.pop(role)
        if not result.ok:
            self._holder_read_failed(role, result.status, check)
            return
        self.holders_ok.add(role)
        self.states.retain("holder_read", set(), role)
        self._enqueue_plan(check)
        for login in sorted(self.copy.unread(result.value)):
            self._enqueue_links(login, Order.REMOVAL_WORK)

    def _holder_read_failed(
        self, role: str, status: int, check: MappingCheck | None = None
    ) -> None:
        """Plan from the last holder list read; before any, change nothing."""
        if check is not None and role in self.holders_ok:
            self._enqueue_plan(check)
        self.metrics.read_failures.labels("holders").inc()
        self.states.report(
            ("holder_read", role),
            status,
            logging.WARNING,
            "holder_read_failed",
            role=role,
            status=status,
        )

    def _background(self) -> tuple[float, str] | None:
        """The background read due first, as (due time, login).

        A failed auth-link read is read again one Keycloak check interval after
        the attempt when the login holds a mapped role (until then its removal
        waits), otherwise after `pending_read_interval`; a local
        holder is read again `pending_read_interval` after its last read."""
        holders = frozenset().union(*self.copy.holders.values())
        protected = self._protected()
        due = [
            (
                self.last_attempt.get(("links", login), -inf)
                + self._retry_after(login, holders),
                login,
            )
            for login in self.copy.link_retry
        ]
        due += [
            (
                self.links_read_at.get(login, -inf) + self.tuning.pending_read_interval,
                login,
            )
            for login in holders - self.copy.link_retry
            if self.copy.links.get(login) == frozenset()
            and login.strip().casefold() not in protected
        ]
        return min(due, default=None)

    def _retry_after(self, login: str, holders: frozenset[str]) -> float:
        if login in holders:
            return self.tuning.check_interval
        return self.tuning.pending_read_interval

    def _priority(self, item: Item) -> tuple:
        """The site-settings read for dry-run, holder reads, changes, then the
        other reads; each by last attempt."""
        kind = item.key[0]
        rank = {"protected": -1, "holders": 0, "change": 1}.get(kind, 2)
        return item.order, rank, self.last_attempt.get(item.key, -1.0)

    def _link_read(self, item: Item) -> bool:
        """A holder's first read that a full read made meanwhile is not sent
        again."""
        login = item.login
        if item.order is Order.REMOVAL_WORK and login in self.copy.links:
            self._replan(login)
            return False
        if self._read_links(login):
            self._replan(login)
        return is_valid_login(login)

    def _read_links(self, login: str) -> bool:
        status = self.executor.links(login)
        if status is not None:
            self._link_read_failed(login, status)
            return False
        self.links_read_at[login] = self.clock.now()
        self.states.current.pop(("link_read_failed", login), None)
        return True

    def _link_read_failed(self, login: str, status: int) -> None:
        self.copy.link_read_failed(login)
        self.last_attempt[("links", login)] = self.clock.now()
        self.metrics.read_failures.labels("links").inc()
        self.states.report(
            ("link_read_failed", login),
            status,
            logging.WARNING,
            "link_read_failed",
            repeat_level=logging.DEBUG,
            login=login,
            status=status,
        )

    def _roles_read(self) -> None:
        """Read the defined roles again while a mapping is skipped for an
        undefined role; the next Keycloak check plans with the new list."""
        result = self.executor.defined_roles()
        if not result.ok:
            self._roles_read_failed(result.status)

    def _roles_read_failed(self, status: int) -> None:
        self.metrics.read_failures.labels("roles").inc()
        event(logging.WARNING, "roles_read_failed", status=status)

    def _pending_read(self) -> None:
        self.next_pending_read = self.clock.now() + self.tuning.pending_read_interval
        result = self.executor.logins()
        if not result.ok:
            self.metrics.read_failures.labels("logins").inc()
            event(logging.WARNING, "login_list_failed", status=result.status)
            return
        self.copy.logins |= result.value
        for login in sorted(
            result.value
            - self.copy.links.keys()
            - self.copy.unreadable
            - self.copy.link_retry
        ):
            self._enqueue_links(login, Order.PENDING)

    def _settings_read(self) -> bool:
        return self.protected_read and changes_allowed(self.copy.protected_settings)

    def _change(self, change: Change) -> None:
        if not self._settings_read() and not self._read_protected(change):
            return
        assert self.result is not None
        check = next(c for c in self.result.checks if c.mapping.role == change.role)
        try:
            result = self.executor.apply(change, check, self._protected())
        except Unavailable as exc:
            if exc.service == XNAT and exc.call == change.action.value:
                self._report_change(
                    change,
                    ChangeResult(
                        Outcome.FAILED,
                        reason=change.reason,
                        status=exc.status,
                        keycloak_users=self.copy.links.get(change.login, frozenset()),
                        failure=OUTCOME_UNKNOWN,
                    ),
                )
            raise
        if result.keycloak_users and not change.mapping.retire:
            self.streak[KEYCLOAK] = 0
        self._report_change(change, result)
        if result.error is not None and not isinstance(
            result.error, (RequestFailed, BadResponse)
        ):
            raise result.error

    def _read_protected(self, change: Change | None = None) -> bool:
        """Read both protected settings once per check; on failure, drop every
        queued change until the next check. A check with a dry-run mapping
        reads them before its holder reads, so that a dry-run plan leaves out
        the accounts that the settings name."""
        queued = [i.change for i in self.queue if i.change is not None]
        dropped = [change, *queued] if change is not None else queued
        try:
            result = self.executor.protected()
        except Exception as exc:
            if isinstance(exc, Unavailable):
                self.metrics.read_failures.labels("settings").inc()
            self._drop_changes()
            raise
        if not result.ok:
            self.metrics.read_failures.labels("settings").inc()
            self.states.report(
                ("protected",),
                (result.status, result.setting, result.reason),
                logging.WARNING,
                "protected_settings_unreadable",
                setting=result.setting,
                reason=result.reason,
                status=result.status,
                dropped=len(dropped),
            )
            for action, role in sorted({(c.action.value, c.role) for c in dropped}):
                self.metrics.change_failures.labels(
                    action, role, "protected_unreadable"
                ).inc()
            self._drop_changes()
            return False
        self.protected_read = True
        self.states.retain("protected", set())
        return True

    def _drop_changes(self) -> None:
        self.queue = [i for i in self.queue if i.change is None]

    def _fill_step(self) -> bool:
        """Run one full-read step; return whether it sent a request."""
        read = self.full_read
        assert read is not None
        step = read.current(self.clock.now())
        assert step is not None
        if step.kind is StepKind.LINKS:
            # The in-memory copy starts empty, so a login in it was read during this fill.
            sent = not (
                read.kind is FullReadKind.STARTUP_FILL and step.name in self.copy.links
            )
            if sent:
                self._read_links(step.name)
            read.done(self.copy)
            self._try_complete()
            return sent
        if step.kind is StepKind.PROTECTED:
            result = self.executor.protected()
        elif step.kind is StepKind.ROLES:
            result = self.executor.defined_roles()
            self._roles_tried()
        elif step.kind is StepKind.HOLDERS:
            result = self.executor.holders(step.name)
            if result.ok:
                self.holders_ok.add(step.name)
        else:
            self.copy.start_login_read()
            result = self.executor.logins()
        if not result.ok:
            self._list_step_failed(read, step.kind, result.status)
            return True
        read.done(self.copy, result.value)
        self._try_complete()
        return True

    def _roles_tried(self) -> None:
        """Plan the waiting check once the first defined-roles read was tried,
        so that no mapping changes before an undefined role can be skipped."""
        if self.roles_tried:
            return
        self.roles_tried = True
        if self.result is not None:
            self.result = replace(
                self.result,
                checks=tuple(self._role_check(c) for c in self.result.checks),
            )
            for check in self.result.checks:
                self._plan(check)

    def _list_step_failed(self, read: FullRead, kind: StepKind, status: int) -> None:
        self.metrics.read_failures.labels(STEP_READS[kind]).inc()
        read.list_failed(
            self.clock.now(),
            self.tuning.check_interval,
            self.tuning.list_retry,
            self.copy,
        )
        event(
            logging.WARNING,
            "full_read_list_failed",
            kind=read.kind,
            step=kind,
            status=status,
        )

    def _try_complete(self) -> None:
        read = self.full_read
        if read is None or not read.finished:
            return
        self.copy.replace_logins(read.logins)
        self.copy.full_read_done = True
        self.full_read_complete[read.kind] = self.clock.wall()
        keep = {i.key for i in self.queue} | {
            ("links", login) for login in self.copy.link_retry
        }
        self.last_attempt = {
            k: t
            for k, t in self.last_attempt.items()
            if k in keep or t >= self.check_started
        }
        event(
            logging.INFO,
            "full_read_complete",
            kind=read.kind,
            duration=round(self.clock.now() - read.started, 1),
            accounts=len(self.copy.links),
        )
        self.full_read = None

    # --- failures -------------------------------------------------------

    def _succeeded(self, service: str) -> None:
        self.rejected[service] = False
        self.streak[service] = 0
        self.states.current.pop(("backoff", service), None)
        wait = self.waits[service]
        if wait.delay is not None:
            event(logging.INFO, "backoff_end", service=service)
        self.waits[service] = Wait()

    def _unavailable(self, exc: Unavailable) -> None:
        service = exc.service
        if exc.status in AUTH_STATUSES:
            self.metrics.auth_failures.labels(service, str(exc.status)).inc()
            if service == KEYCLOAK and exc.call in ("token", "groups"):
                self.rejected[KEYCLOAK] = True
        self.streak[service] += 1
        if self.streak[service] < FAILURES_BEFORE_BACKOFF:
            event(
                logging.WARNING,
                "request_unavailable",
                service=service,
                call=exc.call,
                status=exc.status,
            )
            return
        delay = self.tuning.check_interval
        self.waits[service] = Wait(self.clock.now() + delay, delay)
        self.states.report(
            ("backoff", service),
            exc.status,
            logging.WARNING,
            "backoff",
            repeat_level=logging.DEBUG,
            service=service,
            status=exc.status,
            call=exc.call,
            next_attempt_in=delay,
        )
        if service == KEYCLOAK:
            self._drop_changes()

    def _signin_wait(self, exc: SigninRejected | SigninFailed) -> None:
        """Refused credentials start the credentials stop: XNAT counts every
        rejected sign-in toward its lockout, however far apart. A sign-in that
        failed for another cause never reached XNAT's password check and takes
        the normal back-off."""
        if isinstance(exc, SigninRejected):
            self.metrics.auth_failures.labels(XNAT, str(exc.status)).inc()
            until = self.clock.now() + self.tuning.credentials_stop
            self.waits[XNAT] = Wait(
                until, refused=self.xnat.password_fingerprint() or UNREAD
            )
            self.rejected[XNAT] = True
            attempt = datetime.fromtimestamp(
                self.clock.wall() + self.tuning.credentials_stop, UTC
            ).isoformat(timespec="seconds")
            if isinstance(exc, AccessRefused):
                event(logging.ERROR, "xnat_access_refused", call=exc.call, status=403)
            else:
                event(
                    logging.ERROR,
                    "xnat_signin_rejected",
                    status=exc.status,
                    resume=f"password_change,restart,{attempt}",
                )
            return
        delay = self.tuning.check_interval
        self.waits[XNAT] = Wait(self.clock.now() + delay, self.waits[XNAT].delay)
        event(
            logging.ERROR,
            "xnat_signin_failed",
            status=exc.status,
            next_attempt_in=delay,
        )

    def _resume_if_password_changed(self) -> None:
        refused = self.waits[XNAT].refused
        if refused is None:
            return
        current = self.xnat.password_fingerprint()
        if current is None:
            return
        if refused == UNREAD:
            self.waits[XNAT] = replace(self.waits[XNAT], refused=current)
        elif current != refused:
            self.waits[XNAT] = Wait()
            event(logging.INFO, "xnat_password_changed")

    # --- reporting ------------------------------------------------------

    def _report_change(self, change: Change, result: ChangeResult) -> None:
        if result.outcome in (Outcome.APPLIED, Outcome.DROPPED):
            self.due_since.pop((change.login, change.role), None)
        report_change(self.metrics, self.states, change, result)

    def _publish(self) -> None:
        self.states.retain(
            "change_failed",
            {
                ("change_failed", c.login, c.role, c.action.value)
                for plan in self.plans.values()
                for c in (*plan.removals, *plan.grants)
            },
        )
        self.states.retain(
            "link_read_failed",
            {("link_read_failed", login) for login in self.copy.link_retry},
        )
        self.states.report_each(
            "unreadable",
            self.copy.unreadable,
            logging.WARNING,
            "account_unreadable",
            "login",
        )
        now = self.clock.now()
        checks = self.result.checks if self.result else ()
        oldest: dict[str, float] = {m.role: 0.0 for m in self.mappings}
        for (_, role), since in self.due_since.items():
            if not self._dry(self._mapping(role)):
                oldest[role] = max(oldest[role], now - since)
        planned: dict[tuple[str, str], int] = {}
        pending: dict[tuple[str, str], int] = {}
        for mapping in self.mappings:
            plan = self.plans.get(mapping.role, MappingPlan())
            for action, changes in (
                (Action.REMOVE, plan.removals),
                (Action.GRANT, plan.grants),
            ):
                planned[(action.value, mapping.role)] = (
                    len(changes) if self._dry(mapping) else 0
                )
            for reason in plan.pending.values():
                pending[(mapping.role, reason.value)] = (
                    pending.get((mapping.role, reason.value), 0) + 1
                )
        self.metrics.snapshot = Snapshot(
            last_check_success=self.last_check_success,
            oldest_due_removal_age=oldest,
            planned=planned,
            mapping_dry_run={m.role: self._dry(m) for m in self.mappings},
            skipped=tuple(
                (c.mapping.role, c.mapping.group, c.skip.value)
                for c in checks
                if c.skip
            ),
            pending=pending,
            counted={c.mapping.role: len(c.counted) for c in checks},
            managed={role: plan.managed_holders for role, plan in self.plans.items()},
            local_holders=tuple(
                sorted(
                    (role, login)
                    for role, plan in self.plans.items()
                    for login in plan.local_holders
                )
            ),
            unreadable=len(self.copy.unreadable),
            full_read_complete=dict(self.full_read_complete),
            backoff={service: wait.active(now) for service, wait in self.waits.items()},
            credentials_rejected=dict(self.rejected),
        )

    def _mapping(self, role: str) -> RoleMapping:
        return next(m for m in self.mappings if m.role == role)
