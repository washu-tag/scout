"""Account sync's pure rules (ADR 0049)."""

import hashlib
import re
from dataclasses import replace

import pytest

from conftest import OWN, copy_with, flags, live_user, member, sync_facts
from scout_xnat_role_reconciler.account_rules import (
    CreateVerdict,
    EnableVerdict,
    creates_allowed,
    is_approved,
    live_approved,
    live_create_verdict,
    live_disable_ok,
    live_enable_verdict,
    mode,
    plan_accounts,
    profile_digest,
    readable_login,
    retry_key,
)
from scout_xnat_role_reconciler.model import (
    SCOUT_ADMIN,
    SCOUT_USER,
    XNAT_USER_PATHS,
    AccountAction,
    AccountChange,
    AccountKind,
    AccountPlan,
    AccountSyncMode,
    AuthRows,
    Blocked,
    BlockReason,
)
from scout_xnat_role_reconciler.rules import derived_login, protected_logins

PROTECTED = protected_logins((), OWN)
CREATE, ENABLE, DISABLE = (
    AccountAction.CREATE,
    AccountAction.ENABLE,
    AccountAction.DISABLE,
)
MANAGED = AccountKind.MANAGED


@pytest.mark.parametrize(
    ("switch", "own", "global_", "expected"),
    [
        pytest.param(False, True, True, AccountSyncMode.OFF, id="switch-off"),
        pytest.param(True, True, False, AccountSyncMode.DRY_RUN, id="own-dry-run"),
        pytest.param(True, False, True, AccountSyncMode.DRY_RUN, id="global-dry-run"),
        pytest.param(True, False, False, AccountSyncMode.LIVE, id="live"),
    ],
)
def test_mode(switch, own, global_, expected):
    assert mode(switch, own, global_) is expected


@pytest.mark.parametrize(
    ("facts", "expected"),
    [
        pytest.param(sync_facts(["ann"]), True, id="scout-user-member"),
        pytest.param(sync_facts(["ann"], admins=["ann"]), True, id="both-groups"),
        pytest.param(sync_facts(["bob"]), False, id="not-member"),
        pytest.param(
            sync_facts({"ann": member(enabled=False)}), False, id="disabled-member"
        ),
        pytest.param(
            replace(
                sync_facts([]),
                members={
                    SCOUT_USER: frozenset(),
                    SCOUT_ADMIN: frozenset(),
                    "/form-manager": frozenset({"ann"}),
                },
            ),
            False,
            id="mapping-group-only",
        ),
        pytest.param(
            sync_facts(["bob"], unread=[SCOUT_ADMIN]), False, id="group-unread"
        ),
    ],
)
def test_approval(facts, expected):
    assert is_approved("ann", facts) is expected


@pytest.mark.parametrize(
    ("users", "expected"),
    [
        pytest.param({"ann": live_user(SCOUT_ADMIN)}, True, id="scout-admin-member"),
        pytest.param({"ann": live_user(enabled=False)}, False, id="disabled"),
        pytest.param({"ann": None}, False, id="deleted"),
        pytest.param({"ann": live_user("/form-manager")}, False, id="other-group"),
        pytest.param(
            {"ann": live_user(f"{SCOUT_USER}/sub")}, False, id="subgroup-only"
        ),
        pytest.param(
            {"ann": live_user("/form-manager"), "bob": live_user()},
            False,
            id="another-user-approved",
        ),
    ],
)
def test_live_approval(users, expected):
    assert live_approved("ann", users) is expected


