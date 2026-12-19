"""List reads, auth links, protected settings, live read and changes against both fakes."""

from dataclasses import replace
from urllib.parse import parse_qs

import httpx2 as httpx
import pytest

from conftest import ADMIN, FORMS, OWN, Person, check, grant, mapping, remove
from scout_xnat_role_reconciler.errors import (
    AccessRefused,
    BadResponse,
    RequestFailed,
    SigninFailed,
    SigninRejected,
    Unavailable,
)
from scout_xnat_role_reconciler.executor import AccountResult, Executor, ReadResult
from scout_xnat_role_reconciler.model import (
    SCOUT_ADMIN,
    SCOUT_USER,
    AccountAction,
    AccountChange,
    BlockReason,
    Outcome,
    RemovalReason,
)
from scout_xnat_role_reconciler.rules import protected_logins
from scout_xnat_role_reconciler.state import InMemoryCopy

PROTECTED = protected_logins(("admin",), OWN)


@pytest.fixture
def ex(world):
    world.kc.add_group(FORMS.group)
    world.kc.add_user("ann", SCOUT_USER, SCOUT_ADMIN, FORMS.group)
    world.kc.add_user("bob", SCOUT_USER)
    world.xnat.add("ann_x", user="ann")
    world.xnat.add("bob_x", "Administrator", user="bob")
    return Executor(world.xnat_client(), world.kc_client(), InMemoryCopy())


class TestHolders:
    def test_reads_and_records_the_list(self, world, ex):
        result = ex.holders("Administrator")
        assert result == ReadResult(True, value=frozenset({"admin", OWN, "bob_x"}))
        assert ex.copy.holders["Administrator"] == result.value
        assert world.xnat.reads("authDetails") == 0

    def test_list_failure(self, world, ex):
        world.xnat.faults.add("GET", "/xapi/users/roles/", 500)
        assert ex.holders("Administrator") == ReadResult(False, 500)

    def test_administrator_list_without_own_login_failed(self, world, ex):
        """An empty or partial answer is never read as 'nobody holds it'."""
        world.xnat.accounts[OWN].roles = {"non_expiring"}
        assert ex.holders("Administrator").ok is False
        assert "Administrator" not in ex.copy.holders


class TestLinks:
    def test_recorded(self, ex):
        assert ex.links("bob_x") is None
        assert ex.copy.links["bob_x"] == {"bob"}

    @pytest.mark.parametrize("status", [500, 200], ids=["refused", "bad-response"])
    def test_failure_returns_the_status(self, world, ex, status):
        world.xnat.faults.add("GET", "authDetails/bob_x", status)
        assert ex.links("bob_x") == status
        assert "bob_x" not in ex.copy.links
        assert ex.links("bob_x") is None and ex.copy.links["bob_x"] == {"bob"}

    def test_unreadable_logins_recorded_not_requested(self, world, ex):
        """Unreadable accounts are never put in a URL and never retried."""
        world.xnat.faults.add("GET", "authDetails/weird", 400)
        assert ex.links("1abc") is None and ex.links("weird") is None
        assert ex.copy.unreadable == {"1abc", "weird"} and not ex.copy.link_retry
        assert world.xnat.reads("authDetails/1abc") == 0


class TestLoginsAndProtected:
    def test_logins(self, world, ex):
        assert OWN in ex.logins().value

    @pytest.mark.parametrize(
        ("setup", "status"),
        [("empty", 0), ("fault", 500)],
        ids=["empty-list", "request-failed"],
    )
    def test_login_list_failures(self, world, ex, setup, status):
        if setup == "empty":
            world.xnat.empty_login_list = True
        else:
            world.xnat.faults.add("GET", "/xapi/users$", 500)
        assert ex.logins() == ReadResult(False, status)

    def test_protected(self, world, ex):
        world.xnat.settings["primaryAdminUsername"] = "Boss"
        world.xnat.settings["receivedFileUser"] = "Feeder"
        assert ex.protected().value == {"admin", OWN, "boss", "feeder"}
        world.xnat.faults.add("GET", "siteConfig/receivedFileUser", 500)
        assert ex.protected() == ReadResult(
            False, 500, setting="receivedFileUser", reason="refused"
        )
        world.xnat.faults.rules.clear()
        ex.xnat.site_setting = lambda name: (_ for _ in ()).throw(
            BadResponse("xnat", "site_setting", 200)
        )
        assert ex.protected().reason == "bad_response"
        assert ex.copy.protected_settings is None


