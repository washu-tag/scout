"""One Keycloak check against the fake."""

from dataclasses import replace

import pytest

from conftest import ADMIN, FORMS, OWN, copy_with, flags, mapping
from scout_xnat_role_reconciler.account_rules import plan_accounts, profile_digest
from scout_xnat_role_reconciler.errors import Unavailable
from scout_xnat_role_reconciler.executor import Executor
from scout_xnat_role_reconciler.keycloak_check import needed_groups, run_check
from scout_xnat_role_reconciler.model import (
    SCOUT_ADMIN,
    SCOUT_USER,
    AccountAction,
    AccountChange,
    KcMember,
    Outcome,
    SkipReason,
)
from scout_xnat_role_reconciler.rules import protected_logins

USERS = mapping(SCOUT_USER, "CustomFormUser")


def NO_LIMIT():
    return False


@pytest.fixture
def kc(world):
    world.kc.add_group(FORMS.group)
    world.kc.add_user("ann", SCOUT_USER, FORMS.group)
    world.kc.add_user("boss", SCOUT_ADMIN)
    world.kc.add_user("dis", SCOUT_USER, FORMS.group, enabled=False)
    return world.kc_client()


@pytest.mark.parametrize(
    ("mappings", "expected"),
    [
        ((ADMIN,), {SCOUT_ADMIN}),
        ((ADMIN, FORMS), {SCOUT_ADMIN, SCOUT_USER, FORMS.group}),
        ((USERS,), {SCOUT_USER}),
        ((ADMIN, USERS), {SCOUT_ADMIN, SCOUT_USER}),
        ((mapping(retire=True),), set()),
        ((), set()),
    ],
    ids=[
        "default-only-scout-admin",
        "approval-groups-when-needed",
        "scout-user-only",
        "both-approval-groups",
        "retiring-reads-nothing",
        "empty",
    ],
)
def test_needed_groups(mappings, expected):
    assert needed_groups(mappings) == expected


def test_counted_members_and_disabled(world, kc):
    result = run_check(kc, NO_LIMIT, (ADMIN, FORMS), ())
    assert [(c.mapping.role, c.skip, c.counted) for c in result.checks] == [
        ("Administrator", None, {"boss"}),
        ("CustomFormManager", None, {"ann"}),
    ]
    assert result.facts.disabled == {"dis"}


def test_distinct_groups_read_once(world, kc):
    """Two mappings on one group read the group once."""
    run_check(kc, NO_LIMIT, (FORMS, mapping(FORMS.group, "Other")), ())
    assert world.kc.calls(f"/groups/{world.kc.groups[FORMS.group]}/members") == 1


def test_retiring_mapping_reads_no_group(world, kc):
    retiring = mapping(FORMS.group, FORMS.role, retire=True)
    result = run_check(kc, NO_LIMIT, (retiring,), ())
    assert result.checks[0].skip is None and world.kc.calls("/members") == 0


@pytest.mark.parametrize(
    ("change", "expected"),
    [
        (lambda kc: kc.drop_group(FORMS.group), SkipReason.GROUP_MISSING),
        (
            lambda kc: kc.faults.add(
                "GET", f"/groups/{kc.groups[FORMS.group]}/members", 500
            ),
            SkipReason.GROUP_READ_FAILED,
        ),
        (lambda kc: kc.drop_group(SCOUT_USER), SkipReason.APPROVAL_GROUP_UNAVAILABLE),
    ],
    ids=["group-deleted", "group-read-failed", "scout-user-missing"],
)
def test_skips(world, kc, change, expected):
    change(world.kc)
    result = run_check(kc, NO_LIMIT, (ADMIN, FORMS), ())
    assert [c.skip for c in result.checks] == [None, expected]


def test_scout_admin_problem_skips_no_scout_user_mapping(world, kc):
    world.kc.drop_group(SCOUT_ADMIN)
    result = run_check(kc, NO_LIMIT, (ADMIN, USERS, FORMS), ())
    assert [c.skip for c in result.checks] == [
        SkipReason.GROUP_MISSING,
        None,
        SkipReason.APPROVAL_GROUP_UNAVAILABLE,
    ]
    assert result.checks[1].counted == {"ann"}