@pytest.mark.parametrize(
    ("values", "complete"),
    [
        pytest.param(("Ann", "Lee", "a@x.org"), True, id="complete"),
        pytest.param((None, "Lee", "a@x.org"), True, id="first-name-missing"),
        pytest.param(("Ann", 5, "a@x.org"), True, id="last-name-not-text"),
        pytest.param(("", " ", "a@x.org"), True, id="names-blank"),
        pytest.param(("Ann", "Lee", "  "), False, id="email-blank"),
        pytest.param(("Ann", "Lee", None), False, id="email-missing"),
        pytest.param(("Ann\ud800", "Lee", "a@x.org"), True, id="lone-surrogate"),
    ],
)
def test_profile_digest(values, complete):
    ok, digest = profile_digest(*values)
    assert (ok, bool(re.fullmatch("[0-9a-f]{64}", digest)), digest == "") == (
        complete,
        complete,
        not complete,
    )


@pytest.mark.parametrize(
    ("other", "same"),
    [
        pytest.param(("Ann", "Lee", "a@x.org"), True, id="same-values"),
        pytest.param((" Ann", "Lee", "a@x.org"), False, id="not-stripped"),
        pytest.param(("AnnL", "ee", "a@x.org"), False, id="values-kept-apart"),
        pytest.param(("Ann", "Lee", "b@x.org"), False, id="email-changed"),
        pytest.param(("Ann", None, "a@x.org"), False, id="last-name-removed"),
    ],
)
def test_profile_digest_compares(other, same):
    digest = profile_digest("Ann", "Lee", "a@x.org")[1]
    plain = hashlib.sha256("Ann\0Lee\0a@x.org".encode()).hexdigest()
    assert (profile_digest(*other)[1] == digest, digest == plain) == (same, False)


@pytest.mark.parametrize(
    ("login", "expected"),
    [
        *(
            pytest.param(p, False, id=f"fixed-path-{p}")
            for p in sorted(XNAT_USER_PATHS)
        ),
        pytest.param("ann", True, id="ordinary"),
        pytest.param("Current", True, id="case-differs"),
    ],
)
def test_readable_login(login, expected):
    assert readable_login(login) is expected


@pytest.mark.parametrize(
    ("username", "login"),
    [
        pytest.param("a.b@site.org", "a.b_site.org", id="at-sign"),
        pytest.param("j@d", "j_d", id="short-at-sign"),
        pytest.param("j_d", "j_d", id="underscore-kept"),
        pytest.param("ann.o'neil-x", "ann.o'neil-x", id="apostrophe-dash-dot-kept"),
        pytest.param("first last", "first_last", id="space"),
        pytest.param("josé", "jos_", id="non-ascii-letter"),
        pytest.param("a+b", "a_b", id="plus"),
    ],
)
def test_derived_login_matches_plugin(username, login):
    """OpenIdUserResolver.sanitizeUsername of openid-auth-plugin 2.0.0."""
    assert derived_login(username) == login


ANN = sync_facts(["ann"])
LINKED = copy_with(links={"ann_x": {"ann"}}, flags={"ann_x": flags()})


