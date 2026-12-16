"""The in-memory copy of XNAT, and the start-up fill / daily refresh that fill it.

An absent key means "not read yet", which is never the same as "read, empty":
a holder whose auth links are unread is neither managed nor local, and an
unread holder list plans nothing.
"""

from collections import deque
from dataclasses import dataclass, field
from enum import StrEnum

from .model import AccountFlags
from .rules import is_valid_login


class InMemoryCopy:
    def __init__(self) -> None:
        self.holders: dict[str, frozenset[str]] = {}
        self.links: dict[str, frozenset[str]] = {}
        self.logins: frozenset[str] = frozenset()
        self.unreadable: set[str] = set()
        self.link_retry: set[str] = set()
        self.links_failed: set[str] = set()
        self.protected_settings: frozenset[str] | None = None
        self.defined_roles: frozenset[str] | None = None
        self.full_read_done = False
        # Account flags from the last read of every account and live reads since.
        self.flags: dict[str, AccountFlags] = {}
        self.flags_read = False
        self._naming: dict[str, set[str]] = {}
        self._linked_since_login_read: set[str] | None = None

    def logins_naming(self, user: str) -> frozenset[str]:
        return frozenset(self._naming.get(user, ()))

    def set_links(self, login: str, users: frozenset[str]) -> None:
        self._unindex(login)
        self.links[login] = users
        self.unreadable.discard(login)
        self.link_retry.discard(login)
        self.links_failed.discard(login)
        self.logins |= {login}
        if self._linked_since_login_read is not None:
            self._linked_since_login_read.add(login)
        for user in users:
            self._naming.setdefault(user, set()).add(login)

    def set_all_flags(self, flags: dict[str, AccountFlags]) -> None:
        self.flags = dict(flags)
        self.flags_read = True

    def flags_unknown(self) -> None:
        """Forget the last successful read of every account's flags; keep the
        flags a live read stored after it (ADR 0049)."""
        if self.flags_read:
            self.flags = {}
        self.flags_read = False

    def set_flags(self, login: str, flags: AccountFlags) -> None:
        self.flags[login] = flags

    def known_flags(self, login: str) -> AccountFlags | None:
        return self.flags.get(login)

    def unread(self, logins: frozenset[str]) -> frozenset[str]:
        """The logins never read: not recorded, not unreadable, not to retry."""
        return logins - self.links.keys() - self.unreadable - self.link_retry

    def link_read_failed(self, login: str) -> None:
        self.link_retry.add(login)
        self.links_failed.add(login)

    def read_links_again(self, login: str) -> None:
        """Read again with no failure: no create waits for this read."""
        self.link_retry.add(login)

    def mark_unreadable(self, login: str) -> None:
        self._unindex(login)
        self.links.pop(login, None)
        self.link_retry.discard(login)
        self.links_failed.discard(login)
        self.unreadable.add(login)

    def set_holders(self, role: str, logins: frozenset[str]) -> None:
        self.holders[role] = logins
        self.logins |= logins

    def set_role(self, login: str, role: str, held: bool) -> None:
        if role in self.holders:
            current = self.holders[role]
            self.holders[role] = current | {login} if held else current - {login}

    def start_login_read(self) -> None:
        self._linked_since_login_read = set()

    def replace_logins(self, logins: frozenset[str]) -> None:
        """Forget accounts absent from `logins`, except those read after it was
        and the holders of a mapped role (XNAT can list a holder that has no
        account)."""
        keep = (
            logins
            | (self._linked_since_login_read or set())
            | frozenset().union(*self.holders.values())
        )
        self._linked_since_login_read = None
        for login in set(self.links) - keep:
            self._unindex(login)
            del self.links[login]
        self.unreadable &= keep
        self.link_retry &= keep
        self.links_failed &= keep
        self.flags = {login: f for login, f in self.flags.items() if login in keep}
        self.logins = keep

    def _unindex(self, login: str) -> None:
        for user in self.links.get(login, ()):
            names = self._naming[user]
            names.discard(login)
            if not names:
                del self._naming[user]


class FullReadKind(StrEnum):
    STARTUP_FILL = "startup_fill"
    DAILY_REFRESH = "daily_refresh"


class StepKind(StrEnum):
    PROTECTED = "protected"
    ROLES = "roles"
    HOLDERS = "holders"
    LINKS = "links"
    LOGINS = "logins"


@dataclass(frozen=True)
class Step:
    kind: StepKind
    name: str = ""


@dataclass
class FullRead:
    """A full read of XNAT in three stages, one request per step.

    Stage 1 reads the defined XNAT site roles, the protected settings and the
    holders; stage 2 the holders' auth links; stage 3 the logins and theirs.

    A failed list request leaves the queue, so one failing list never blocks
    the others. A failed holder list stays out: the worker's next holder
    read after a Keycloak check reads it. Any other failed list (defined roles,
    protected settings, logins) returns to the front after a retry delay that
    starts at `first_retry` and doubles with each round of failures up to
    `list_retry` (each full read starts again at `first_retry`), and the full
    read completes only after it succeeds. A failed
    auth-link read goes to the copy's `link_retry`, which the worker reads
    again as a background read; the full read completes without waiting for it.
    """

    kind: FullReadKind
    roles: tuple[str, ...]
    started: float
    stage: int = 1
    queue: deque[Step] = field(default_factory=deque)
    failed: list[Step] = field(default_factory=list)
    queued_links: set[str] = field(default_factory=set)
    logins: frozenset[str] = frozenset()
    retry_at: float = 0.0
    retry_rounds: int = 0

    def __post_init__(self) -> None:
        self.queue.extend(
            [
                Step(StepKind.ROLES),
                Step(StepKind.PROTECTED),
                *(Step(StepKind.HOLDERS, r) for r in self.roles),
            ]
        )

    @property
    def finished(self) -> bool:
        return self.stage == 3 and not self.queue and not self.failed

    def current(self, now: float) -> Step | None:
        if self.failed and now >= self.retry_at:
            self.queue.extendleft(reversed(self.failed))
            self.failed.clear()
        return self.queue[0] if self.queue else None

    def due_at(self) -> float | None:
        if self.queue:
            return 0.0
        return self.retry_at if self.failed else None

    def list_failed(
        self, now: float, first_retry: float, list_retry: float, copy: InMemoryCopy
    ) -> None:
        step = self.queue.popleft()
        if step.kind is not StepKind.HOLDERS:
            if not self.failed:
                delay = min(list_retry, first_retry * 2**self.retry_rounds)
                self.retry_at = now + delay
                if delay < list_retry:
                    self.retry_rounds += 1
            self.failed.append(step)
        self._advance(copy)

    def done(self, copy: InMemoryCopy, logins: frozenset[str] = frozenset()) -> None:
        step = self.queue.popleft()
        if step.kind is StepKind.LOGINS:
            self.logins = logins
            self._queue_links(logins, copy)
        self._advance(copy)

    def _advance(self, copy: InMemoryCopy) -> None:
        while not self.queue and self.stage < 3:
            self.stage += 1
            if self.stage == 2:
                holders = frozenset().union(
                    *(copy.holders.get(r, frozenset()) for r in self.roles)
                )
                self._queue_links(holders, copy)
            else:
                self.queue.append(Step(StepKind.LOGINS))

    def _queue_links(self, logins: frozenset[str], copy: InMemoryCopy) -> None:
        for login in sorted(logins - self.queued_links):
            self.queued_links.add(login)
            if is_valid_login(login):
                self.queue.append(Step(StepKind.LINKS, login))
            else:
                copy.mark_unreadable(login)