class TestApply:
    def test_removal_applied(self, world, ex):
        result = ex.apply(
            remove("bob_x", reason=RemovalReason.NOT_MEMBER), check(), PROTECTED
        )
        assert (result.outcome, result.reason) == (
            Outcome.APPLIED,
            RemovalReason.NOT_MEMBER,
        )
        assert "Administrator" not in world.xnat.roles_of("bob_x")

    def test_two_role_rows_need_a_second_delete(self, world, ex):
        """XNAT bug NrgXnat/xnat#184 removes from one table per request."""
        world.xnat.accounts["bob_x"].old_roles.add("Administrator")
        ex.copy.set_holders("Administrator", frozenset({"bob_x"}))
        first = ex.apply(remove("bob_x"), check(), PROTECTED)
        assert (first.outcome, first.failure) == (Outcome.NOT_CONFIRMED, "")
        assert ex.copy.holders["Administrator"] == {"bob_x"}
        assert ex.apply(remove("bob_x"), check(), PROTECTED).outcome is Outcome.APPLIED
        assert sum(1 for m, _ in world.xnat.writes() if m == "DELETE") == 2
        assert ex.copy.holders["Administrator"] == frozenset()

    def test_removal_not_confirmed(self, world, ex):
        world.xnat._delete = lambda login, role: httpx.Response(200)
        assert (
            ex.apply(remove("bob_x"), check(), PROTECTED).outcome
            is Outcome.NOT_CONFIRMED
        )

    def test_failed_role_read_after_the_write_is_sent(self, world, ex):
        delete = world.xnat._delete

        def delete_then_fail_the_role_read(login, role):
            world.xnat.faults.add("GET", "/xapi/users/bob_x/roles", 500)
            return delete(login, role)

        world.xnat._delete = delete_then_fail_the_role_read
        result = ex.apply(remove("bob_x"), check(), PROTECTED)
        assert (result.outcome, result.status) == (Outcome.SENT, 500)
        assert "Administrator" not in world.xnat.roles_of("bob_x")

    @pytest.mark.parametrize("status", [409, 500], ids=["409", "500"])
    def test_last_admin_refusal_fails(self, world, ex, status):
        world.xnat.refuse_admin_removal = status
        result = ex.apply(remove("bob_x"), check(), PROTECTED)
        assert (result.outcome, result.status) == (Outcome.FAILED, status)

    def test_reason_gone_drops_and_records(self, world, ex):
        """The live read writes what it found into the copy."""
        world.kc.add_user("bob", SCOUT_USER, SCOUT_ADMIN)
        ex.copy.set_holders("Administrator", frozenset({"bob_x"}))
        result = ex.apply(remove("bob_x"), check(), PROTECTED)
        assert result.outcome is Outcome.DROPPED
        assert ex.copy.links["bob_x"] == {"bob"}
        assert world.xnat.writes() == []

    def test_live_read_uses_only_readable_groups(self, world, ex):
        """A skipped mapping's missing group is no reason at the live read."""
        world.xnat.add("ann_iq", "CustomFormManager", user="ann")
        c = check(FORMS, readable={SCOUT_USER, SCOUT_ADMIN})
        world.kc.leave("ann", FORMS.group)
        assert (
            ex.apply(remove("ann_iq", FORMS), c, PROTECTED).outcome is Outcome.DROPPED
        )

    def test_retiring_mapping_needs_no_keycloak(self, world, ex):
        retiring = mapping(retire=True)
        result = ex.apply(remove("bob_x", retiring), check(retiring), PROTECTED)
        assert (result.outcome, result.reason) == (
            Outcome.APPLIED,
            RemovalReason.RETIRED,
        )
        assert world.kc.calls("/users") == 0

    def test_protected_at_live_read_dropped(self, world, ex):
        world.xnat.accounts["admin"].links.append(("openid", "keycloak", "bob"))
        assert ex.apply(remove("admin"), check(), PROTECTED).outcome is Outcome.DROPPED

    def test_grant_applied(self, world, ex):
        result = ex.apply(grant("ann_x"), check(), PROTECTED)
        assert (result.outcome, result.keycloak_users) == (Outcome.APPLIED, {"ann"})
        assert "Administrator" in world.xnat.roles_of("ann_x")

    def test_grant_not_confirmed(self, world, ex):
        world.xnat._put = lambda login, role: httpx.Response(200)
        assert (
            ex.apply(grant("ann_x"), check(), PROTECTED).outcome
            is Outcome.NOT_CONFIRMED
        )

    def test_grant_dropped_when_no_longer_counted(self, world, ex):
        world.kc.leave("ann", SCOUT_ADMIN)
        assert ex.apply(grant("ann_x"), check(), PROTECTED).outcome is Outcome.DROPPED

    def test_grant_to_vanished_account(self, world, ex):
        del world.xnat.accounts["ann_x"]
        assert ex.apply(grant("ann_x"), check(), PROTECTED).outcome is Outcome.DROPPED

    def test_keycloak_request_failed_fails_the_change(self, world, ex):
        """The failure names Keycloak, not XNAT."""
        world.kc.faults.add("GET", "/users$", 500)
        result = ex.apply(grant("ann_x"), check(), PROTECTED)
        assert (result.outcome, result.status, result.failure) == (
            Outcome.FAILED,
            500,
            "keycloak_failed",
        )

    @pytest.mark.parametrize(
        ("service", "pattern", "failure"),
        [
            ("xnat", "authDetails/ann_x", "bad_response"),
            ("kc", "/users$", "keycloak_failed"),
        ],
    )
    def test_bad_response_fails_the_change(self, world, ex, service, pattern, failure):
        """A malformed Keycloak answer names Keycloak, as a refused request does."""
        getattr(world, service).faults.add("GET", pattern, 200)
        result = ex.apply(grant("ann_x"), check(), PROTECTED)
        assert (result.outcome, result.status, result.failure) == (
            Outcome.FAILED,
            200,
            failure,
        )

    @pytest.mark.parametrize(
        ("service", "error"),
        [("xnat", Unavailable), ("kc", Unavailable), ("signin", SigninRejected)],
    )
    def test_outages_propagate(self, world, ex, service, error):
        if service == "xnat":
            world.xnat.faults.add("GET", "authDetails", 503)
        elif service == "kc":
            world.kc.faults.add("GET", "/users$", 503)
        else:
            world.xnat.password = "changed"
        with pytest.raises(error):
            ex.apply(grant("ann_x"), check(), PROTECTED)