@pytest.mark.parametrize(
    ("action", "user", "login", "facts", "copy", "protected", "refreshes", "key"),
    [
        pytest.param(
            CREATE,
            "ann",
            "ann",
            ANN,
            copy_with(),
            PROTECTED,
            0,
            ("d", True, None, False, False, False, 0),
            id="create",
        ),
        pytest.param(
            CREATE,
            "ann",
            "ann",
            sync_facts([]),
            copy_with(),
            PROTECTED,
            0,
            (None, None, None, False, False, False, 0),
            id="create-member-missing",
        ),
        pytest.param(
            CREATE,
            "ann",
            "ann",
            sync_facts({"ann": member(enabled=False, digest="e")}),
            copy_with(links={"ann": {"bob"}}),
            PROTECTED,
            3,
            ("e", False, frozenset({"bob"}), False, False, False, 3),
            id="create-member-and-link-and-refreshes",
        ),
        pytest.param(
            CREATE,
            "ann",
            "ann",
            ANN,
            copy_with(unreadable={"ann"}),
            PROTECTED | {"ann"},
            0,
            ("d", True, None, True, False, True, 0),
            id="create-unreadable-and-protected",
        ),
        pytest.param(
            CREATE,
            "ann",
            "ann",
            ANN,
            copy_with(link_retry={"ann"}),
            PROTECTED,
            0,
            ("d", True, None, False, True, False, 0),
            id="create-link-retry",
        ),
        pytest.param(
            ENABLE,
            "zed",
            "ann_x",
            ANN,
            LINKED,
            PROTECTED,
            0,
            ((("ann", True),), frozenset({"ann"}), flags(), False, 0),
            id="enable-user-unused",
        ),
        pytest.param(
            ENABLE,
            "ann",
            "ann_x",
            sync_facts({"ann": member(digest="e"), "bob": member(enabled=False)}),
            copy_with(links={"ann_x": {"ann", "bob", "cy"}}),
            PROTECTED | {"ann_x"},
            2,
            (
                (("ann", True), ("bob", False)),
                frozenset({"ann", "bob", "cy"}),
                None,
                True,
                2,
            ),
            id="enable-second-member-and-unknown-flags",
        ),
        pytest.param(
            ENABLE,
            "ann",
            "gone_x",
            ANN,
            LINKED,
            PROTECTED,
            0,
            ((), None, None, False, 0),
            id="enable-login-unknown",
        ),
    ],
)
def test_retry_key(action, user, login, facts, copy, protected, refreshes, key):
    assert retry_key(action, user, login, facts, copy, protected, refreshes) == key


def expect(
    facts,
    copy,
    disables=(),
    enables=(),
    creates=(),
    blocks=(),
    refreshes=0,
    blocked=None,
    held_creates=(),
):
    """The account plan with each block's retry key computed now; `blocked`
    adds stored blocks as they are."""
    return AccountPlan(
        disables=tuple(
            AccountChange(DISABLE, L, users=frozenset(u)) for L, u in disables
        ),
        enables=tuple(AccountChange(ENABLE, L, users=frozenset(u)) for L, u in enables),
        creates=tuple(AccountChange(CREATE, derived_login(u), user=u) for u in creates),
        blocked={
            (u, L): Blocked(
                action,
                reason,
                retry_key(action, u, L, facts, copy, PROTECTED, refreshes),
            )
            for u, L, action, reason in blocks
        }
        | (blocked or {}),
        evaluated=True,
        held_creates=tuple(
            AccountChange(CREATE, derived_login(u), user=u) for u in held_creates
        ),
    )


