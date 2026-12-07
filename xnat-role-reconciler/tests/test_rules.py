"""Table tests of every decision in `rules`."""

import re
import time
from pathlib import Path

import pytest

from conftest import ADMIN, FORMS, check, copy_with, facts, grant, mapping, remove
from scout_xnat_role_reconciler import rules
from scout_xnat_role_reconciler.model import (
    APPROVAL_GROUPS,
    SCOUT_ADMIN,
    SCOUT_USER,
    AccountKind,
    LiveUser,
    PendingReason,
    RemovalReason,
    SkipReason,
)

R = RemovalReason
APPROVED = {SCOUT_USER: {"u", "a"}, SCOUT_ADMIN: {"a"}}
USERS = mapping(SCOUT_USER, "CustomFormUser")
PROTECTED = rules.protected_logins((), "own")


@pytest.mark.parametrize(
    ("username", "login", "valid"),
    [
        ("j@d", "j_d", True),
        ("j_d", "j_d", True),
        ("ann.o'neil-x", "ann.o'neil-x", True),
        ("1abc", "1abc", False),
        ("_x", "_x", False),
        ("a" * 65, "a" * 65, False),
    ],
    ids=[
        "at-sign",
        "underscore",
        "allowed-punctuation",
        "leading-digit",
        "leading-underscore",
        "too-long",
    ],
)
def test_derived_login(username, login, valid):
    assert rules.derived_login(username) == login
    assert rules.is_valid_login(login) is valid


def test_protected_logins_case_and_space_insensitive():
    assert rules.protected_logins([" Primary "], "own") == {"admin", "own", "primary"}


@pytest.mark.parametrize(
    ("members", "user", "expected"),
    [
        (APPROVED, "u", True),
        (APPROVED, "x", False),
        ({SCOUT_ADMIN: {"a"}}, "a", True),
        ({SCOUT_ADMIN: {"a"}}, "u", None),
        ({}, "u", None),
    ],
    ids=[
        "in-scout-user",
        "neither",
        "admin-only-readable-member",
        "unknown-without-scout-user",
        "nothing-readable",
    ],
)
def test_approved(members, user, expected):
    assert rules.approved(user, facts(members)) is expected


FORMS_FACTS = {**APPROVED, FORMS.group: {"u", "d", "gone"}}


@pytest.mark.parametrize(
    ("user", "f", "expected"),
    [
        ("gone", facts(FORMS_FACTS, missing={"gone"}), R.USER_MISSING),
        ("d", facts(FORMS_FACTS, disabled={"d"}), R.USER_DISABLED),
        ("x", facts(FORMS_FACTS), R.NOT_MEMBER),
        ("d", facts(FORMS_FACTS), R.NOT_APPROVED),
        ("u", facts(FORMS_FACTS), None),
        ("x", facts(APPROVED), R.NOT_APPROVED),
        ("x", facts({FORMS.group: {"u"}}), R.NOT_MEMBER),
        ("u", facts({SCOUT_USER: {"u"}}), None),
    ],
    ids=[
        "user-missing",
        "disabled",
        "leave-group",
        "offboarded",
        "counted",
        "group-unreadable-no-not-member",
        "approval-unreadable-no-not-approved",
        "nothing-provable",
    ],
)
def test_excluded(user, f, expected):
    assert rules.excluded(user, FORMS, f) is expected


def test_counted_requires_direct_member_enabled_and_approved():
    f = facts({**FORMS_FACTS, SCOUT_ADMIN: {"a"}}, disabled={"d"})
    assert rules.counted(FORMS, f) == {"u"}
    assert rules.counted(FORMS, facts(APPROVED)) == frozenset()


def test_counted_scout_admin_needs_no_scout_user():
    assert rules.counted(ADMIN, facts({SCOUT_ADMIN: {"a"}})) == {"a"}


def test_counted_scout_user_needs_no_scout_admin():
    assert rules.counted(USERS, facts({SCOUT_USER: {"u"}})) == {"u"}


