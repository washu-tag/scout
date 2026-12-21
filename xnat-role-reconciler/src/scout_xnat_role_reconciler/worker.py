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

Account sync (ADR 0049), in modes `dry_run` and `live`: each completed
Keycloak check, protected-settings read and 15-minute read of every account's
flags plans the accounts; mode `live` queues disables after removal work,
enables after grants, then create calls.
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
from .account_rules import creates_allowed, plan_accounts, readable_login, retry_key
from .executor import AccountResult, ChangeResult, Executor, XnatApi
from .httpio import Clock
from .keycloak_check import KeycloakReader, run_check
from .logfmt import event
from .metrics import OUTCOME_UNKNOWN, Metrics, Snapshot
from .model import (
    APPROVAL_GROUPS,
    AccountAction,
    AccountChange,
    AccountPlan,
    AccountSyncMode,
    Action,
    Blocked,
    BlockReason,
    Change,
    CheckResult,
    MappingCheck,
    MappingPlan,
    Outcome,
    RoleMapping,
    SkipReason,
)
from .report import (
    States,
    account_failed_key,
    account_planned_key,
    blocked_key,
    report_account_change,
    report_account_plan,
    report_approval_groups,
    report_block,
    report_change,
    report_check,
    report_plan,
)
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
PROFILES_READ = ("profiles",)
# The account writes whose lost answer leaves the outcome unknown.
ACCOUNT_WRITES = ("create", "set_enabled", "set_verified")
STEP_READS = {
    StepKind.PROTECTED: "settings",
    StepKind.ROLES: "roles",
    StepKind.HOLDERS: "holders",
    StepKind.LOGINS: "logins",
}


class Order(IntEnum):
    REMOVAL_WORK = 0
    DISABLE = 1
    GRANT = 2
    ENABLE = 3
    CREATE = 4
    PENDING = 5


ACCOUNT_ORDERS = {
    AccountAction.DISABLE: Order.DISABLE,
    AccountAction.ENABLE: Order.ENABLE,
    AccountAction.CREATE: Order.CREATE,
}


@dataclass(frozen=True)
class Item:
    order: Order
    key: tuple
    role: str = ""
    change: Change | None = None
    login: str = ""
    account: AccountChange | None = None