PLAN_CASES = [
    # (id, facts, copy, expected plan arguments)
    ("approved-user-gets-account", ANN, copy_with(flags={}), {"creates": ["ann"]}),
    (
        "disabled-user-gets-no-account",
        sync_facts({"ann": member(enabled=False)}),
        copy_with(flags={}),
        {},
    ),
    (
        "no-profile",
        sync_facts({"ann": member(complete=False)}),
        copy_with(flags={}),
        {"blocks": [("ann", "ann", CREATE, BlockReason.NO_PROFILE)]},
    ),
    (
        "invalid-login",
        sync_facts(["1ann"]),
        copy_with(flags={}),
        {"blocks": [("1ann", "1ann", CREATE, BlockReason.INVALID_LOGIN)]},
    ),
    (
        "fixed-path-login",
        sync_facts(["current"]),
        copy_with(flags={}),
        {"blocks": [("current", "current", CREATE, BlockReason.INVALID_LOGIN)]},
    ),
    (
        "protected-login",
        sync_facts(["admin"]),
        copy_with(flags={}),
        {"blocks": [("admin", "admin", CREATE, BlockReason.PROTECTED_LOGIN)]},
    ),
    (
        "taken-unreadable",
        ANN,
        copy_with(unreadable={"ann"}, flags={}),
        {"blocks": [("ann", "ann", CREATE, BlockReason.LOGIN_TAKEN)]},
    ),
    (
        "taken-linked",
        ANN,
        copy_with(links={"ann": {"bob"}}, flags={"ann": flags()}),
        {
            "disables": [("ann", {"bob"})],
            "blocks": [("ann", "ann", CREATE, BlockReason.LOGIN_TAKEN)],
        },
    ),
    (
        "taken-local",
        ANN,
        copy_with(links={"ann": set()}, flags={"ann": flags()}),
        {"blocks": [("ann", "ann", CREATE, BlockReason.LOGIN_TAKEN)]},
    ),
    (
        "link-retry-is-no-block",
        ANN,
        copy_with(link_retry={"ann"}, flags={}),
        {"creates": ["ann"]},
    ),
    (
        "failed-read-holds-every-create",
        sync_facts(["ann", "bob"]),
        copy_with(links_failed={"ann"}, flags={}),
        {"held_creates": ["ann", "bob"]},
    ),
    (
        "failed-read-of-another-login-holds-the-create",
        ANN,
        copy_with(links_failed={"zed"}, flags={}),
        {"held_creates": ["ann"]},
    ),
    (
        "failed-read-nothing-to-create",
        ANN,
        copy_with(
            links={"ann_x": {"ann"}}, links_failed={"zed"}, flags={"ann_x": flags()}
        ),
        {},
    ),
    (
        "failed-read-only-blocked-user",
        sync_facts({"ann": member(complete=False)}),
        copy_with(links_failed={"zed"}, flags={}),
        {"blocks": [("ann", "ann", CREATE, BlockReason.NO_PROFILE)]},
    ),
    (
        "failed-read-keeps-disables-and-enables",
        sync_facts(["ann", "cy"]),
        copy_with(
            links={"ann_x": {"ann"}, "bob": {"bob"}},
            links_failed={"zed"},
            flags={"ann_x": flags(enabled=False), "bob": flags()},
        ),
        {
            "disables": [("bob", {"bob"})],
            "enables": [("ann_x", {"ann"})],
            "held_creates": ["cy"],
        },
    ),
    ("linked-elsewhere", ANN, LINKED, {}),
    (
        "renamed-user",
        sync_facts(["anna"]),
        copy_with(links={"ann": {"ann"}}, flags={"ann": flags()}),
        {"disables": [("ann", {"ann"})], "creates": ["anna"]},
    ),
    (
        "offboarded-leave",
        sync_facts([]),
        LINKED,
        {"disables": [("ann_x", {"ann"})]},
    ),
    (
        "offboarded-disabled",
        sync_facts({"ann": member(enabled=False)}),
        LINKED,
        {"disables": [("ann_x", {"ann"})]},
    ),
    (
        "unapproved-already-disabled",
        sync_facts([]),
        copy_with(links={"ann_x": {"ann"}}, flags={"ann_x": flags(enabled=False)}),
        {},
    ),
    (
        "flags-unknown",
        sync_facts([]),
        copy_with(links={"ann_x": {"ann"}}, flags={}),
        {},
    ),
    (
        "two-links-one-approved",
        ANN,
        copy_with(links={"ann_x": {"ann", "bob"}}, flags={"ann_x": flags()}),
        {},
    ),
    (
        "two-links-both-approved-disabled",
        sync_facts(["ann", "bob"]),
        copy_with(
            links={"ann_x": {"ann", "bob"}}, flags={"ann_x": flags(enabled=False)}
        ),
        {"enables": [("ann_x", {"ann", "bob"})]},
    ),
    (
        "reapproved",
        ANN,
        copy_with(links={"ann_x": {"ann"}}, flags={"ann_x": flags(enabled=False)}),
        {"enables": [("ann_x", {"ann"})]},
    ),
    (
        "verify-only",
        ANN,
        copy_with(
            links={"ann_x": {"ann", "bob"}}, flags={"ann_x": flags(verified=False)}
        ),
        {"enables": [("ann_x", {"ann"})]},
    ),
    (
        "fixed-path-disabled-approved",
        ANN,
        copy_with(links={"profile": {"ann"}}, flags={"profile": flags(enabled=False)}),
        {"blocks": [("ann", "profile", ENABLE, BlockReason.INVALID_LOGIN)]},
    ),
    (
        "fixed-path-enabled-unchanged",
        ANN,
        copy_with(links={"profile": {"ann"}}, flags={"profile": flags(verified=False)}),
        {},
    ),
    (
        "fixed-path-unapproved-not-disabled",
        sync_facts([]),
        copy_with(links={"current": {"ann"}}, flags={"current": flags()}),
        {},
    ),
    (
        "protected-unchanged",
        sync_facts([]),
        copy_with(links={"admin": {"ann"}}, flags={"admin": flags()}),
        {},
    ),
    (
        "local-unchanged",
        sync_facts([]),
        copy_with(links={"loc": set()}, flags={"loc": flags()}),
        {},
    ),
]