class TestDefinedRoles:
    def test_recorded(self, world, ex):
        world.xnat.defined = {"Administrator"}
        assert ex.defined_roles() == ReadResult(
            True, value=frozenset({"Administrator"})
        )
        assert ex.copy.defined_roles == {"Administrator"}

    @pytest.mark.parametrize("status", [500, 200], ids=["refused", "bad-response"])
    def test_failure_keeps_the_copy(self, world, ex, status):
        world.xnat.faults.add("GET", "/data/services/features", status)
        assert ex.defined_roles() == ReadResult(False, status)
        assert ex.copy.defined_roles is None

    def test_answer_without_administrator_failed(self, world, ex):
        world.xnat.defined = {"Administrator", "Other"}
        ex.defined_roles()
        world.xnat.defined = {"Other"}
        assert ex.defined_roles() == ReadResult(False)
        world.xnat.faults.add("GET", "/data/services/features", 500)
        assert ex.defined_roles().ok is False
        assert ex.copy.defined_roles == {"Administrator", "Other"}


# --- account sync -------------------------------------------------------------

ANN = Person("ann")
DISABLE, ENABLE, CREATE = (
    AccountChange(AccountAction.DISABLE, "ann", users=frozenset({"ann"})),
    AccountChange(AccountAction.ENABLE, "ann", users=frozenset({"ann"})),
    AccountChange(AccountAction.CREATE, "ann", user="ann"),
)
LIVE_READ = [
    "GET /xapi/users/authDetails/ann/",
    "GET /xapi/users/ann/",
    "KC user ann",
    "KC groups",
]
CREATE_READ = ["KC user ann", "KC groups", "GET /xapi/users/authDetails/ann/"]
NO_ACCOUNT = [*CREATE_READ, "GET /xapi/users/ann/"]
CONFIRM_CREATE = [
    "POST /xapi/users",
    "GET /xapi/users/authDetails/ann/",
    "GET /xapi/users/ann/",
]
ANN_ONLY = frozenset({"ann"})


def result(outcome: Outcome, **values) -> AccountResult:
    """An item that read Keycloak, unless it says otherwise."""
    return AccountResult(outcome, **{"keycloak_read": True, **values})


def sent(world) -> list[str]:
    """The requests since the last call, without sign-in and token requests;
    a Keycloak user search as `KC user <name>`, a user's groups as `KC groups`."""
    lines = []
    for line in world.xnat.requests:
        service, method, target = line.split(" ", 2)
        path, _, query = target.partition("?")
        if path.endswith(("/buildInfo", "/token")):
            continue
        if service == "XNAT":
            lines.append(f"{method} {path}")
        elif path.endswith("/groups"):
            lines.append("KC groups")
        else:
            lines.append(f"KC user {parse_qs(query)['username'][0]}")
    world.xnat.requests.clear()
    return lines


def recorded(copy: InMemoryCopy) -> tuple:
    return dict(copy.links), sorted(copy.flags), sorted(copy.unreadable)


def with_xnat_sent(expected: AccountResult, requests: list[str]) -> AccountResult:
    """An item sent XNAT a request when its request list names one."""
    return replace(expected, xnat_sent=any(not r.startswith("KC ") for r in requests))


def run_item(world, change, people, setup):
    world.people(*people)
    setup(world)
    ex = Executor(world.xnat_client(), world.kc_client(), InMemoryCopy())
    world.xnat.requests.clear()
    found = ex.apply_account(change, PROTECTED)
    return ex, replace(found, error=None), type(found.error)


def no_setup(world):
    return None


def put_ignored(world):
    world.xnat._put_flag = lambda login, name, flag: httpx.Response(200)


def fault(service, method, pattern, answer, times=1):
    return lambda w: getattr(w, service).faults.add(method, pattern, answer, times)


def before(method, pattern, action):
    """Another writer's `action`, once, just before the matching request."""
    return lambda w: w.xnat.before(method, pattern, lambda: action(w))


def then_fault(write_method, write_pattern, read_pattern, answer):
    """A fault on the first read matching `read_pattern` after the write."""
    return before(
        write_method,
        write_pattern,
        lambda w: w.xnat.faults.add("GET", read_pattern, answer),
    )


NONE = type(None)
OFFBOARDED = Person("ann", groups=())
DISABLE_WRITE = ["PUT /xapi/users/ann/enabled/false", "GET /xapi/users/ann/"]