def account_item(change: AccountChange) -> Item:
    key = ("account", change.action.value, change.subject)
    return Item(ACCOUNT_ORDERS[change.action], key, account=change)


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
        account_mode: AccountSyncMode = AccountSyncMode.OFF,
    ) -> None:
        self.mappings = mappings
        self.account_mode = account_mode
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
        # Account sync. Blocks are keyed by (Keycloak username, XNAT login);
        # `account_failures` by (action, subject) holds the times of counted
        # failures; `refreshes` counts completed full reads.
        self.blocked: dict[tuple[str, str], Blocked] = {}
        self.blocked_since: dict[str, float] = {}
        self.account_plan: AccountPlan | None = None
        self.account_plan_flags_known = False
        self.account_failures: dict[tuple[AccountAction, str], list[float]] = {}
        self.disable_due_since: dict[str, float] = {}
        self.refreshes = 0
        self.next_profiles_read = now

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
        profiles_at = self._profiles_due_at()
        if profiles_at is not None:
            due.append(max(profiles_at, free))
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
            account_sync = (
                {}
                if self.account_mode is AccountSyncMode.OFF
                else {"account_sync": True}
            )
            result = run_check(
                self.kc,
                lambda: self.clock.now() >= limit,
                self.mappings,
                self._linked_users(),
                self.lookup_resume,
                **account_sync,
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
            if any(self._dry(c.mapping) for c in result.checks) or (
                self._account_settings_wanted()
            ):
                self._enqueue(Item(Order.REMOVAL_WORK, SETTINGS_READ))
            self._plan_accounts()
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

    def _account_settings_wanted(self) -> bool:
        """Mode `dry_run` reads the protected settings at every check, mode
        `live` only while they are unknown."""
        if self.account_mode is AccountSyncMode.DRY_RUN:
            return True
        return (
            self.account_mode is AccountSyncMode.LIVE
            and self.copy.protected_settings is None
        )

    def _drop_round(self) -> None:
        self.queue = [
            item
            for item in self.queue
            if item.change is None
            and item.account is None
            and item.order is not Order.REMOVAL_WORK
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
        if self.account_mode is AccountSyncMode.LIVE:
            grants = tuple(c for c in plan.grants if self._grantable(c.login))
            plan = replace(plan, grants=grants, pending={})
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

    def _grantable(self, login: str) -> bool:
        """While account sync is live: no grant to a disabled account, or to
        a fixed-path login, whose flags the live read cannot return."""
        flags = self.copy.known_flags(login)
        return readable_login(login) and (flags is None or flags.enabled)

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
        if item.change is not None and self._held_back(item.key):
            return
        self.queue = [i for i in self.queue if i.key != item.key] + [item]

    def _held_back(self, key: tuple) -> bool:
        return (
            self.waits[KEYCLOAK].active(self.clock.now())
            or self.last_attempt.get(key, -1.0) >= self.check_started
        )

    def _enqueue_links(self, login: str, order: Order) -> None:
        self._enqueue(Item(order, ("links", login), login=login))

    # --- items ----------------------------------------------------------

    def _profiles_due_at(self) -> float | None:
        if self.account_mode is AccountSyncMode.OFF or not self.copy.full_read_done:
            return None
        return self.next_profiles_read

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
        profiles_at = self._profiles_due_at()
        if profiles_at is not None and now >= profiles_at:
            return Item(Order.PENDING, PROFILES_READ)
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
        starts, it is zero. Check work XNAT did not answer earns no credit."""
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
                self._read_unavailable(item, exc.status, self._counted(exc))
            self._unavailable(exc)
        except (SigninRejected, SigninFailed) as exc:
            self._signin_wait(exc)

    def _read_unavailable(
        self, item: Item | StepKind, status: int, count: bool
    ) -> None:
        """Record an XNAT read that timed out or got 502-504 as a failed read;
        `count` is whether `read_failures_total` counts it."""
        if isinstance(item, StepKind):
            read = self.full_read
            assert read is not None
            step = read.queue[0]
            if step.kind is StepKind.LINKS:
                self._link_read_failed(step.name, status, count)
                read.done(self.copy)
                self._try_complete()
            else:
                if step.kind is StepKind.ROLES:
                    self._roles_tried()
                self._list_step_failed(read, step.kind, status, count)
        elif item.change is not None or item.account is not None:
            return
        elif item.login:
            self._link_read_failed(item.login, status, count)
        elif item.role:
            self._holder_read_failed(
                item.role, status, self.awaiting.pop(item.role, None), count
            )
        elif item.key == ROLES_READ:
            self._roles_read_failed(status, count)
        elif item.key == SETTINGS_READ:
            return
        elif item.key == PROFILES_READ:
            self._profiles_read_failed(status, count)
        else:
            if count:
                self.metrics.read_failures.labels("logins").inc()
            event(logging.WARNING, "login_list_failed", status=status)

    def _run_item(self, item: Item) -> bool:
        """Run one queued item; return whether it sent a request."""
        if item.account is not None:
            return self._account_change(item.account)
        elif item.change is not None:
            self._change(item.change)
        elif item.login:
            return self._link_read(item)
        elif item.role:
            self._holder_read(item.role)
        elif item.key == ROLES_READ:
            self._roles_read()
        elif item.key == SETTINGS_READ:
            self._read_protected()
        elif item.key == PROFILES_READ:
            self._profiles_read()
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
        self,
        role: str,
        status: int,
        check: MappingCheck | None = None,
        count: bool = True,
    ) -> None:
        """Plan from the last holder list read; before any, change nothing."""
        if check is not None and role in self.holders_ok:
            self._enqueue_plan(check)
        if count:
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
        waits) or, in mode `live`, while the last plan holds a create call
        (until then no create call is sent); otherwise after
        `pending_read_interval`. A local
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
        if login in holders or (
            login in self.copy.links_failed
            and self.account_mode is AccountSyncMode.LIVE
            and self.account_plan is not None
            and self.account_plan.creates_held
        ):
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

    def _link_read_failed(self, login: str, status: int, count: bool = True) -> None:
        self.copy.link_read_failed(login)
        self.last_attempt[("links", login)] = self.clock.now()
        if count:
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

    def _roles_read_failed(self, status: int, count: bool = True) -> None:
        if count:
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

    # --- account sync -------------------------------------------------------

    def _profiles_read(self) -> None:
        """The 15-minute read of every account's flags. A failed read leaves
        the flags unknown and is retried after one check interval."""
        self.next_profiles_read = self.clock.now() + self.tuning.pending_read_interval
        try:
            flags = self.executor.profiles()
        except (RequestFailed, BadResponse) as exc:
            self._profiles_read_failed(exc.status)
            return
        except (SigninRejected, SigninFailed):
            self._profiles_unknown()
            raise
        self.states.current.pop(("profiles_read_failed",), None)
        self.copy.set_all_flags(flags)
        self.copy.logins |= frozenset(flags)
        for login in sorted(
            flags.keys()
            - self.copy.links.keys()
            - self.copy.unreadable
            - self.copy.link_retry
        ):
            self._enqueue_links(login, Order.PENDING)
        if self.result_current:
            self._plan_accounts()

    def _profiles_unknown(self) -> None:
        self.copy.flags_unknown()
        self.next_profiles_read = self.clock.now() + self.tuning.check_interval

    def _profiles_read_failed(self, status: int, count: bool = True) -> None:
        self._profiles_unknown()
        if count:
            self.metrics.read_failures.labels("profiles").inc()
        self.states.report(
            ("profiles_read_failed",),
            status,
            logging.WARNING,
            "profiles_read_failed",
            repeat_level=logging.DEBUG,
            status=status,
        )

    def _plan_accounts(self) -> None:
        """Plan the accounts from the last completed Keycloak check; mode
        `dry_run` logs the plan, mode `live` queues one item per change. A
        plan that cannot be evaluated keeps the last plan and, in mode `live`,
        drops the queued account items."""
        if self.account_mode is AccountSyncMode.OFF or self.result is None:
            return
        facts = self.result.facts
        report_approval_groups(self.states, facts, self.result.read_failures)
        plan = plan_accounts(
            facts,
            self.copy,
            self.copy.protected_settings,
            self.blocked,
            self.refreshes,
        )
        self.blocked = dict(plan.blocked)
        self._update_blocked_since(plan)
        if self.account_mode is AccountSyncMode.DRY_RUN:
            if plan.evaluated and self._settings_read():
                self.account_plan = plan
                self.account_plan_flags_known = self.copy.flags_read
                report_account_plan(self.states, plan, dry=True)
            return
        items: dict[tuple, Item] = {}
        if plan.evaluated:
            self.account_plan = plan
            report_account_plan(self.states, plan, dry=False)
            self._update_due_disables(plan)
            self._forget_failures(plan)
            for change in (*plan.disables, *plan.enables, *plan.creates):
                item = account_item(change)
                if not self._held_back(item.key):
                    items[item.key] = item
        self.queue = [i for i in self.queue if i.account is None] + list(items.values())

    def _planned_users(self, plan: AccountPlan) -> set[str]:
        return {c.user for c in plan.creates} | {
            u for c in plan.enables for u in c.users
        }

    def _flags_known(self, logins: frozenset[str]) -> bool:
        return all(self.copy.known_flags(login) is not None for login in logins)

    def _update_blocked_since(self, plan: AccountPlan) -> None:
        """A user's first time blocked is kept while the user has a block or
        a planned change, so a block found again keeps its first time."""
        now = self.clock.now()
        blocked = {user for user, _ in self.blocked}
        for user in blocked:
            self.blocked_since.setdefault(user, now)
        if not plan.evaluated:
            return
        keep = blocked | self._planned_users(plan)
        for user in [u for u in self.blocked_since if u not in keep]:
            if self._flags_known(self.copy.logins_naming(user)):
                del self.blocked_since[user]

    def _update_due_disables(self, plan: AccountPlan) -> None:
        now = self.clock.now()
        due = {c.login for c in plan.disables}
        for login in due:
            self.disable_due_since.setdefault(login, now)
        for login in [l for l in self.disable_due_since if l not in due]:
            if self.copy.known_flags(login) is not None:
                del self.disable_due_since[login]

    def _forget_failures(self, plan: AccountPlan) -> None:
        """Counted failures of a change that the plan no longer holds; an
        enable's only once its account's flags are known."""
        planned = {
            (c.action, c.subject)
            for c in (*plan.disables, *plan.enables, *plan.creates, *plan.held_creates)
        }
        for action, subject in list(self.account_failures):
            if (action, subject) in planned or (
                action is AccountAction.ENABLE
                and self.copy.known_flags(subject) is None
            ):
                continue
            del self.account_failures[(action, subject)]

    def _account_change(self, change: AccountChange) -> bool:
        """Apply one account item; return whether it sent XNAT a request.
        While an auth-link read has failed, every queued create item is
        dropped unreported; the next Keycloak check plans them again as
        held."""
        if change.action is AccountAction.CREATE and not creates_allowed(self.copy):
            self.queue = [
                i
                for i in self.queue
                if i.account is None or i.account.action is not AccountAction.CREATE
            ]
            return False
        if change.action is AccountAction.CREATE and self.copy.logins_naming(
            change.user
        ):
            return False
        reads_settings = not self._settings_read()
        if reads_settings and not self._read_protected(account=change):
            return True
        try:
            result = self.executor.apply_account(change, self._protected())
        except Unavailable as exc:
            if exc.service == XNAT and exc.call in ACCOUNT_WRITES:
                unknown = AccountResult(
                    Outcome.FAILED,
                    failure=OUTCOME_UNKNOWN,
                    status=exc.status,
                )
                self._account_result(change, unknown)
            raise
        if result.keycloak_read:
            self.streak[KEYCLOAK] = 0
        self._account_result(change, result)
        if result.error is not None and not isinstance(
            result.error, (RequestFailed, BadResponse)
        ):
            raise result.error
        return reads_settings or result.xnat_sent

    def _account_result(self, change: AccountChange, result: AccountResult) -> None:
        """Record what one account item found, then report it."""
        now = self.clock.now()
        if result.retry_links:
            self.copy.read_links_again(result.retry_links)
            self.last_attempt[("links", result.retry_links)] = now
        report_account_change(self.metrics, self.states, change, result)
        subject = (change.action, change.subject)
        if result.outcome in (Outcome.APPLIED, Outcome.DROPPED, Outcome.BLOCKED):
            self.account_failures.pop(subject, None)
            if change.action is AccountAction.DISABLE:
                self.disable_due_since.pop(change.login, None)
        if result.outcome is Outcome.BLOCKED:
            assert result.blocked is not None
            self._block(change, result.blocked, result.users, result.status)
        if result.counted:
            self._count_failure(change, now)

    def _count_failure(self, change: AccountChange, now: float) -> None:
        """At the limit within the window the change's users are blocked."""
        subject = (change.action, change.subject)
        window = self.tuning.account_failure_window
        times = [t for t in self.account_failures.get(subject, []) if now - t <= window]
        times.append(now)
        if len(times) < self.tuning.account_failures_before_block:
            self.account_failures[subject] = times
            return
        self.account_failures.pop(subject, None)
        self._block(change, BlockReason.REPEATED_FAILURE, change.users)

    def _block(
        self,
        change: AccountChange,
        reason: BlockReason,
        enable_users: frozenset[str],
        status: int = 0,
    ) -> None:
        """Block the create's user, or `enable_users` on the enable's
        account; the retry key is computed after the item's reads were
        recorded."""
        assert self.result is not None
        now = self.clock.now()
        users = (
            (change.user,)
            if change.action is AccountAction.CREATE
            else sorted(enable_users)
        )
        for user in users:
            key = retry_key(
                change.action,
                user,
                change.login,
                self.result.facts,
                self.copy,
                self._protected(),
                self.refreshes,
            )
            self.blocked[(user, change.login)] = Blocked(change.action, reason, key)
            self.blocked_since.setdefault(user, now)
            report_block(self.states, user, change.login, reason, False, status)

    def _change(self, change: Change) -> None:
        if not self._settings_read() and not self._read_protected(change):
            return
        assert self.result is not None
        check = next(c for c in self.result.checks if c.mapping.role == change.role)
        require_enabled = (
            change.action is Action.GRANT and self.account_mode is AccountSyncMode.LIVE
        )
        try:
            result = self.executor.apply(
                change, check, self._protected(), require_enabled
            )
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

    def _read_protected(
        self, change: Change | None = None, account: AccountChange | None = None
    ) -> bool:
        """Read both protected settings once per check; on failure, drop every
        queued change and account item until the next check. A check with a
        dry-run mapping reads them before its holder reads, so that a dry-run
        plan leaves out the accounts that the settings name."""
        queued = [i.change for i in self.queue if i.change is not None]
        dropped = [change, *queued] if change is not None else queued
        queued_accounts = [i.account for i in self.queue if i.account is not None]
        accounts = (
            [account, *queued_accounts] if account is not None else queued_accounts
        )
        before = self.copy.protected_settings
        try:
            result = self.executor.protected()
        except Exception as exc:
            if isinstance(exc, Unavailable) and self._counted(exc):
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
                dropped=len(dropped) + len(accounts),
            )
            for action, role in sorted({(c.action.value, c.role) for c in dropped}):
                self.metrics.change_failures.labels(
                    action, role, "protected_unreadable"
                ).inc()
            for action in sorted({c.action.value for c in accounts}):
                self.metrics.account_change_failures.labels(
                    action, "protected_unreadable"
                ).inc()
            self._drop_changes()
            return False
        self.protected_read = True
        self.states.retain("protected", set())
        if self.account_mode is AccountSyncMode.DRY_RUN or (
            self.account_mode is AccountSyncMode.LIVE
            and self.copy.protected_settings != before
        ):
            self._plan_accounts()
        return True

    def _drop_changes(self) -> None:
        self.queue = [i for i in self.queue if i.change is None and i.account is None]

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

    def _list_step_failed(
        self, read: FullRead, kind: StepKind, status: int, count: bool = True
    ) -> None:
        if count:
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
        self.refreshes += 1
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

    def _counted(self, exc: Unavailable) -> bool:
        """A failure that starts or continues the back-off is not counted as
        a failed read: the back-off gauge reports the outage."""
        return self.streak[exc.service] + 1 < FAILURES_BEFORE_BACKOFF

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

    def _account_snapshot(self, now: float) -> dict[str, object]:
        """The Snapshot fields of account sync; live-only and dry-run-only
        gauges stay None in the other mode, and the dry-run counts stay None
        until a plan is made with the account flags known."""
        if self.account_mode is AccountSyncMode.OFF:
            return {}
        plan = self.account_plan or AccountPlan()
        changes = (*plan.disables, *plan.enables, *plan.creates)
        flags_unknown = {
            key
            for key in self.states.current
            if key[0] in ("account_planned", "account_failed")
            and key[1] != AccountAction.CREATE.value
            and self.copy.known_flags(key[2]) is None
        }
        self.states.retain(
            "account_planned",
            {account_planned_key(c) for c in changes} | flags_unknown,
        )
        self.states.retain(
            "account_failed", {account_failed_key(c) for c in changes} | flags_unknown
        )
        self.states.retain("blocked", {blocked_key(u, l) for u, l in self.blocked})
        fields: dict[str, object] = {
            "approval_groups_unread": (
                None
                if self.result is None
                else tuple(
                    g for g in APPROVAL_GROUPS if g not in self.result.facts.members
                )
            )
        }
        if self.account_mode is AccountSyncMode.DRY_RUN:
            fields["planned_accounts"] = (
                {
                    a.value: sum(1 for c in changes if c.action is a)
                    for a in AccountAction
                }
                if self.account_plan_flags_known
                else None
            )
            return fields
        users: dict[str, set[str]] = {r.value: set() for r in BlockReason}
        for (user, _), block in self.blocked.items():
            users[block.reason].add(user)
        fields["blocked"] = {reason: len(u) for reason, u in users.items()}
        fields["oldest_blocked_age"] = now - min(
            self.blocked_since.values(), default=now
        )
        fields["oldest_due_disable_age"] = now - min(
            self.disable_due_since.values(), default=now
        )
        return fields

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
            **self._account_snapshot(now),
        )

    def _mapping(self, role: str) -> RoleMapping:
        return next(m for m in self.mappings if m.role == role)