def test_read_failure_status_recorded(world, kc):
    world.kc.faults.add("GET", f"/groups/{world.kc.groups[FORMS.group]}/members", 500)
    assert run_check(kc, NO_LIMIT, (FORMS,), ()).read_failures == {FORMS.group: 500}


def test_recreated_group_found_by_path(world, kc):
    world.kc.drop_group(FORMS.group)
    world.kc.add_group(FORMS.group)
    result = run_check(kc, NO_LIMIT, (FORMS,), ())
    assert result.checks[0].skip is None and result.checks[0].counted == frozenset()


def test_top_level_failure_raises(world, kc):
    world.kc.faults.add("GET", "/groups$", 503)
    with pytest.raises(Unavailable):
        run_check(kc, NO_LIMIT, (ADMIN,), ())


def test_skipped_mapping_looks_up_unclassified_linked_users(world, kc):
    """A skipped mapping can still remove for disabled or deleted users."""
    world.kc.drop_group(SCOUT_USER)
    world.kc.add_user("off", enabled=False)
    world.kc.add_user("bad")
    world.kc.add_user("fine")
    world.kc.faults.add("GET", "/users$", 500)
    result = run_check(
        kc, NO_LIMIT, (FORMS,), ("ann", "off", "gone", "dis", "bad", "fine")
    )
    assert (result.facts.missing, result.facts.disabled) == ({"gone"}, {"dis", "off"})
    assert result.lookup_failures == {"bad"}
    assert world.kc.calls("/users") >= 3


def test_lookup_reads_no_groups_of_the_user(world, kc):
    """One request per looked-up user."""
    world.kc.drop_group(SCOUT_USER)
    world.kc.add_user("off", enabled=False)
    before = world.kc.calls("/users")
    run_check(kc, NO_LIMIT, (FORMS,), ("off", "gone"))
    assert world.kc.calls("/users") - before == 2


def test_no_lookups_without_a_skip(world, kc):
    run_check(kc, NO_LIMIT, (FORMS,), ("gone",))
    assert world.kc.calls("/users") == 0


def test_unavailable_group_read_skips_only_its_mapping(world, kc):
    """Requirement 9: one group's timeout or 502-504 stops only that mapping."""
    world.kc.faults.add("GET", f"/groups/{world.kc.groups[FORMS.group]}/members", 503)
    result = run_check(kc, NO_LIMIT, (ADMIN, FORMS), ())
    assert [c.skip for c in result.checks] == [None, SkipReason.GROUP_READ_FAILED]
    assert result.read_failures == {FORMS.group: 503}
    assert result.checks[0].counted == {"boss"}


def test_every_group_read_unavailable_raises(world, kc):
    world.kc.faults.add("GET", "/members", 503, times=10)
    with pytest.raises(Unavailable):
        run_check(kc, NO_LIMIT, (ADMIN, FORMS), ())


def test_unavailable_lookup_fails_the_remaining_users(world, kc):
    world.kc.drop_group(SCOUT_USER)
    world.kc.faults.add("GET", "/users$", 503)
    result = run_check(kc, NO_LIMIT, (FORMS,), ("gone", "off", "zed"))
    assert result.lookup_failures == {"gone", "off", "zed"}
    assert world.kc.calls("/users") == 1


def _expire_after(calls):
    """A time limit that passes once `calls` requests have been made."""
    count = {"n": 0}

    def expired():
        count["n"] += 1
        return count["n"] > calls

    return expired


def test_time_limit_before_the_first_lookup_keeps_the_resume_point(world, kc):
    result = run_check(kc, lambda: True, (FORMS,), ("u1", "u2", "u3"), "u2")
    assert world.kc.calls("/users") == 0
    assert result.lookup_failures == {"u1", "u2", "u3"}
    assert result.lookup_resume == "u2"