@pytest.mark.parametrize(
    ("people", "setup", "expected", "requests", "error"),
    [
        pytest.param(
            [OFFBOARDED],
            no_setup,
            result(Outcome.APPLIED, keycloak_users=ANN_ONLY),
            [*LIVE_READ, *DISABLE_WRITE],
            NONE,
            id="applied",
        ),
        pytest.param(
            [OFFBOARDED],
            lambda w: w.kc.delete_user("ann"),
            result(Outcome.APPLIED, keycloak_users=ANN_ONLY),
            ["GET /xapi/users/authDetails/ann/", "GET /xapi/users/ann/", "KC user ann"]
            + DISABLE_WRITE,
            NONE,
            id="deleted-user-applied",
        ),
        pytest.param(
            [ANN],
            no_setup,
            result(Outcome.DROPPED, keycloak_users=ANN_ONLY),
            LIVE_READ,
            NONE,
            id="approved-dropped",
        ),
        pytest.param(
            [OFFBOARDED, Person("bob")],
            lambda w: w.xnat.accounts["ann"].links.append(
                ("openid", "keycloak", "bob")
            ),
            result(Outcome.DROPPED, keycloak_users=frozenset({"ann", "bob"})),
            [*LIVE_READ, "KC user bob", "KC groups"],
            NONE,
            id="other-link-approved-dropped",
        ),
        pytest.param(
            [Person("ann", groups=(), account=None)],
            lambda w: w.xnat.add("ann"),
            AccountResult(Outcome.DROPPED),
            ["GET /xapi/users/authDetails/ann/"],
            NONE,
            id="local-dropped",
        ),
        pytest.param(
            [Person("ann", groups=(), account="disabled")],
            no_setup,
            result(Outcome.DROPPED, keycloak_users=ANN_ONLY),
            LIVE_READ,
            NONE,
            id="already-disabled-dropped",
        ),
        pytest.param(
            [OFFBOARDED],
            put_ignored,
            result(Outcome.NOT_CONFIRMED, keycloak_users=ANN_ONLY),
            [*LIVE_READ, *DISABLE_WRITE],
            NONE,
            id="not-confirmed-not-counted",
        ),
        pytest.param(
            [OFFBOARDED],
            fault("xnat", "PUT", "/enabled/false$", 500),
            result(Outcome.FAILED, failure="xnat_refused", status=500),
            [*LIVE_READ, "PUT /xapi/users/ann/enabled/false"],
            NONE,
            id="refused-not-counted",
        ),
        pytest.param(
            [OFFBOARDED],
            then_fault("PUT", "/enabled/false$", "/xapi/users/ann/$", 500),
            result(
                Outcome.SENT,
                keycloak_users=ANN_ONLY,
                status=500,
                last_write="set_enabled",
            ),
            [*LIVE_READ, *DISABLE_WRITE],
            RequestFailed,
            id="confirm-read-failed-sent",
        ),
    ],
)
def test_disable(world, people, setup, expected, requests, error):
    ex, found, error_type = run_item(world, DISABLE, people, setup)
    assert (found, sent(world), error_type) == (
        with_xnat_sent(expected, requests),
        requests,
        error,
    )


def test_disable_records_the_reads(world):
    ex, _, _ = run_item(world, DISABLE, [OFFBOARDED], no_setup)
    assert (recorded(ex.copy), ex.copy.flags["ann"].enabled) == (
        ({"ann": ANN_ONLY}, ["ann"], []),
        False,
    )


DISABLED = Person("ann", account="disabled")
ENABLE_WRITE = ["PUT /xapi/users/ann/enabled/true", "GET /xapi/users/ann/"]
VERIFY_WRITE = ["PUT /xapi/users/ann/verified/true", "GET /xapi/users/ann/"]
ENABLED_ANN = {"users": ANN_ONLY, "keycloak_users": ANN_ONLY}


def unverified(world):
    world.xnat.accounts["ann"].verified = False