@pytest.mark.parametrize(
    ("m", "existing", "members", "expected"),
    [
        (FORMS, {SCOUT_USER, SCOUT_ADMIN}, APPROVED, SkipReason.GROUP_MISSING),
        (
            FORMS,
            {SCOUT_USER, SCOUT_ADMIN, FORMS.group},
            APPROVED,
            SkipReason.GROUP_READ_FAILED,
        ),
        (
            FORMS,
            {SCOUT_USER, SCOUT_ADMIN, FORMS.group},
            {FORMS.group: set(), SCOUT_ADMIN: set()},
            SkipReason.APPROVAL_GROUP_UNAVAILABLE,
        ),
        (
            FORMS,
            {SCOUT_USER, SCOUT_ADMIN, FORMS.group},
            {FORMS.group: set(), SCOUT_USER: set()},
            SkipReason.APPROVAL_GROUP_UNAVAILABLE,
        ),
        (ADMIN, {SCOUT_ADMIN}, {SCOUT_ADMIN: set()}, None),
        (USERS, {SCOUT_USER}, {SCOUT_USER: set()}, None),
        (FORMS, {SCOUT_USER, SCOUT_ADMIN, FORMS.group}, FORMS_FACTS, None),
    ],
    ids=[
        "group-missing",
        "group-read-failed",
        "scout-user-missing",
        "scout-admin-missing",
        "scout-admin-mapping-needs-only-itself",
        "scout-user-mapping-needs-only-itself",
        "not-skipped",
    ],
)
def test_skip_reason(m, existing, members, expected):
    assert rules.skip_reason(m, frozenset(existing), facts(members)) is expected


def test_readable_groups():
    assert rules.readable_groups(
        FORMS, facts({FORMS.group: set(), SCOUT_USER: set()})
    ) == {
        FORMS.group,
        SCOUT_USER,
    }


@pytest.mark.parametrize(
    ("login", "links", "expected"),
    [
        (" Admin ", frozenset({"x"}), AccountKind.PROTECTED),
        ("acct", None, AccountKind.UNKNOWN),
        ("acct", frozenset(), AccountKind.LOCAL),
        ("acct", frozenset({"x"}), AccountKind.MANAGED),
    ],
    ids=[
        "protected-case-insensitive",
        "unread-links-unknown",
        "local",
        "managed",
    ],
)
def test_account_kind(login, links, expected):
    assert rules.account_kind(login, links, PROTECTED) is expected


@pytest.mark.parametrize(
    ("links", "expected"),
    [
        (set(), False),
        ({"u"}, True),
        ({"u", "v"}, True),
        ({"u", "x"}, False),
        ({"U"}, False),
    ],
    ids=[
        "no-links",
        "one-counted",
        "two-counted",
        "one-not-counted",
        "case-differs",
    ],
)
def test_belongs(links, expected):
    assert rules.belongs(frozenset(links), frozenset({"u", "v"})) is expected


def test_removal_reason_retired_and_sorted_links():
    f = facts(FORMS_FACTS, missing={"gone"}, disabled={"d"})
    assert (
        rules.removal_reason(
            frozenset({"u"}), mapping(FORMS.group, FORMS.role, retire=True), f
        )
        is R.RETIRED
    )
    assert rules.removal_reason(frozenset({"gone", "d"}), FORMS, f) is R.USER_DISABLED
    assert rules.removal_reason(frozenset({"u"}), FORMS, f) is None


class TestPendingReason:
    @pytest.mark.parametrize(
        ("user", "copy", "expected"),
        [
            ("j@d", copy_with(links={"j_d": {"j_d"}}), PendingReason.LOGIN_TAKEN),
            ("j@d", copy_with(logins={"j_d"}), PendingReason.NO_ACCOUNT),
            ("1abc", copy_with(), PendingReason.INVALID_LOGIN),
            ("new", copy_with(), PendingReason.NO_ACCOUNT),
        ],
        ids=[
            "login-taken",
            "unread-links-stay-pending",
            "invalid-login",
            "no-account",
        ],
    )
    def test_reasons(self, user, copy, expected):
        assert rules.pending_reason(user, copy) is expected