@pytest.mark.parametrize(
    ("facts", "copy", "expected"),
    [pytest.param(f, c, e, id=i) for i, f, c, e in PLAN_CASES],
)
def test_plan_accounts(facts, copy, expected):
    plan = plan_accounts(facts, copy, PROTECTED, {}, 0)
    assert plan == expect(facts, copy, **expected)
    assert plan.creates_held is bool(expected.get("held_creates"))


@pytest.mark.parametrize(
    ("facts", "live", "expected"),
    [
        pytest.param(
            ANN,
            flags(enabled=False),
            {"enables": [("ann_x", {"ann"})]},
            id="enable",
        ),
        pytest.param(
            sync_facts([]), flags(), {"disables": [("ann_x", {"ann"})]}, id="disable"
        ),
    ],
)
def test_plan_after_failed_flags_read_uses_live_read(facts, live, expected):
    copy = copy_with(
        links={"ann_x": {"ann"}, "bob_x": {"bob"}},
        flags={"ann_x": flags(), "bob_x": flags()},
    )
    copy.flags_unknown()
    copy.set_flags("ann_x", live)
    copy.flags_unknown()
    assert plan_accounts(facts, copy, PROTECTED, {}, 0) == expect(
        facts, copy, **expected
    )


@pytest.mark.parametrize(
    ("copy", "expected"),
    [
        pytest.param(copy_with(), True, id="no-failed-read"),
        pytest.param(copy_with(links_failed={"zed"}), False, id="failed-read"),
        pytest.param(copy_with(link_retry={"zed"}), True, id="re-read-only"),
    ],
)
def test_creates_allowed(copy, expected):
    assert creates_allowed(copy) is expected


STORED = {("ann", "ann"): Blocked(CREATE, BlockReason.NO_PROFILE, ("old",))}


@pytest.mark.parametrize(
    ("facts", "copy", "protected"),
    [
        pytest.param(
            ANN, copy_with(flags={}, done=False), PROTECTED, id="fill-not-done"
        ),
        pytest.param(
            sync_facts(["ann"], unread=[SCOUT_USER]),
            copy_with(flags={}),
            PROTECTED,
            id="scout-user-unread",
        ),
        pytest.param(
            sync_facts(["ann"], unread=[SCOUT_ADMIN]),
            copy_with(flags={}),
            PROTECTED,
            id="scout-admin-unread",
        ),
        pytest.param(ANN, copy_with(flags={}), None, id="protected-settings-unknown"),
    ],
)
def test_plan_waits_for_inputs(facts, copy, protected):
    assert plan_accounts(facts, copy, protected, STORED, 0) == AccountPlan(
        blocked=STORED
    )


def stored(action, reason, user, login, facts, copy, refreshes=0):
    key = retry_key(action, user, login, facts, copy, PROTECTED, refreshes)
    return {(user, login): Blocked(action, reason, key)}


NO_PROFILE = sync_facts({"ann": member(complete=False)})
DISABLED_X = copy_with(links={"ann_x": {"ann"}}, flags={"ann_x": flags(enabled=False)})
OLD_ENABLE_BLOCK = {
    ("ann", "ann_x"): Blocked(ENABLE, BlockReason.REPEATED_FAILURE, ("old",))
}