@pytest.mark.parametrize(
    ("people", "setup", "expected", "requests", "error"),
    [
        pytest.param(
            [DISABLED],
            unverified,
            result(
                Outcome.APPLIED,
                enable_confirmed=True,
                verify_confirmed=True,
                **ENABLED_ANN,
            ),
            [*LIVE_READ, *ENABLE_WRITE, *VERIFY_WRITE],
            NONE,
            id="enable-and-verify",
        ),
        pytest.param(
            [DISABLED],
            no_setup,
            result(Outcome.APPLIED, enable_confirmed=True, **ENABLED_ANN),
            [*LIVE_READ, *ENABLE_WRITE],
            NONE,
            id="enable-already-verified",
        ),
        pytest.param(
            [Person("ann", account="unverified")],
            no_setup,
            result(Outcome.APPLIED, verify_confirmed=True, **ENABLED_ANN),
            [*LIVE_READ, *VERIFY_WRITE],
            NONE,
            id="verify-only",
        ),
        pytest.param(
            [DISABLED],
            put_ignored,
            result(Outcome.NOT_CONFIRMED, counted=True, **ENABLED_ANN),
            [*LIVE_READ, *ENABLE_WRITE],
            NONE,
            id="enable-not-confirmed",
        ),
        pytest.param(
            [DISABLED],
            fault("xnat", "PUT", "/enabled/true$", 500),
            result(
                Outcome.FAILED,
                failure="xnat_refused",
                status=500,
                counted=True,
                **ENABLED_ANN,
            ),
            [*LIVE_READ, "PUT /xapi/users/ann/enabled/true"],
            NONE,
            id="enable-refused",
        ),
        pytest.param(
            [DISABLED],
            then_fault("PUT", "/enabled/true$", "/xapi/users/ann/$", 500),
            result(Outcome.SENT, status=500, last_write="set_enabled", **ENABLED_ANN),
            [*LIVE_READ, *ENABLE_WRITE],
            RequestFailed,
            id="enable-confirm-read-failed",
        ),
        pytest.param(
            [Person("ann", account="unverified")],
            lambda w: w.xnat.faults.add("PUT", "/verified/true$", 500),
            result(
                Outcome.FAILED,
                failure="xnat_refused",
                status=500,
                counted=True,
                **ENABLED_ANN,
            ),
            [*LIVE_READ, "PUT /xapi/users/ann/verified/true"],
            NONE,
            id="verify-refused",
        ),
        pytest.param(
            [DISABLED],
            lambda w: (unverified(w), w.xnat.faults.add("PUT", "/verified/true$", 500)),
            result(
                Outcome.FAILED,
                failure="xnat_refused",
                status=500,
                counted=True,
                enable_confirmed=True,
                **ENABLED_ANN,
            ),
            [*LIVE_READ, *ENABLE_WRITE, "PUT /xapi/users/ann/verified/true"],
            NONE,
            id="verify-refused-after-enable",
        ),
        pytest.param(
            [DISABLED],
            lambda w: (unverified(w), w.xnat.faults.add("PUT", "/verified/true$", 503)),
            result(
                Outcome.FAILED,
                failure="outcome_unknown",
                status=503,
                enable_confirmed=True,
                **ENABLED_ANN,
            ),
            [*LIVE_READ, *ENABLE_WRITE, "PUT /xapi/users/ann/verified/true"],
            Unavailable,
            id="verify-unanswered-after-enable",
        ),
        pytest.param(
            [DISABLED],
            lambda w: (
                unverified(w),
                w.xnat.faults.add("PUT", "/verified/true$", 401, 2),
            ),
            result(Outcome.APPLIED, enable_confirmed=True, **ENABLED_ANN),
            [*LIVE_READ, *ENABLE_WRITE, *[VERIFY_WRITE[0]] * 2],
            SigninRejected,
            id="verify-credentials-refused-after-enable",
        ),
        pytest.param(
            [DISABLED],
            lambda w: (unverified(w), w.xnat.faults.add("PUT", "/verified/true$", 403)),
            result(Outcome.APPLIED, enable_confirmed=True, **ENABLED_ANN),
            [*LIVE_READ, *ENABLE_WRITE, VERIFY_WRITE[0]],
            AccessRefused,
            id="verify-access-refused-after-enable",
        ),
        pytest.param(
            [DISABLED],
            lambda w: (
                unverified(w),
                w.xnat.faults.add("PUT", "/verified/true$", 401),
                before(
                    "PUT",
                    "/verified/true$",
                    lambda w: w.xnat.faults.add("GET", "/buildInfo$", 500),
                )(w),
            ),
            result(Outcome.APPLIED, enable_confirmed=True, **ENABLED_ANN),
            [*LIVE_READ, *ENABLE_WRITE, VERIFY_WRITE[0]],
            SigninFailed,
            id="verify-signin-failed-after-enable",
        ),
        pytest.param(
            [Person("ann", account="unverified")],
            put_ignored,
            result(Outcome.NOT_CONFIRMED, counted=True, **ENABLED_ANN),
            [*LIVE_READ, *VERIFY_WRITE],
            NONE,
            id="verify-not-confirmed",
        ),
        pytest.param(
            [DISABLED],
            lambda w: (
                unverified(w),
                then_fault("PUT", "/verified/true$", "/xapi/users/ann/$", 500)(w),
            ),
            result(
                Outcome.SENT,
                status=500,
                last_write="set_verified",
                enable_confirmed=True,
                **ENABLED_ANN,
            ),
            [*LIVE_READ, *ENABLE_WRITE, *VERIFY_WRITE],
            RequestFailed,
            id="verify-confirm-read-failed",
        ),
        pytest.param(
            [DISABLED],
            lambda w: setattr(w.xnat.accounts["ann"], "last_modified", 0),
            result(Outcome.APPLIED, enable_confirmed=True, **ENABLED_ANN),
            [*LIVE_READ, *ENABLE_WRITE],
            NONE,
            id="enable-whatever-last-modified",
        ),
        pytest.param(
            [Person("ann", groups=(), account="disabled")],
            no_setup,
            result(Outcome.DROPPED, keycloak_users=ANN_ONLY),
            LIVE_READ,
            NONE,
            id="not-approved-dropped",
        ),
        pytest.param(
            [ANN],
            no_setup,
            result(Outcome.DROPPED, **ENABLED_ANN),
            LIVE_READ,
            NONE,
            id="enabled-and-verified-dropped",
        ),
        pytest.param(
            [Person("ann", account=None)],
            lambda w: setattr(w.xnat.add("ann"), "enabled", False),
            AccountResult(Outcome.DROPPED),
            ["GET /xapi/users/authDetails/ann/"],
            NONE,
            id="local-dropped",
        ),
    ],
)
def test_enable(world, people, setup, expected, requests, error):
    ex, found, error_type = run_item(world, ENABLE, people, setup)
    assert (found, sent(world), error_type) == (
        with_xnat_sent(expected, requests),
        requests,
        error,
    )


