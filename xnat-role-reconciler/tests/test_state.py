"""The in-memory copy and the full-read stages."""

import pytest

from conftest import copy_with, flags
from scout_xnat_role_reconciler.state import (
    FullRead,
    FullReadKind,
    InMemoryCopy,
    Step,
    StepKind,
)


class TestCopy:
    def test_unread_vs_empty_links_and_index(self):
        copy = InMemoryCopy()
        assert copy.links.get("a") is None
        copy.set_links("a", frozenset({"ann"}))
        copy.set_links("b", frozenset())
        assert copy.logins_naming("ann") == {"a"}
        assert copy.links["b"] == frozenset()
        copy.set_links("a", frozenset({"bob"}))
        assert copy.logins_naming("ann") == frozenset()
        assert copy.logins_naming("bob") == {"a"}

    def test_unreadable_login_has_no_links(self):
        copy = copy_with(links={"x": {"ann"}})
        copy.mark_unreadable("x")
        assert ("x" in copy.links, copy.unreadable, copy.logins_naming("ann")) == (
            False,
            {"x"},
            frozenset(),
        )
        copy.mark_unreadable("y")
        copy.set_links("x", frozenset())
        assert copy.unreadable == {"y"}

    def test_set_role_only_on_read_holder_lists(self):
        copy = copy_with(holders={"R": {"a"}})
        copy.set_role("b", "R", True)
        copy.set_role("a", "R", False)
        copy.set_role("a", "Unread", True)
        assert copy.holders == {"R": {"b"}}

    def test_replace_logins_deletes_absent_accounts(self):
        copy = copy_with(
            holders={"R": {"h"}},
            links={"gone": {"ann"}, "kept": {"bob"}},
            unreadable={"1x", "2x"},
        )
        copy.link_read_failed("gone2")
        copy.replace_logins(frozenset({"kept", "1x"}))
        assert set(copy.links) == {"kept"}
        assert copy.logins == {"kept", "1x", "h"}
        assert copy.unreadable == {"1x"} and copy.link_retry == set()
        assert copy.logins_naming("ann") == frozenset()

    def test_replace_logins_keeps_the_other_login_of_the_same_user(self):
        copy = copy_with(links={"gone": {"ann"}, "kept": {"ann"}})
        copy.replace_logins(frozenset({"kept"}))
        assert copy.logins_naming("ann") == {"kept"}

    def test_replace_logins_keeps_accounts_read_after_the_login_list(self):
        """An account created during a daily refresh is kept."""
        copy = copy_with(links={"old": {"ann"}})
        copy.start_login_read()
        copy.set_links("new", frozenset({"bob"}))
        copy.replace_logins(frozenset())
        assert set(copy.links) == {"new"}
        copy.replace_logins(frozenset())
        assert copy.links == {}

    def test_link_retry_cleared_by_a_read_or_unreadable(self):
        copy = InMemoryCopy()
        for login in ("a", "b"):
            copy.link_read_failed(login)
        copy.set_links("a", frozenset())
        copy.mark_unreadable("b")
        assert copy.link_retry == set()


def drive(read: FullRead, copy: InMemoryCopy, logins=frozenset()) -> list[Step]:
    steps = []
    while (step := read.current(0)) is not None:
        steps.append(step)
        if step.kind is StepKind.HOLDERS:
            copy.set_holders(step.name, frozenset({"h1", "1bad"}))
        read.done(copy, logins if step.kind is StepKind.LOGINS else frozenset())
    assert read.finished and read.due_at() is None
    return steps


def test_full_read_stages_in_order():
    copy = InMemoryCopy()
    read = FullRead(FullReadKind.STARTUP_FILL, ("R",), started=0)
    steps = drive(read, copy, frozenset({"h1", "other", "2bad"}))
    assert steps == [
        Step(StepKind.ROLES),
        Step(StepKind.PROTECTED),
        Step(StepKind.HOLDERS, "R"),
        Step(StepKind.LINKS, "h1"),
        Step(StepKind.LOGINS),
        Step(StepKind.LINKS, "other"),
    ]
    assert copy.unreadable == {"1bad", "2bad"}
    assert read.logins == {"h1", "other", "2bad"}


def test_stage_two_empty_goes_straight_to_logins():
    read = FullRead(FullReadKind.DAILY_REFRESH, (), started=0)
    assert drive(read, InMemoryCopy()) == [
        Step(StepKind.ROLES),
        Step(StepKind.PROTECTED),
        Step(StepKind.LOGINS),
    ]


def test_failed_holder_list_drops_out_and_other_lists_wait_for_retry():
    """A failing holder list blocks neither the other roles nor the full read;
    the worker's holder read at each Keycloak check reads it again."""
    copy = InMemoryCopy()
    read = FullRead(FullReadKind.STARTUP_FILL, ("A", "B"), started=0)
    read.done(copy)
    assert read.current(5) == Step(StepKind.PROTECTED)
    read.list_failed(now=5, first_retry=60, list_retry=900, copy=copy)
    assert read.current(10) == Step(StepKind.HOLDERS, "A")
    read.list_failed(now=10, first_retry=60, list_retry=900, copy=copy)
    assert (read.due_at(), read.failed) == (0.0, [Step(StepKind.PROTECTED)])
    assert read.current(20) == Step(StepKind.HOLDERS, "B")
    copy.set_holders("B", frozenset({"b1"}))
    read.done(copy)
    assert read.current(30) == Step(StepKind.LINKS, "b1")
    read.done(copy)
    assert read.current(35) == Step(StepKind.LOGINS)
    read.list_failed(now=40, first_retry=60, list_retry=900, copy=copy)
    assert (read.current(50), read.due_at(), read.finished) == (None, 65, False)
    assert read.current(65) == Step(StepKind.PROTECTED)
    read.done(copy)
    assert read.current(910) == Step(StepKind.LOGINS)
    read.done(copy, frozenset({"a1", "b1"}))
    assert read.current(920) == Step(StepKind.LINKS, "a1")
    read.done(copy)
    assert read.finished


