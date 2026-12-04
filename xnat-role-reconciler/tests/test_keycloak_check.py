"""One Keycloak check against the fake."""

import pytest

from conftest import ADMIN, FORMS, mapping
from scout_xnat_role_reconciler.errors import Unavailable
from scout_xnat_role_reconciler.keycloak_check import needed_groups, run_check
from scout_xnat_role_reconciler.model import SCOUT_ADMIN, SCOUT_USER, SkipReason

USERS = mapping(SCOUT_USER, "CustomFormUser")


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
    result = run_check(kc, (ADMIN, FORMS), ())
    assert [(c.mapping.role, c.skip, c.counted) for c in result.checks] == [
        ("Administrator", None, {"boss"}),
        ("CustomFormManager", None, {"ann"}),
    ]
    assert result.facts.disabled == {"dis"}


def test_distinct_groups_read_once(world, kc):
    """Two mappings on one group read the group once."""
    run_check(kc, (FORMS, mapping(FORMS.group, "Other")), ())
    assert world.kc.calls(f"/groups/{world.kc.groups[FORMS.group]}/members") == 1


def test_retiring_mapping_reads_no_group(world, kc):
    retiring = mapping(FORMS.group, FORMS.role, retire=True)
    result = run_check(kc, (retiring,), ())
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
    result = run_check(kc, (ADMIN, FORMS), ())
    assert [c.skip for c in result.checks] == [None, expected]


def test_scout_admin_problem_skips_no_scout_user_mapping(world, kc):
    world.kc.drop_group(SCOUT_ADMIN)
    result = run_check(kc, (ADMIN, USERS, FORMS), ())
    assert [c.skip for c in result.checks] == [
        SkipReason.GROUP_MISSING,
        None,
        SkipReason.APPROVAL_GROUP_UNAVAILABLE,
    ]
    assert result.checks[1].counted == {"ann"}


def test_read_failure_status_recorded(world, kc):
    world.kc.faults.add("GET", f"/groups/{world.kc.groups[FORMS.group]}/members", 500)
    assert run_check(kc, (FORMS,), ()).read_failures == {FORMS.group: 500}


def test_recreated_group_found_by_path(world, kc):
    world.kc.drop_group(FORMS.group)
    world.kc.add_group(FORMS.group)
    result = run_check(kc, (FORMS,), ())
    assert result.checks[0].skip is None and result.checks[0].counted == frozenset()


def test_top_level_failure_raises(world, kc):
    world.kc.faults.add("GET", "/groups$", 503)
    with pytest.raises(Unavailable):
        run_check(kc, (ADMIN,), ())


def test_skipped_mapping_looks_up_unclassified_linked_users(world, kc):
    """A skipped mapping can still remove for disabled or deleted users."""
    world.kc.drop_group(SCOUT_USER)
    world.kc.add_user("off", enabled=False)
    world.kc.add_user("bad")
    world.kc.add_user("fine")
    world.kc.faults.add("GET", "/users$", 500)
    result = run_check(kc, (FORMS,), ("ann", "off", "gone", "dis", "bad", "fine"))
    assert (result.facts.missing, result.facts.disabled) == ({"gone"}, {"dis", "off"})
    assert result.lookup_failures == {"bad"}
    assert world.kc.calls("/users") >= 3


def test_lookup_reads_no_groups_of_the_user(world, kc):
    """One request per looked-up user."""
    world.kc.drop_group(SCOUT_USER)
    world.kc.add_user("off", enabled=False)
    before = world.kc.calls("/users")
    run_check(kc, (FORMS,), ("off", "gone"))
    assert world.kc.calls("/users") - before == 2


def test_no_lookups_without_a_skip(world, kc):
    run_check(kc, (FORMS,), ("gone",))
    assert world.kc.calls("/users") == 0


def test_unavailable_group_read_skips_only_its_mapping(world, kc):
    """Requirement 9: one group's timeout or 502-504 stops only that mapping."""
    world.kc.faults.add("GET", f"/groups/{world.kc.groups[FORMS.group]}/members", 503)
    result = run_check(kc, (ADMIN, FORMS), ())
    assert [c.skip for c in result.checks] == [None, SkipReason.GROUP_READ_FAILED]
    assert result.read_failures == {FORMS.group: 503}
    assert result.checks[0].counted == {"boss"}


def test_every_group_read_unavailable_raises(world, kc):
    world.kc.faults.add("GET", "/members", 503, times=10)
    with pytest.raises(Unavailable):
        run_check(kc, (ADMIN, FORMS), ())


def test_unavailable_lookup_fails_the_remaining_users(world, kc):
    world.kc.drop_group(SCOUT_USER)
    world.kc.faults.add("GET", "/users$", 503)
    result = run_check(kc, (FORMS,), ("gone", "off", "zed"))
    assert result.lookup_failures == {"gone", "off", "zed"}
    assert world.kc.calls("/users") == 1