@pytest.mark.parametrize(
    ("answer", "times", "error"),
    [(503, 1, Unavailable), (401, 2, SigninRejected)],
    ids=["unanswered", "credentials-refused"],
)
def test_failed_verify_only_propagates(world, answer, times, error):
    """Without a confirmed enable there is nothing to report first."""
    world.people(Person("ann", account="unverified"))
    world.xnat.faults.add("PUT", "/verified/true$", answer, times)
    ex = Executor(world.xnat_client(), world.kc_client(), InMemoryCopy())
    with pytest.raises(error):
        ex.apply_account(ENABLE, PROTECTED)


NEW = Person("ann", account=None)
CREATED = result(Outcome.APPLIED, xnat_sent=True)


def account_without_row(world, login="ann"):
    account = world.xnat.add(login)
    account.local_row = False


def link_not_saved(world):
    create = world.xnat._create

    def create_then_lose_the_link():
        answer = create()
        world.xnat.accounts["ann"].links.clear()
        return answer

    world.xnat._create = create_then_lose_the_link


def kc_names(first="Ann", last="Lee", email="ann@example.org"):
    def setup(world):
        user = world.kc.users["ann"]
        user.first_name, user.last_name, user.email = first, last, email

    return setup


@pytest.mark.parametrize(
    ("people", "setup", "expected", "requests", "error"),
    [
        pytest.param(
            [NEW], no_setup, CREATED, NO_ACCOUNT + CONFIRM_CREATE, NONE, id="applied"
        ),
        pytest.param(
            [NEW],
            kc_names(" Ann ", " Lee ", " ann@example.org "),
            CREATED,
            NO_ACCOUNT + CONFIRM_CREATE,
            NONE,
            id="values-stripped",
        ),
        pytest.param(
            [ANN],
            no_setup,
            result(Outcome.DROPPED),
            CREATE_READ,
            NONE,
            id="already-linked",
        ),
        pytest.param(
            [NEW],
            lambda w: w.xnat.add("Ann"),
            CREATED,
            NO_ACCOUNT + CONFIRM_CREATE,
            NONE,
            id="case-differs",
        ),
        pytest.param(
            [NEW, Person("bob", login="ann")],
            no_setup,
            result(Outcome.BLOCKED, blocked=BlockReason.LOGIN_TAKEN),
            CREATE_READ,
            NONE,
            id="taken-other-link",
        ),
        pytest.param(
            [NEW],
            lambda w: w.xnat.add("ann"),
            result(Outcome.BLOCKED, blocked=BlockReason.LOGIN_TAKEN),
            CREATE_READ,
            NONE,
            id="taken-local-account",
        ),
        pytest.param(
            [NEW],
            account_without_row,
            result(Outcome.BLOCKED, blocked=BlockReason.LOGIN_TAKEN, retry_links="ann"),
            NO_ACCOUNT,
            NONE,
            id="account-without-row",
        ),
        pytest.param(
            [NEW],
            fault("xnat", "GET", "authDetails/ann/$", 400),
            result(Outcome.BLOCKED, blocked=BlockReason.LOGIN_TAKEN),
            CREATE_READ,
            NONE,
            id="unreadable-login",
        ),
        pytest.param(
            [NEW],
            kc_names(first="A<b"),
            result(Outcome.BLOCKED, blocked=BlockReason.CREATE_REJECTED, status=400),
            [*NO_ACCOUNT, "POST /xapi/users"],
            NONE,
            id="rejected-400",
        ),
        pytest.param(
            [NEW],
            fault("xnat", "POST", "/xapi/users$", 404),
            result(Outcome.BLOCKED, blocked=BlockReason.CREATE_REJECTED, status=404),
            [*NO_ACCOUNT, "POST /xapi/users"],
            NONE,
            id="rejected-404",
        ),
        pytest.param(
            [NEW],
            fault("xnat", "POST", "/xapi/users$", 422),
            result(Outcome.BLOCKED, blocked=BlockReason.CREATE_REJECTED, status=422),
            [*NO_ACCOUNT, "POST /xapi/users"],
            NONE,
            id="rejected-422",
        ),
        pytest.param(
            [NEW],
            before("POST", "/xapi/users$", lambda w: w.xnat.add("ann", user="ann")),
            result(Outcome.DROPPED),
            [*NO_ACCOUNT, "POST /xapi/users", "GET /xapi/users/authDetails/ann/"],
            NONE,
            id="409-own-link",
        ),
        pytest.param(
            [NEW],
            before("POST", "/xapi/users$", lambda w: w.xnat.add("ann", user="bob")),
            result(Outcome.BLOCKED, blocked=BlockReason.LOGIN_TAKEN),
            [*NO_ACCOUNT, "POST /xapi/users", "GET /xapi/users/authDetails/ann/"],
            NONE,
            id="409-other-link",
        ),
        pytest.param(
            [NEW],
            before("POST", "/xapi/users$", account_without_row),
            result(Outcome.FAILED, failure="xnat_refused", status=409),
            [*NO_ACCOUNT, "POST /xapi/users", "GET /xapi/users/authDetails/ann/"],
            NONE,
            id="409-no-row",
        ),
        pytest.param(
            [NEW],
            before(
                "POST",
                "/xapi/users$",
                lambda w: (
                    w.xnat.add("ann", user="ann"),
                    w.xnat.faults.add("GET", "authDetails/ann/$", 500),
                ),
            ),
            result(Outcome.FAILED, failure="xnat_refused", status=500),
            [*NO_ACCOUNT, "POST /xapi/users", "GET /xapi/users/authDetails/ann/"],
            NONE,
            id="409-read-failed",
        ),
        pytest.param(
            [NEW],
            link_not_saved,
            result(Outcome.NOT_CONFIRMED),
            NO_ACCOUNT + CONFIRM_CREATE,
            NONE,
            id="2xx-without-link",
        ),
        pytest.param(
            [NEW],
            then_fault("POST", "/xapi/users$", "authDetails/ann/$", 500),
            result(Outcome.SENT, status=500, last_write="create"),
            [*NO_ACCOUNT, "POST /xapi/users", "GET /xapi/users/authDetails/ann/"],
            RequestFailed,
            id="confirm-read-failed",
        ),
        pytest.param(
            [NEW],
            lambda w: setattr(w.xnat, "fail_link_save", True),
            result(Outcome.FAILED, failure="xnat_refused", status=500, counted=True),
            [*NO_ACCOUNT, "POST /xapi/users"],
            NONE,
            id="500",
        ),
        pytest.param(
            [NEW],
            fault("xnat", "POST", "/xapi/users$", 302),
            result(Outcome.FAILED, failure="xnat_refused", status=302, counted=True),
            [*NO_ACCOUNT, "POST /xapi/users"],
            NONE,
            id="redirect-counted",
        ),
        pytest.param(
            [Person("ann", groups=(), account=None)],
            no_setup,
            result(Outcome.DROPPED),
            ["KC user ann", "KC groups"],
            NONE,
            id="not-approved-no-xnat-request",
        ),
        pytest.param(
            [NEW],
            lambda w: w.kc.delete_user("ann"),
            result(Outcome.DROPPED),
            ["KC user ann"],
            NONE,
            id="deleted-user-dropped",
        ),
        pytest.param(
            [Person("ann", account=None, profile=False)],
            no_setup,
            result(Outcome.BLOCKED, blocked=BlockReason.NO_PROFILE),
            ["KC user ann", "KC groups"],
            NONE,
            id="no-profile-no-xnat-request",
        ),
        pytest.param(
            [NEW],
            fault("xnat", "GET", "authDetails/ann/$", 500),
            result(Outcome.FAILED, failure="xnat_refused", status=500),
            CREATE_READ,
            NONE,
            id="auth-read-failed",
        ),
        pytest.param(
            [NEW],
            fault("xnat", "GET", "/xapi/users/ann/$", 404),
            result(Outcome.FAILED, failure="xnat_refused", status=404),
            NO_ACCOUNT,
            NONE,
            id="account-read-failed",
        ),
    ],
)
def test_create(world, people, setup, expected, requests, error):
    ex, found, error_type = run_item(world, CREATE, people, setup)
    assert (found, sent(world), error_type) == (
        with_xnat_sent(expected, requests),
        requests,
        error,
    )