def test_unavailable_first_lookup_keeps_the_resume_point(world, kc):
    world.kc.drop_group(SCOUT_USER)
    world.kc.faults.add("GET", "/users$", 503)
    result = run_check(kc, NO_LIMIT, (FORMS,), ("u1", "u2", "u3"), "u2")
    assert result.lookup_failures == {"u1", "u2", "u3"}
    assert result.lookup_resume == "u2"


def test_unavailable_lookup_resumes_after_the_last_user_looked_up(world, kc):
    world.kc.drop_group(SCOUT_USER)
    before = world.kc.calls("/users")

    def keycloak_goes_down_after_one_lookup():
        if world.kc.calls("/users") - before == 1 and not world.kc.faults.rules:
            world.kc.faults.add("GET", "/users$", 503)
        return False

    result = run_check(
        kc, keycloak_goes_down_after_one_lookup, (FORMS,), ("u1", "u2", "u3")
    )
    assert result.lookup_failures == {"u2", "u3"}
    assert result.lookup_resume == "u1"


def test_time_limit_ends_lookups_as_failed_lookups(world, kc):
    world.kc.drop_group(SCOUT_USER)
    world.kc.add_user("off", enabled=False)
    before = world.kc.calls("/users")
    result = run_check(
        kc,
        lambda: world.kc.calls("/users") - before >= 1,
        (FORMS,),
        ("gone", "off", "zed"),
    )
    assert world.kc.calls("/users") - before == 1
    assert result.facts.missing == {"gone"}
    assert result.lookup_failures == {"off", "zed"}


def test_time_limit_skips_the_unread_groups(world, kc):
    result = run_check(kc, _expire_after(2), (ADMIN, FORMS), ())
    assert world.kc.calls(f"/groups/{world.kc.groups[SCOUT_USER]}/members") == 0
    assert result.read_failures == {SCOUT_USER: 0}
    assert result.checks[0].skip is None
    assert result.checks[1].skip is SkipReason.APPROVAL_GROUP_UNAVAILABLE


def test_lookups_resume_where_the_time_limit_stopped_them(world, kc):
    """A site that always hits the limit still reaches every user in turn."""
    world.kc.drop_group(SCOUT_USER)
    users = ("u1", "u2", "u3")
    looked_up = []
    resume = ""
    for _ in range(3):
        before = len(world.kc.log)
        result = run_check(
            kc,
            lambda: sum(1 for _, p in world.kc.log[before:] if p.endswith("/users"))
            >= 1,
            (FORMS,),
            users,
            resume,
        )
        looked_up += sorted(set(users) - result.lookup_failures)
        resume = result.lookup_resume
    assert looked_up == ["u1", "u2", "u3"]


def test_complete_lookups_start_from_the_first_user_next_time(world, kc):
    world.kc.drop_group(SCOUT_USER)
    result = run_check(kc, NO_LIMIT, (FORMS,), ("u1", "u2"), "u1")
    assert result.lookup_failures == frozenset() and result.lookup_resume == ""


# --- account sync -------------------------------------------------------------


def group_reads(world) -> list[str]:
    """The groups whose members were read, in order."""
    path_of = {gid: path for path, gid in world.kc.groups.items()}
    return [
        path_of[p.split("/")[-2]] for _, p in world.kc.log if p.endswith("/members")
    ]


def kc_member(world, user: str) -> KcMember:
    u = world.kc.users[user]
    return KcMember(
        u.enabled, u.created, *profile_digest(u.first_name, u.last_name, u.email)
    )


@pytest.mark.parametrize(
    ("mappings", "account_sync", "setup", "expected"),
    [
        pytest.param(
            (ADMIN,), True, None, [SCOUT_ADMIN, SCOUT_USER], id="both-approval-groups"
        ),
        pytest.param((ADMIN,), False, None, [SCOUT_ADMIN], id="off-reads-as-before"),
        pytest.param(
            (FORMS,),
            True,
            None,
            [FORMS.group, SCOUT_ADMIN, SCOUT_USER],
            id="mapping-needs-both-same-order",
        ),
        pytest.param(
            (mapping(SCOUT_USER, "U"),),
            True,
            None,
            [SCOUT_USER, SCOUT_ADMIN],
            id="mapping-groups-first",
        ),
        pytest.param(
            (mapping(retire=True),),
            True,
            None,
            [SCOUT_ADMIN, SCOUT_USER],
            id="retiring-mapping-still-both",
        ),
        pytest.param(
            (ADMIN,),
            True,
            lambda kc: kc.drop_group(SCOUT_USER),
            [SCOUT_ADMIN],
            id="missing-group-not-read",
        ),
    ],
)
def test_read_order(world, kc, mappings, account_sync, setup, expected):
    if setup:
        setup(world.kc)
    run_check(kc, NO_LIMIT, mappings, (), account_sync=account_sync)
    assert group_reads(world) == expected