@pytest.mark.parametrize(
    ("facts", "copy", "blocked", "refreshes", "expected"),
    [
        pytest.param(
            NO_PROFILE,
            copy_with(flags={}),
            stored(
                CREATE,
                BlockReason.CREATE_REJECTED,
                "ann",
                "ann",
                NO_PROFILE,
                copy_with(flags={}),
            ),
            0,
            {"blocks": [("ann", "ann", CREATE, BlockReason.CREATE_REJECTED)]},
            id="create-block-kept-while-key-unchanged",
        ),
        pytest.param(
            ANN,
            copy_with(flags={}),
            stored(
                CREATE,
                BlockReason.NO_PROFILE,
                "ann",
                "ann",
                NO_PROFILE,
                copy_with(flags={}),
            ),
            0,
            {"creates": ["ann"]},
            id="create-block-retried-when-key-changed",
        ),
        pytest.param(
            sync_facts([]),
            copy_with(flags={}),
            stored(
                CREATE,
                BlockReason.NO_PROFILE,
                "ann",
                "ann",
                NO_PROFILE,
                copy_with(flags={}),
            ),
            0,
            {},
            id="create-block-gone-when-not-approved",
        ),
        pytest.param(
            ANN,
            LINKED,
            stored(CREATE, BlockReason.LOGIN_TAKEN, "ann", "ann", ANN, LINKED),
            0,
            {},
            id="create-block-gone-once-linked",
        ),
        pytest.param(
            ANN,
            DISABLED_X,
            stored(
                ENABLE,
                BlockReason.REPEATED_FAILURE,
                "ann",
                "ann_x",
                ANN,
                DISABLED_X,
            ),
            0,
            {"blocks": [("ann", "ann_x", ENABLE, BlockReason.REPEATED_FAILURE)]},
            id="enable-block-kept-while-key-unchanged",
        ),
        pytest.param(
            ANN,
            DISABLED_X,
            stored(
                ENABLE, BlockReason.REPEATED_FAILURE, "ann", "ann_x", ANN, DISABLED_X
            ),
            1,
            {"enables": [("ann_x", {"ann"})], "refreshes": 1},
            id="enable-block-retried-at-refresh",
        ),
        pytest.param(
            ANN,
            copy_with(links={"ann_x": {"ann"}}),
            OLD_ENABLE_BLOCK,
            0,
            {"blocked": OLD_ENABLE_BLOCK},
            id="enable-block-kept-while-flags-unknown",
        ),
        pytest.param(
            ANN,
            copy_with(links={"ann_x": {"bob"}}, flags={"ann_x": flags()}),
            OLD_ENABLE_BLOCK,
            0,
            {"disables": [("ann_x", {"bob"})], "creates": ["ann"]},
            id="enable-block-gone-when-unlinked",
        ),
    ],
)
def test_stored_block(facts, copy, blocked, refreshes, expected):
    plan = plan_accounts(facts, copy, PROTECTED, blocked, refreshes)
    assert plan == expect(facts, copy, **expected)


@pytest.mark.parametrize(
    ("kind", "account", "users", "expected"),
    [
        pytest.param(MANAGED, flags(), {"ann": None}, True, id="deleted-user"),
        pytest.param(MANAGED, flags(), {"ann": live_user()}, False, id="approved-user"),
        pytest.param(
            MANAGED, flags(enabled=False), {"ann": None}, False, id="already-disabled"
        ),
        pytest.param(AccountKind.LOCAL, flags(), {}, False, id="not-managed"),
    ],
)
def test_live_disable_ok(kind, account, users, expected):
    assert live_disable_ok(kind, account, users) is expected