class TestPlanMapping:
    F = facts({SCOUT_ADMIN: {"a", "b", "c"}, SCOUT_USER: {"a"}})
    C = check(ADMIN, counted={"a", "b", "c"})

    def plan(self, copy, c=None, f=None):
        return rules.plan_mapping(c or self.C, f or self.F, copy, PROTECTED)

    def test_unread_holder_list_plans_nothing(self):
        assert self.plan(copy_with(links={"a": {"a"}})).grants == ()

    def test_grant_due(self):
        plan = self.plan(
            copy_with(holders={"Administrator": set()}, links={"a": {"a"}})
        )
        assert plan.grants == (grant("a"),)

    def test_removal_due_and_counts(self):
        copy = copy_with(
            holders={"Administrator": {"x", "a"}}, links={"x": {"x"}, "a": {"a"}}
        )
        plan = self.plan(copy)
        assert plan.removals == (remove("x", reason=R.NOT_MEMBER),)
        assert plan.managed_holders == 2

    @pytest.mark.parametrize(
        "copy",
        [
            copy_with(
                holders={"Administrator": {"own", "admin"}},
                links={"own": set(), "admin": set()},
            ),
            copy_with(holders={"Administrator": {"x"}}),
        ],
        ids=["protected-ignored", "unread-link-holder-no-change"],
    )
    def test_holders_not_changed(self, copy):
        plan = self.plan(copy)
        assert (plan.removals, plan.local_holders) == ((), frozenset())

    def test_local_holder_listed_not_removed(self):
        plan = self.plan(
            copy_with(holders={"Administrator": {"loc"}}, links={"loc": set()})
        )
        assert (plan.removals, plan.local_holders) == ((), {"loc"})

    def test_no_local_or_pending_before_first_full_read(self):
        copy = copy_with(
            holders={"Administrator": {"loc"}}, links={"loc": set()}, done=False
        )
        plan = self.plan(copy)
        assert (plan.local_holders, dict(plan.pending)) == (frozenset(), {})

    def test_one_grant_for_a_login_linked_to_two_counted_users(self):
        copy = copy_with(holders={"Administrator": set()}, links={"ab": {"a", "b"}})
        assert self.plan(copy).grants == (grant("ab"),)

    def test_grants_are_in_login_order(self):
        copy = copy_with(
            holders={"Administrator": set()},
            links={"z": {"a"}, "y": {"b"}, "x": {"c"}, "w": {"a", "c"}},
        )
        assert self.plan(copy).grants == tuple(grant(login) for login in "wxyz")

    def test_pending_and_not_belonging(self):
        copy = copy_with(holders={"Administrator": set()}, links={"ab": {"a", "z"}})
        plan = self.plan(copy)
        assert plan.grants == ()
        assert dict(plan.pending) == {
            "b": PendingReason.NO_ACCOUNT,
            "c": PendingReason.NO_ACCOUNT,
        }

    def test_unread_derived_login_stays_pending(self):
        """The user stays pending until the account's auth links
        are read, so the pending-user read keeps running."""
        copy = copy_with(holders={"Administrator": set()}, logins={"a", "b", "c"})
        assert set(self.plan(copy).pending.values()) == {PendingReason.NO_ACCOUNT}

    @pytest.mark.parametrize(
        "c",
        [
            check(ADMIN, skip=SkipReason.GROUP_MISSING, counted={"a"}),
            check(mapping(retire=True), counted={"a"}),
        ],
        ids=["skipped-no-grants", "retiring-no-grants"],
    )
    def test_no_grants(self, c):
        copy = copy_with(holders={"Administrator": set()}, links={"a": {"a"}})
        assert self.plan(copy, c).grants == ()

    def test_retiring_removes_every_managed_holder(self):
        retiring = mapping(retire=True)
        copy = copy_with(
            holders={"Administrator": {"a", "loc"}}, links={"a": {"a"}, "loc": set()}
        )
        plan = self.plan(copy, check(retiring))
        assert plan.removals == (remove("a", retiring, R.RETIRED),)

    def test_skipped_mapping_removes_only_readable_reasons(self):
        f = facts({SCOUT_USER: {"a"}}, missing={"gone"}, disabled={"d"})
        copy = copy_with(
            holders={"Administrator": {"g", "d", "a"}},
            links={"g": {"gone"}, "d": {"d"}, "a": {"a"}},
        )
        plan = self.plan(copy, check(ADMIN, skip=SkipReason.GROUP_MISSING), f)
        assert {(c.login, c.reason) for c in plan.removals} == {
            ("g", R.USER_MISSING),
            ("d", R.USER_DISABLED),
        }


def test_scale_100_mappings_10000_accounts_under_one_second():
    users = [f"user{i}" for i in range(10_000)]
    groups = {f"/g{i}": set(users[i * 100 : (i + 1) * 100]) for i in range(100)}
    f = facts({**groups, SCOUT_USER: set(users), SCOUT_ADMIN: set()})
    copy = copy_with(
        holders={f"role{i}": set(users[i * 100 : i * 100 + 50]) for i in range(100)},
        links={u: {u} for u in users},
    )
    started = time.perf_counter()
    for i in range(100):
        m = mapping(f"/g{i}", f"role{i}")
        rules.plan_mapping(check(m, counted=rules.counted(m, f)), f, copy, PROTECTED)
    assert time.perf_counter() - started < 1.0


