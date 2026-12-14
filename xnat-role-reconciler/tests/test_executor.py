"""List reads, auth links, protected settings, live read and changes against both fakes."""

import httpx2 as httpx
import pytest

from conftest import ADMIN, FORMS, OWN, check, grant, mapping, remove
from scout_xnat_role_reconciler.errors import BadResponse, SigninRejected, Unavailable
from scout_xnat_role_reconciler.executor import Executor, ReadResult
from scout_xnat_role_reconciler.model import (
    SCOUT_ADMIN,
    SCOUT_USER,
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