@pytest.mark.parametrize(
    ("kind", "account", "users", "expected"),
    [
        pytest.param(
            AccountKind.PROTECTED,
            flags(enabled=False),
            {"ann": live_user()},
            EnableVerdict.NOTHING,
            id="not-managed",
        ),
        pytest.param(
            MANAGED,
            flags(enabled=False),
            {"ann": live_user(enabled=False)},
            EnableVerdict.NOT_APPROVED,
            id="not-approved",
        ),
        pytest.param(
            MANAGED,
            flags(),
            {"ann": live_user()},
            EnableVerdict.NOTHING,
            id="enabled-and-verified",
        ),
        pytest.param(
            MANAGED,
            flags(verified=False),
            {"ann": live_user()},
            EnableVerdict.VERIFY_ONLY,
            id="verify-only",
        ),
        pytest.param(
            MANAGED,
            flags(enabled=False),
            {"ann": live_user(), "bob": live_user("/x")},
            EnableVerdict.ENABLE,
            id="enable-unapproved-user-ignored",
        ),
        pytest.param(
            MANAGED,
            flags(enabled=False, verified=False),
            {"ann": live_user()},
            EnableVerdict.ENABLE,
            id="enable",
        ),
    ],
)
def test_live_enable_verdict(kind, account, users, expected):
    assert live_enable_verdict(kind, account, users) is expected


ROWS_OTHER = AuthRows(frozenset({"bob"}), True)


@pytest.mark.parametrize(
    ("user", "live", "rows", "exists", "unreadable", "expected"),
    [
        pytest.param(
            "ann", None, None, False, False, CreateVerdict.NOT_APPROVED, id="deleted"
        ),
        pytest.param(
            "ann",
            live_user(names=("Ann", "Lee", "")),
            None,
            False,
            False,
            BlockReason.NO_PROFILE,
            id="no-email",
        ),
        pytest.param(
            "ann",
            live_user(names=("", "", "a@x.org")),
            None,
            False,
            False,
            CreateVerdict.CREATE,
            id="no-names-created",
        ),
        pytest.param(
            "ann",
            live_user(names=(None, None, None)),
            None,
            False,
            False,
            CreateVerdict.PROFILE_UNREAD,
            id="profile-not-read",
        ),
        pytest.param(
            "1ann",
            live_user(),
            None,
            False,
            False,
            BlockReason.INVALID_LOGIN,
            id="invalid-login",
        ),
        pytest.param(
            "current",
            live_user(),
            None,
            False,
            False,
            BlockReason.INVALID_LOGIN,
            id="fixed-path-login",
        ),
        pytest.param(
            "admin",
            live_user(),
            None,
            False,
            False,
            BlockReason.PROTECTED_LOGIN,
            id="protected-login",
        ),
        pytest.param(
            "ann",
            live_user(),
            AuthRows(frozenset({"bob", "ann"}), True),
            True,
            False,
            CreateVerdict.ALREADY_LINKED,
            id="already-linked",
        ),
        pytest.param(
            "ann",
            live_user(),
            None,
            False,
            True,
            BlockReason.LOGIN_TAKEN,
            id="unreadable",
        ),
        pytest.param(
            "ann",
            live_user(),
            ROWS_OTHER,
            True,
            False,
            BlockReason.LOGIN_TAKEN,
            id="other-link",
        ),
        pytest.param(
            "ann",
            live_user(),
            AuthRows(frozenset(), False),
            True,
            False,
            BlockReason.LOGIN_TAKEN,
            id="account-without-row",
        ),
        pytest.param(
            "ann",
            live_user(),
            AuthRows(frozenset(), False),
            False,
            False,
            CreateVerdict.CREATE,
            id="no-account",
        ),
        pytest.param(
            "ann", live_user(), None, False, False, CreateVerdict.CREATE, id="not-read"
        ),
    ],
)
def test_live_create_verdict(user, live, rows, exists, unreadable, expected):
    login = derived_login(user)
    verdict = live_create_verdict(
        user, live, login, rows, exists, unreadable, PROTECTED
    )
    assert verdict is expected