@pytest.mark.parametrize(
    ("mappings", "expected"),
    [
        pytest.param((ADMIN,), {SCOUT_ADMIN, SCOUT_USER}, id="adds-scout-user"),
        pytest.param((), {SCOUT_ADMIN, SCOUT_USER}, id="no-mapping"),
        pytest.param(
            (FORMS,), {FORMS.group, SCOUT_ADMIN, SCOUT_USER}, id="other-group"
        ),
    ],
)
def test_needed_groups_with_account_sync(mappings, expected):
    assert needed_groups(mappings, account_sync=True) == expected


@pytest.mark.parametrize(
    ("account_sync", "failed", "expected_members"),
    [
        pytest.param(True, None, ["ann", "boss", "dis"], id="both-approval-groups"),
        pytest.param(False, None, [], id="off-reads-no-rows"),
        pytest.param(True, SCOUT_USER, ["boss"], id="failed-group-absent"),
    ],
)
def test_approval_members(world, kc, account_sync, failed, expected_members):
    """Only approval-group members, from the same read as `members`; a
    forms-only member is not one."""
    world.kc.add_user("fo", FORMS.group)
    if failed:
        world.kc.faults.add("GET", f"/groups/{world.kc.groups[failed]}/members", 500)
    result = run_check(kc, NO_LIMIT, (FORMS,), (), account_sync=account_sync)
    facts = result.facts
    assert (dict(facts.approval_members), facts.disabled, sorted(facts.members)) == (
        {u: kc_member(world, u) for u in expected_members},
        frozenset({"dis"}),
        sorted({FORMS.group, SCOUT_ADMIN, SCOUT_USER} - {failed}),
    )


def test_limit_during_approval_only_read(world, kc):
    """The limit runs out after the mapping's group: only the approval group
    that account sync alone needs is unread, and no mapping is skipped."""
    result = run_check(kc, _expire_after(1), (ADMIN,), (), account_sync=True)
    assert (
        group_reads(world),
        dict(result.read_failures),
        [c.skip for c in result.checks],
        sorted(result.facts.approval_members),
    ) == ([SCOUT_ADMIN], {SCOUT_USER: 0}, [None], ["boss"])


def test_member_pages_shift_during_read(world):
    """Keycloak pages by offset: a page-1 member removed before page 2 moves
    a later member onto page 1, so the read misses that member, and the
    disable planned for the missed member is dropped at its live read."""
    world.tuning = replace(world.tuning, member_page_size=2)
    for user in ("a", "b", "c", "d"):
        world.kc.add_user(user, SCOUT_USER)
    world.kc.before(
        "GET", r"/members\?.*first=2", lambda: world.kc.leave("a", SCOUT_USER)
    )
    kc = world.kc_client()
    world.xnat.add("c", user="c")
    result = run_check(kc, NO_LIMIT, (ADMIN,), (), account_sync=True)
    copy = copy_with(
        links={"c": {"c"}},
        flags={"c": flags()},
        protected=protected_logins((), OWN),
    )
    plan = plan_accounts(result.facts, copy, copy.protected_settings, {}, 1)
    missed = AccountChange(AccountAction.DISABLE, "c", users=frozenset({"c"}))
    live = Executor(world.xnat_client(), kc, copy).apply_account(
        missed, copy.protected_settings
    )
    assert (result.facts.members[SCOUT_USER], plan.disables, live.outcome) == (
        frozenset({"a", "b", "d"}),
        (missed,),
        Outcome.DROPPED,
    )