class TestLive:
    def test_live_facts(self):
        users = {
            "a": LiveUser(True, frozenset({SCOUT_USER, FORMS.group})),
            "d": LiveUser(False, frozenset()),
            "gone": None,
        }
        links = frozenset({"a", "d", "gone", "late"})
        f = rules.live_facts(links, users, frozenset({FORMS.group, SCOUT_USER}))
        assert f.members == {FORMS.group: {"a"}, SCOUT_USER: {"a"}}
        assert (f.disabled, f.missing, f.unknown) == ({"d"}, {"gone"}, {"late"})

    @pytest.mark.parametrize(
        ("login", "links", "roles", "expected"),
        [
            ("acct", {"gone"}, {"CustomFormManager"}, R.USER_MISSING),
            ("acct", {"a"}, set(), None),
            ("acct", set(), {"CustomFormManager"}, None),
            ("admin", {"gone"}, {"CustomFormManager"}, None),
            ("acct", {"a"}, {"CustomFormManager"}, None),
        ],
        ids=[
            "user-missing",
            "role-gone",
            "local-at-live-read",
            "protected-at-live-read",
            "back-in-group",
        ],
    )
    def test_live_removal_reason(self, login, links, roles, expected):
        f = facts(
            {FORMS.group: {"a"}, SCOUT_USER: {"a"}, SCOUT_ADMIN: set()},
            missing={"gone"},
        )
        result = rules.live_removal_reason(
            remove(login, FORMS), frozenset(links), frozenset(roles), f, PROTECTED
        )
        assert result is expected

    @pytest.mark.parametrize(
        ("links", "roles", "expected"),
        [
            ({"a"}, set(), True),
            ({"a", "x"}, set(), False),
            ({"a"}, {"CustomFormManager"}, False),
            (set(), set(), False),
        ],
        ids=["every-link-counted", "one-not-counted", "already-held", "local"],
    )
    def test_live_grant_ok(self, links, roles, expected):
        f = facts({FORMS.group: {"a", "x"}, SCOUT_USER: {"a"}, SCOUT_ADMIN: set()})
        assert (
            rules.live_grant_ok(
                grant("acct", FORMS), frozenset(links), frozenset(roles), f, PROTECTED
            )
            is expected
        )

    LIVE_GROUPS = frozenset({FORMS.group, SCOUT_USER, SCOUT_ADMIN})
    LIVE_USERS = {
        "a": LiveUser(True, frozenset({SCOUT_USER, FORMS.group})),
        "x": LiveUser(True, frozenset({SCOUT_USER})),
    }

    def live(self, links, m=FORMS):
        """The removal reason for an account with `links`, when only the users in
        LIVE_USERS have a lookup result."""
        links = frozenset(links)
        users = {u: lu for u, lu in self.LIVE_USERS.items() if u in links}
        f = rules.live_facts(links, users, self.LIVE_GROUPS)
        return f, rules.live_removal_reason(
            remove("acct", m), links, frozenset({m.role}), f, PROTECTED
        )

    @pytest.mark.parametrize(
        ("links", "expected"),
        [
            ({"a"}, None),
            ({"x"}, R.NOT_MEMBER),
            ({"a", "late"}, None),
            ({"x", "late"}, None),
            ({"late"}, None),
        ],
        ids=[
            "member",
            "non-member",
            "member-and-unknown",
            "non-member-and-unknown",
            "only-unknown",
        ],
    )
    def test_no_live_removal_with_an_unknown_link(self, links, expected):
        assert self.live(links)[1] is expected

    def test_retire_needs_no_lookup(self):
        m = mapping(FORMS.group, FORMS.role, retire=True)
        assert self.live({"late"}, m)[1] is R.RETIRED

    def test_no_live_grant_with_an_unknown_link(self):
        f, _ = self.live({"a", "late"})
        assert not rules.live_grant_ok(
            grant("acct", FORMS), frozenset({"a", "late"}), frozenset(), f, PROTECTED
        )

    def test_subgroup_path_does_not_count(self):
        users = {"a": LiveUser(True, frozenset({SCOUT_USER, f"{FORMS.group}/sub"}))}
        f = rules.live_facts(frozenset({"a"}), users, self.LIVE_GROUPS)
        assert rules.excluded("a", FORMS, f) is R.NOT_MEMBER


@pytest.mark.parametrize(
    ("global_dry", "entry_dry", "expected"),
    [
        (True, False, True),
        (False, True, True),
        (False, False, False),
        (True, True, True),
    ],
    ids=["global-wins-over-entry-false", "entry-dry", "live", "both"],
)
def test_effective_dry_run(global_dry, entry_dry, expected):
    assert rules.effective_dry_run(global_dry, mapping(dry_run=entry_dry)) is expected


def test_small_rules():
    assert rules.changes_allowed(None) is False
    assert rules.changes_allowed(frozenset()) is True
    assert rules.is_complete_login_list(frozenset({"own"}), "own") is True
    assert rules.is_complete_login_list(frozenset(), "own") is False
    assert rules.is_complete_holder_list("Administrator", frozenset(), "own") is False
    assert rules.is_complete_holder_list("Other", frozenset(), "own") is True


def test_approval_groups_match_the_trino_policy():
    rego = (Path(__file__).parents[2] / "policy/trino/main.rego").read_text()
    found = re.search(r"^approved_groups := \{([^}]*)\}", rego, re.M)
    assert found
    assert set(re.findall(r'"([^"]+)"', found.group(1))) == {
        g.lstrip("/") for g in APPROVAL_GROUPS
    }