@pytest.mark.parametrize(
    ("first", "last", "names"),
    [
        pytest.param("", "", ("ann", "ann"), id="no-names"),
        pytest.param("Ann", " ", ("Ann", "ann"), id="blank-last-name"),
        pytest.param("", "Lee", ("ann", "Lee"), id="no-first-name"),
        pytest.param(" Ann ", "Lee", ("Ann", "Lee"), id="names-stripped"),
    ],
)
def test_create_sends_the_username_for_a_missing_name(world, first, last, names):
    def blank(w):
        kc_user = w.kc.users["ann"]
        kc_user.first_name, kc_user.last_name = first, last

    _, found, _ = run_item(world, CREATE, [NEW], blank)
    assert (found, world.xnat.accounts["ann"].names) == (
        CREATED,
        (*names, "ann@example.org"),
    )


@pytest.mark.parametrize(
    ("user", "reason"),
    [
        pytest.param("1ann", BlockReason.INVALID_LOGIN, id="invalid-login"),
        pytest.param("current", BlockReason.INVALID_LOGIN, id="fixed-path-login"),
        pytest.param("admin", BlockReason.PROTECTED_LOGIN, id="protected-login"),
    ],
)
def test_create_blocked_by_login_sends_no_xnat_request(world, user, reason):
    world.people(Person(user, account=None))
    ex = Executor(world.xnat_client(), world.kc_client(), InMemoryCopy())
    world.xnat.requests.clear()
    found = ex.apply_account(
        AccountChange(AccountAction.CREATE, user, user=user), PROTECTED
    )
    assert (found, sent(world)) == (
        result(Outcome.BLOCKED, blocked=reason),
        [f"KC user {user}", "KC groups"],
    )