def test_failed_list_retried_before_the_remaining_account_reads():
    """The retry does not wait for the whole queue."""
    copy = InMemoryCopy()
    read = FullRead(FullReadKind.STARTUP_FILL, ("A",), started=0)
    read.done(copy)
    assert read.current(10) == Step(StepKind.PROTECTED)
    read.list_failed(now=10, first_retry=60, list_retry=900, copy=copy)
    read.done(copy)
    read.done(copy, frozenset({"l1", "l2", "l3"}))
    assert read.current(20) == Step(StepKind.LINKS, "l1")
    read.done(copy)
    assert read.current(70) == Step(StepKind.PROTECTED)
    read.done(copy)
    assert read.current(71) == Step(StepKind.LINKS, "l2")


def test_list_retry_doubles_up_to_list_retry():
    copy = InMemoryCopy()
    read = FullRead(FullReadKind.STARTUP_FILL, (), started=0)
    read.done(copy)
    now, delays = 0.0, []
    for _ in range(6):
        assert read.current(now) == Step(StepKind.PROTECTED)
        read.list_failed(now=now, first_retry=60, list_retry=900, copy=copy)
        if read.current(now) == Step(StepKind.LOGINS):
            read.done(copy, frozenset())
        assert read.current(now) is None
        delays.append(read.due_at() - now)
        now = read.due_at()
    assert delays == [60, 120, 240, 480, 900, 900]


def test_list_retry_stays_at_list_retry_after_many_rounds():
    """A list that keeps failing for weeks never stops the retries."""
    copy = InMemoryCopy()
    read = FullRead(FullReadKind.STARTUP_FILL, (), started=0.0)
    read.done(copy)
    now = 0.0
    for _ in range(2000):
        assert read.current(now) == Step(StepKind.PROTECTED)
        read.list_failed(now=now, first_retry=60.0, list_retry=900.0, copy=copy)
        if read.current(now) == Step(StepKind.LOGINS):
            read.done(copy, frozenset())
        delay = read.due_at() - now
        now = read.due_at()
    assert delay == 900.0


@pytest.mark.parametrize(
    ("calls", "link_retry", "links_failed"),
    [
        pytest.param(
            [lambda c: c.link_read_failed("a")],
            {"a"},
            {"a"},
            id="link-read-failed-adds-to-both",
        ),
        pytest.param(
            [lambda c: c.read_links_again("a")],
            {"a"},
            set(),
            id="read-links-again-adds-to-retry-only",
        ),
        pytest.param(
            [
                lambda c: c.link_read_failed("a"),
                lambda c: c.link_read_failed("b"),
                lambda c: c.set_links("a", frozenset()),
            ],
            {"b"},
            {"b"},
            id="set-links-clears-both",
        ),
        pytest.param(
            [
                lambda c: c.link_read_failed("a"),
                lambda c: c.link_read_failed("b"),
                lambda c: c.mark_unreadable("a"),
            ],
            {"b"},
            {"b"},
            id="mark-unreadable-clears-both",
        ),
        pytest.param(
            [
                lambda c: c.link_read_failed("a"),
                lambda c: c.link_read_failed("b"),
                lambda c: c.read_links_again("c"),
                lambda c: c.replace_logins(frozenset({"b"})),
            ],
            {"b"},
            {"b"},
            id="replace-logins-narrows-both",
        ),
    ],
)
def test_links_failed(calls, link_retry, links_failed):
    copy = InMemoryCopy()
    for call in calls:
        call(copy)
    assert (copy.link_retry, copy.links_failed) == (link_retry, links_failed)


F, G = flags(), flags(enabled=False)


@pytest.mark.parametrize(
    ("calls", "expected"),
    [
        pytest.param([], (False, {}, None, None), id="never-read"),
        pytest.param(
            [lambda c: c.set_all_flags({"a": F})], (True, {"a": F}, F, None), id="read"
        ),
        pytest.param(
            [lambda c: c.set_all_flags({"a": F}), lambda c: c.set_flags("b", G)],
            (True, {"a": F, "b": G}, F, G),
            id="one-account-after-a-read",
        ),
        pytest.param(
            [lambda c: c.set_flags("b", G)],
            (False, {"b": G}, None, G),
            id="one-account-before-any-read",
        ),
        pytest.param(
            [lambda c: c.set_all_flags({"a": F}), lambda c: c.flags_unknown()],
            (False, {}, None, None),
            id="read-failed",
        ),
        pytest.param(
            [
                lambda c: c.set_all_flags({"a": F}),
                lambda c: c.flags_unknown(),
                lambda c: c.set_flags("b", G),
                lambda c: c.flags_unknown(),
            ],
            (False, {"b": G}, None, G),
            id="live-read-kept-through-failed-reads",
        ),
        pytest.param(
            [
                lambda c: c.set_all_flags({"a": F, "b": G}),
                lambda c: c.replace_logins(frozenset({"b"})),
            ],
            (True, {"b": G}, None, G),
            id="forgotten-login",
        ),
    ],
)
def test_flags(calls, expected):
    copy = InMemoryCopy()
    for call in calls:
        call(copy)
    assert (
        copy.flags_read,
        copy.flags,
        copy.known_flags("a"),
        copy.known_flags("b"),
    ) == expected