@pytest.mark.parametrize(
    ("setup", "expected"),
    [
        pytest.param(no_setup, ({"ann": ANN_ONLY}, ["ann"], []), id="applied"),
        pytest.param(account_without_row, ({}, ["ann"], []), id="no-row-not-recorded"),
        pytest.param(
            fault("xnat", "GET", "authDetails/ann/$", 400),
            ({}, [], ["ann"]),
            id="unreadable",
        ),
        pytest.param(
            before("POST", "/xapi/users$", account_without_row),
            ({}, [], []),
            id="409-no-row-not-recorded",
        ),
        pytest.param(
            lambda w: w.xnat.add("ann", user="bob"),
            ({"ann": frozenset({"bob"})}, [], []),
            id="linked-elsewhere-recorded",
        ),
    ],
)
def test_create_records_the_reads(world, setup, expected):
    ex, _, _ = run_item(world, CREATE, [NEW], setup)
    assert recorded(ex.copy) == expected


@pytest.mark.parametrize(
    ("change", "people", "setup", "expected"),
    [
        pytest.param(
            DISABLE,
            [OFFBOARDED],
            fault("xnat", "GET", "authDetails/ann/$", 500),
            AccountResult(
                Outcome.FAILED, failure="xnat_refused", status=500, xnat_sent=True
            ),
            id="xnat-refused",
        ),
        pytest.param(
            DISABLE,
            [OFFBOARDED],
            fault("xnat", "GET", "/xapi/users/ann/$", 200),
            AccountResult(
                Outcome.FAILED, failure="bad_response", status=200, xnat_sent=True
            ),
            id="xnat-bad-response",
        ),
        pytest.param(
            ENABLE,
            [DISABLED],
            fault("kc", "GET", "/users$", 500),
            AccountResult(
                Outcome.FAILED, failure="keycloak_failed", status=500, xnat_sent=True
            ),
            id="keycloak-refused",
        ),
        pytest.param(
            ENABLE,
            [DISABLED],
            fault("kc", "GET", "/groups$", 200),
            AccountResult(
                Outcome.FAILED, failure="keycloak_failed", status=200, xnat_sent=True
            ),
            id="keycloak-bad-response",
        ),
        pytest.param(
            CREATE,
            [NEW],
            fault("kc", "GET", "/users$", 500),
            AccountResult(Outcome.FAILED, failure="keycloak_failed", status=500),
            id="create-keycloak-refused",
        ),
    ],
)
def test_live_read_failure(world, change, people, setup, expected):
    """A failed live read fails only the item, is never counted, and keeps
    `keycloak_read` False until Keycloak answered; `xnat_sent` is True once
    the item sent XNAT a request."""
    _, found, error_type = run_item(world, change, people, setup)
    assert (found, error_type) == (expected, NONE)


@pytest.mark.parametrize(
    ("service", "pattern"),
    [
        pytest.param("xnat", "authDetails/ann/$", id="xnat-unavailable"),
        pytest.param("kc", "/users$", id="keycloak-unavailable"),
    ],
)
def test_live_read_outage_propagates(world, service, pattern):
    world.people(DISABLED)
    getattr(world, service).faults.add("GET", pattern, 503)
    ex = Executor(world.xnat_client(), world.kc_client(), InMemoryCopy())
    with pytest.raises(Unavailable):
        ex.apply_account(ENABLE, PROTECTED)


@pytest.mark.parametrize(
    ("enabled", "require_enabled", "fault_status", "expected", "flags"),
    [
        pytest.param(True, True, None, Outcome.APPLIED, ["ann_x"], id="enabled"),
        pytest.param(False, True, None, Outcome.DROPPED, ["ann_x"], id="disabled"),
        pytest.param(
            False, False, None, Outcome.APPLIED, [], id="not-required-not-read"
        ),
        pytest.param(True, True, 500, Outcome.FAILED, [], id="account-read-failed"),
    ],
)
def test_grant_require_enabled(
    world, ex, enabled, require_enabled, fault_status, expected, flags
):
    world.xnat.accounts["ann_x"].enabled = enabled
    if fault_status:
        world.xnat.faults.add("GET", "/xapi/users/ann_x/$", fault_status)
    found = ex.apply(grant("ann_x"), check(), PROTECTED, require_enabled)
    assert (found.outcome, sorted(ex.copy.flags)) == (expected, flags)
    account_reads = world.xnat.log.count(("GET", "/xapi/users/ann_x/"))
    assert account_reads == int(require_enabled)


def test_profiles_passes_the_answer_through(world, ex):
    assert sorted(ex.profiles()) == ["admin", "ann_x", "bob_x", OWN]
