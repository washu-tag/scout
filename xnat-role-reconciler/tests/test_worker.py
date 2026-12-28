"""Scenarios through `Worker.step` with both fakes and a fake clock."""

import collections
import logging
from dataclasses import replace

import httpx2 as httpx
import pytest

from conftest import (
    ADMIN,
    FORMS,
    OWN,
    Person,
    World,
    events,
    make_world,
    mapping,
    no_unexpected_calls,
    remove,
)
from scout_xnat_role_reconciler import shutdown
from scout_xnat_role_reconciler import worker as worker_module
from scout_xnat_role_reconciler.errors import SigninRejected, Unavailable
from scout_xnat_role_reconciler.executor import AccountResult
from scout_xnat_role_reconciler.metrics import FAILURE_REASONS, Metrics
from scout_xnat_role_reconciler.model import (
    SCOUT_ADMIN,
    SCOUT_USER,
    AccountAction,
    AccountChange,
    AccountPlan,
    AccountSyncMode,
    Outcome,
)
from scout_xnat_role_reconciler.report import States, report_account_change
from scout_xnat_role_reconciler.state import FullReadKind, Step, StepKind
from scout_xnat_role_reconciler.worker import Item, Order, Wait
from test_monitoring_files import ALERT_DIR, THRESHOLD


@pytest.fixture
def realm(world):
    """ann is an administrator with an account; bob is a user with an account."""
    world.kc.add_user("ann", SCOUT_USER, SCOUT_ADMIN)
    world.kc.add_user("bob", SCOUT_USER)
    world.xnat.add("ann_x", "Administrator", user="ann")
    world.xnat.add("bob_x", user="bob")
    return world


@pytest.fixture(autouse=True)
def _info_logs(caplog):
    caplog.set_level(logging.INFO, logger="xnat-role-reconciler")


def levels(caplog, name):
    return [
        r.levelno
        for r in caplog.records
        if r.getMessage() == f"event={name}"
        or r.getMessage().startswith(f"event={name} ")
    ]


def events_of(world, method):
    return [entry for entry in world.xnat.log if entry[0] == method]


def change_failures(world):
    name = "scout_xnat_role_reconciler_change_failures_total{"
    return sum(
        float(line.rpartition(" ")[2])
        for line in world.metrics.render().decode().splitlines()
        if line.startswith(name)
    )


def started(world):
    world.settle()
    world.tick()
    return world


def test_unexpected_request_in_a_step_fails_the_test(realm):
    started(realm)
    client = realm.worker.executor.xnat
    client.site_setting = lambda name: client._request("odd", "GET", "/xapi/odd")
    realm.kc.leave("ann", SCOUT_ADMIN)
    realm.tick()
    assert realm.metric("step_errors_total") == 1
    with pytest.raises(pytest.fail.Exception, match="GET /xapi/odd"):
        no_unexpected_calls(realm)
    realm.xnat.unexpected.clear()


class TestStartup:
    def test_fill_then_grant_within_one_check(self, realm):
        realm.kc.add_user("bob", SCOUT_ADMIN)
        realm.settle()
        assert realm.worker.copy.full_read_done
        assert "Administrator" not in realm.xnat.roles_of("bob_x")
        realm.tick()
        assert "Administrator" in realm.xnat.roles_of("bob_x")
        assert realm.metric("changes_total", action="grant", role="Administrator") == 1

    def test_no_pending_or_local_before_the_fill_ends(self, realm, caplog):
        realm.kc.add_user("carol", SCOUT_ADMIN)
        realm.xnat.add("loc", "Administrator")
        realm.worker.step()
        assert (
            events(caplog, "pending_user") == []
            and events(caplog, "local_holder") == []
        )
        realm.settle()
        realm.tick()
        assert (
            len(events(caplog, "pending_user")) == 1
            and len(events(caplog, "local_holder")) == 1
        )

    def test_fill_reads_each_auth_link_once_and_the_refresh_again(self, world):
        """The holder read may read a holder's auth links first; the fill reuses them."""
        holders = [f"h{i:04}" for i in range(1000)]
        for user in holders:
            world.kc.add_user(user, SCOUT_USER, SCOUT_ADMIN)
            world.xnat.add(f"{user}_x", "Administrator", user=user)
        worker = world.worker
        while not worker.copy.full_read_done:
            world.clock.advance(worker.step())
        reads = collections.Counter(
            p for m, p in world.xnat.log if "/authDetails/" in p
        )
        assert reads["/xapi/users/authDetails/h0999_x/"] == 1
        assert max(reads.values()) == 1
        world.clock.advance(world.tuning.daily_refresh_interval)
        worker.step()
        while worker.full_read is not None:
            world.clock.advance(worker.step())
        after = collections.Counter(
            p for m, p in world.xnat.log if "/authDetails/" in p
        )
        assert {after[p] for p in reads} == {2}

    def test_ready_after_first_check(self, realm):
        assert realm.worker.ready is False
        realm.worker.step()
        assert realm.worker.ready is True


class TestRemoval:
    @pytest.mark.parametrize(
        ("change", "reason"),
        [
            (lambda kc: kc.leave("ann", SCOUT_ADMIN), "not_member"),
            (lambda kc: kc.add_user("ann", enabled=False), "user_disabled"),
            (lambda kc: kc.delete_user("ann"), "user_missing"),
            (
                lambda kc: (kc.delete_user("ann"), kc.add_user("ann2", SCOUT_ADMIN)),
                "user_missing",
            ),
            (
                lambda kc: (kc.leave("ann", SCOUT_ADMIN), kc.leave("ann", SCOUT_USER)),
                "not_member",
            ),
        ],
        ids=[
            "leave-group",
            "disable",
            "delete",
            "rename",
            "offboard",
        ],
    )
    def test_removed_within_one_check(self, realm, caplog, change, reason):
        started(realm)
        change(realm.kc)
        realm.tick()
        assert "Administrator" not in realm.xnat.roles_of("ann_x")
        [line] = events(caplog, "role_removed")
        assert (
            f"reason={reason}" in line
            and "login=ann_x" in line
            and "keycloak_user=ann" in line
        )
        assert "dry_run=false" in line

    def test_emptied_group_removes_every_holder(self, realm):
        realm.kc.add_user("bob", SCOUT_ADMIN)
        started(realm)
        realm.kc.members[SCOUT_ADMIN].clear()
        realm.tick()
        assert "Administrator" not in realm.xnat.roles_of(
            "ann_x"
        ) | realm.xnat.roles_of("bob_x")

    def test_many_removals_applied_one_at_a_time(self, realm):
        """Paced, removals first."""
        for i in range(5):
            realm.kc.add_user(f"u{i}", SCOUT_USER, SCOUT_ADMIN)
            realm.xnat.add(f"u{i}_x", "Administrator", user=f"u{i}")
        started(realm)
        for i in range(5):
            realm.kc.leave(f"u{i}", SCOUT_ADMIN)
        realm.clock.slept.clear()
        realm.tick()
        assert all(
            "Administrator" not in realm.xnat.roles_of(f"u{i}_x") for i in range(5)
        )
        assert sum(1 for s in realm.clock.slept if 0 < s <= 0.1 + 1e-9) >= 5

    def test_holder_read_finds_a_hand_grant_in_the_same_check(self, realm):
        """A departure triggers the holder read, which finds the hand grant."""
        started(realm)
        realm.xnat.add("hand", "Administrator", user="zed")
        realm.kc.leave("ann", SCOUT_ADMIN)
        realm.tick()
        assert "Administrator" not in realm.xnat.roles_of("hand")
        assert "Administrator" not in realm.xnat.roles_of("ann_x")

    def test_two_role_rows_removed_one_delete_per_check(self, realm, caplog):
        realm.xnat.accounts["ann_x"].old_roles.add("Administrator")
        started(realm)
        realm.kc.leave("ann", SCOUT_ADMIN)
        realm.tick()
        assert len(events_of(realm, "DELETE")) == 1
        assert "Administrator" in realm.xnat.roles_of("ann_x")
        [line] = events(caplog, "role_remains")
        assert line == "event=role_remains login=ann_x role=Administrator"
        assert events(caplog, "change_failed") == []
        assert change_failures(realm) == 0
        assert ("ann_x", "Administrator") in realm.worker.due_since
        realm.tick()
        assert len(events_of(realm, "DELETE")) == 2
        assert "Administrator" not in realm.xnat.roles_of("ann_x")
        assert realm.worker.due_since == {}
        assert realm.metric("changes_total", action="remove", role="Administrator") == 1

    def test_failed_removal_retried_next_check_and_counted(self, realm, caplog):
        """Each failed attempt adds to `change_failures_total`, the metric behind
        the alert "XNAT Role Reconciler: Change Keeps Failing"."""
        started(realm)
        realm.kc.leave("ann", SCOUT_ADMIN)
        realm.xnat.refuse_admin_removal = 409
        realm.tick()
        realm.tick()
        assert (
            realm.metric(
                "change_failures_total",
                action="remove",
                role="Administrator",
                reason="xnat_refused",
            )
            == 2
        )
        assert "status=409" in events(caplog, "change_failed")[0]
        realm.xnat.refuse_admin_removal = None
        realm.tick()
        assert "Administrator" not in realm.xnat.roles_of("ann_x")

    def test_same_change_failure_logged_once_at_error(self, realm, caplog):
        caplog.set_level(logging.DEBUG, logger="xnat-role-reconciler")
        started(realm)
        realm.kc.leave("ann", SCOUT_ADMIN)
        realm.xnat.refuse_admin_removal = 409
        for _ in range(3):
            realm.tick()
        assert levels(caplog, "change_failed") == [
            logging.ERROR,
            logging.DEBUG,
            logging.DEBUG,
        ]
        realm.xnat.refuse_admin_removal = None
        realm.tick()
        realm.kc.add_user("ann", SCOUT_USER, SCOUT_ADMIN)
        realm.tick()
        realm.kc.leave("ann", SCOUT_ADMIN)
        realm.xnat.refuse_admin_removal = 409
        realm.tick()
        assert levels(caplog, "change_failed").count(logging.ERROR) == 2

    def test_failure_of_a_change_planned_again_later_is_an_error_again(
        self, realm, caplog
    ):
        """The change leaves the plan while the user is back in the group; when
        it returns and fails the same way, the failure is logged at ERROR."""
        started(realm)
        realm.kc.leave("ann", SCOUT_ADMIN)
        realm.xnat.refuse_admin_removal = 409
        realm.tick()
        realm.kc.add_user("ann", SCOUT_USER, SCOUT_ADMIN)
        realm.tick()
        realm.kc.leave("ann", SCOUT_ADMIN)
        realm.tick()
        assert levels(caplog, "change_failed") == [logging.ERROR, logging.ERROR]

    def test_removal_not_confirmed_stays_due(self, realm, caplog):
        started(realm)
        realm.kc.leave("ann", SCOUT_ADMIN)
        realm.xnat._delete = lambda login, role: httpx.Response(200)
        realm.tick()
        realm.tick()
        assert len(events_of(realm, "DELETE")) == 2
        assert len(events(caplog, "role_remains")) == 2
        assert change_failures(realm) == 0
        assert (
            realm.metric("oldest_due_removal_age_seconds", role="Administrator") >= 60
        )

    def test_grant_not_confirmed_counted(self, realm):
        started(realm)
        realm.kc.add_user("bob", SCOUT_ADMIN)
        realm.xnat._put = lambda login, role: httpx.Response(200)
        realm.tick()
        assert (
            realm.metric(
                "change_failures_total",
                action="grant",
                role="Administrator",
                reason="not_confirmed",
            )
            == 1
        )

    @pytest.mark.parametrize(
        ("answer", "backoff"),
        [(httpx.ReadTimeout("slow"), 1), (500, 0)],
        ids=["unavailable", "refused"],
    )
    @pytest.mark.parametrize("action", ["grant", "remove"])
    def test_change_logged_when_the_confirming_read_fails(
        self, realm, caplog, answer, backoff, action
    ):
        """XNAT accepted the write, so the audit line is written and the failed
        read is counted; an outage still counts toward the XNAT back-off."""
        started(realm)
        if action == "grant":
            realm.kc.add_user("bob", SCOUT_ADMIN)
            login, method, name = "bob_x", "_put", "role_granted"
        else:
            realm.kc.leave("ann", SCOUT_ADMIN)
            login, method, name = "ann_x", "_delete", "role_removed"
        write = getattr(realm.xnat, method)

        def then_fail(login, role):
            realm.xnat.faults.add("GET", f"/xapi/users/{login}/roles$", answer)
            return write(login=login, role=role)

        setattr(realm.xnat, method, then_fail)
        realm.tick()
        [line] = events(caplog, name)
        assert f"login={login}" in line
        assert "confirmed=false" in line
        assert events(caplog, "change_failed") == []
        assert (
            realm.metric(
                "change_failures_total",
                action=action,
                role="Administrator",
                reason="confirm_read_failed",
            )
            == 1
        )
        assert change_failures(realm) == 1
        assert realm.worker.streak["xnat"] == backoff

    def test_bad_response_counted(self, realm):
        started(realm)
        realm.kc.leave("ann", SCOUT_ADMIN)
        realm.xnat.faults.add("GET", "/xapi/users/ann_x/roles", 200, times=10)
        realm.tick()
        assert (
            realm.metric(
                "change_failures_total",
                action="remove",
                role="Administrator",
                reason="bad_response",
            )
            == 1
        )

    def test_oldest_due_removal_age_grows_then_clears(self, realm):
        started(realm)
        realm.kc.leave("ann", SCOUT_ADMIN)
        realm.xnat.refuse_admin_removal = 500
        realm.tick()
        realm.tick()
        assert (
            realm.metric("oldest_due_removal_age_seconds", role="Administrator") >= 60
        )
        realm.xnat.refuse_admin_removal = None
        realm.tick()
        assert realm.metric("oldest_due_removal_age_seconds", role="Administrator") == 0

    def test_removal_no_longer_due_clears_its_age(self, realm):
        """The user is back before the refused removal succeeds."""
        started(realm)
        realm.kc.leave("ann", SCOUT_ADMIN)
        realm.xnat.refuse_admin_removal = 500
        realm.tick()
        realm.kc.add_user("ann", SCOUT_ADMIN)
        realm.tick()
        assert realm.worker.due_since == {}
        assert realm.metric("oldest_due_removal_age_seconds", role="Administrator") == 0

    def test_reason_gone_at_live_read_dropped(self, realm, caplog):
        started(realm)
        realm.kc.leave("ann", SCOUT_ADMIN)
        worker = realm.worker
        worker.clock.advance(60)
        worker.step()
        realm.kc.add_user("ann", SCOUT_ADMIN)
        realm.settle()
        assert "Administrator" in realm.xnat.roles_of("ann_x")
        assert events(caplog, "change_dropped")


class TestCorrections:
    def test_hand_grant_removed_at_the_next_check(self, realm, caplog):
        """No Keycloak change and no daily refresh needed."""
        realm.kc.add_user("zed", SCOUT_USER)
        realm.xnat.add("zed_x", user="zed")
        started(realm)
        realm.xnat.accounts["zed_x"].roles.add("Administrator")
        realm.tick()
        assert "Administrator" not in realm.xnat.roles_of("zed_x")
        assert "reason=not_member" in events(caplog, "role_removed")[0]
        assert realm.worker.full_read is None

    def test_hand_removal_granted_again_at_the_next_check(self, realm):
        started(realm)
        realm.xnat.accounts["ann_x"].roles.clear()
        realm.tick()
        assert "Administrator" in realm.xnat.roles_of("ann_x")
        assert realm.worker.full_read is None

    def test_local_holder_linked_by_hand_handled_at_its_re_read(self, realm):
        realm.xnat.add("loc", "Administrator")
        started(realm)
        assert realm.worker.copy.links["loc"] == frozenset()
        realm.xnat.accounts["loc"].links.append(("openid", "keycloak", "bob"))
        realm.tick()
        assert "Administrator" in realm.xnat.roles_of("loc")
        realm.tick(realm.tuning.pending_read_interval)
        assert realm.worker.copy.links["loc"] == {"bob"}
        assert "Administrator" not in realm.xnat.roles_of("loc")
        assert realm.metric("local_holders", role="Administrator", login="loc") is None

    def test_local_holder_linked_to_a_member_kept(self, realm):
        realm.xnat.add("loc", "Administrator")
        started(realm)
        realm.xnat.accounts["loc"].links.append(("openid", "keycloak", "ann"))
        realm.tick(realm.tuning.pending_read_interval)
        assert "Administrator" in realm.xnat.roles_of("loc")
        assert realm.metric("managed_holders", role="Administrator") == 2

    def test_daily_refresh_anchored_on_start(self, realm, caplog):
        started(realm)
        realm.tick(realm.tuning.daily_refresh_interval)
        assert len(events(caplog, "full_read_complete")) == 2
        assert "kind=daily_refresh" in events(caplog, "full_read_complete")[1]
        assert (
            realm.metric("full_read_complete_timestamp_seconds", kind="daily_refresh")
            is not None
        )


class TestIdentity:
    def test_migrated_account_found_through_its_link(self, realm):
        realm.kc.add_user("dan", SCOUT_USER, SCOUT_ADMIN)
        realm.xnat.add("legacy01", user="dan")
        started(realm)
        assert "Administrator" in realm.xnat.roles_of("legacy01")

    @pytest.mark.parametrize("ending", ["json", "xml"])
    def test_login_ending_like_a_format_is_not_another_account(self, realm, ending):
        realm.xnat.add(f"ann_x.{ending}")
        realm.xnat.add(f"bob_x.{ending}", "Administrator", user="ann")
        started(realm)
        realm.tick()
        assert "Administrator" not in realm.xnat.roles_of(f"ann_x.{ending}")
        assert "Administrator" in realm.xnat.roles_of(f"bob_x.{ending}")

    def test_account_with_two_links_needs_both_counted(self, realm):
        realm.xnat.add("shared", "Administrator", users=("ann", "bob"))
        started(realm)
        realm.tick()
        assert "Administrator" not in realm.xnat.roles_of("shared")

    def test_deleted_and_recreated_user(self, realm):
        started(realm)
        realm.kc.delete_user("ann")
        realm.tick()
        realm.kc.add_user("ann", SCOUT_USER, SCOUT_ADMIN)
        realm.tick()
        assert "Administrator" in realm.xnat.roles_of("ann_x")

    def test_holder_without_an_account_kept_across_full_reads(self, realm, caplog):
        """XNAT can list a holder that its login list lacks."""
        holders = realm.xnat._holders
        ghost = {"ghost"}

        def with_ghost(role):
            listed = holders(role)
            if role != "Administrator":
                return listed
            return httpx.Response(200, json=sorted(set(listed.json()) | ghost))

        realm.xnat._holders = with_ghost
        started(realm)
        realm.tick(realm.tuning.daily_refresh_interval)
        assert "kind=daily_refresh" in events(caplog, "full_read_complete")[-1]
        assert "ghost" in realm.worker.copy.links
        assert sum("login=ghost" in m for m in events(caplog, "local_holder")) == 1
        ghost.clear()
        realm.tick(realm.tuning.daily_refresh_interval)
        assert "ghost" not in realm.worker.copy.links

    def test_local_account_never_changed(self, realm):
        realm.xnat.add("loc", "Administrator")
        started(realm)
        realm.tick()
        assert "Administrator" in realm.xnat.roles_of("loc")
        assert realm.metric("local_holders", role="Administrator", login="loc") == 1


def run_for(world, seconds):
    """Run the worker for `seconds` of fake time, however long its queue."""
    end = world.clock.now() + seconds
    while world.clock.now() < end:
        world.clock.advance(world.worker.step())


class TestLocalAndUnreadHolders:
    LOCAL = 700

    def add_local_holders(self, world, count):
        for i in range(count):
            world.xnat.add(f"loc{i:04}", "Administrator")

    def test_many_local_holders_block_no_change(self, realm, caplog):
        self.add_local_holders(realm, self.LOCAL)
        run_for(realm, 300)
        assert len(events(caplog, "full_read_complete")) == 1
        realm.xnat.add("zzz", "Administrator", user="zed")
        realm.kc.add_user("bob", SCOUT_ADMIN)
        before = len(realm.xnat.log)
        run_for(realm, 180)
        assert "Administrator" not in realm.xnat.roles_of("zzz")
        assert "Administrator" in realm.xnat.roles_of("bob_x")
        assert sum("authDetails/loc" in p for _, p in realm.xnat.log[before:]) == 0

    def test_many_failing_holders_block_no_change(self, realm, caplog):
        self.add_local_holders(realm, self.LOCAL)
        realm.xnat.faults.add("GET", "authDetails/loc", 500, times=10**6)
        realm.kc.leave("ann", SCOUT_ADMIN)
        run_for(realm, 300)
        assert len(events(caplog, "full_read_complete")) == 1
        assert "Administrator" not in realm.xnat.roles_of("ann_x")
        before = realm.xnat.reads("authDetails/loc")
        run_for(realm, realm.tuning.check_interval)
        assert 0 < realm.xnat.reads("authDetails/loc") - before <= self.LOCAL

    def test_slow_xnat_with_many_local_holders(self, realm, caplog):
        realm.tuning = replace(
            realm.tuning, xnat_request_delay=5.0, daily_refresh_interval=7200.0
        )
        self.add_local_holders(realm, 300)
        members = [f"g{i:02}" for i in range(20)]
        for user in members:
            realm.kc.add_user(user, SCOUT_USER, SCOUT_ADMIN)
            realm.xnat.add(f"{user}_x", user=user)
        realm.kc.add_user("carol", SCOUT_USER, SCOUT_ADMIN)
        run_for(realm, 3600)
        realm.xnat.add("carol", user="carol")
        run_for(realm, 3 * 3600)
        assert all("Administrator" in realm.xnat.roles_of(f"{u}_x") for u in members)
        assert "Administrator" in realm.xnat.roles_of("carol")
        assert "kind=daily_refresh" in events(caplog, "full_read_complete")[-1]

    def test_failing_holders_do_not_stop_the_refresh(self, realm, caplog):
        realm.tuning = replace(
            realm.tuning, xnat_request_delay=1.0, daily_refresh_interval=3600.0
        )
        self.add_local_holders(realm, 100)
        realm.xnat.faults.add("GET", "authDetails/loc", 500, times=10**6)
        run_for(realm, 3 * 3600)
        assert "kind=daily_refresh" in events(caplog, "full_read_complete")[-1]

    def test_timing_out_non_holders_do_not_hold_grants(self, realm):
        for login in ("zed0", "zed1"):
            realm.xnat.add(login)
        realm.xnat.faults.add(
            "GET", r"authDetails/zed\d", httpx.ReadTimeout("slow"), times=10**6
        )
        started(realm)
        realm.kc.add_user("bob", SCOUT_ADMIN)
        run_for(realm, 3 * realm.tuning.check_interval)
        assert "Administrator" in realm.xnat.roles_of("bob_x")

    def test_failed_non_holder_read_again_every_15_minutes(self, realm):
        """Also while a pending user makes the pending-user read run."""
        realm.kc.add_user("carol", SCOUT_USER, SCOUT_ADMIN)
        realm.xnat.add("zed")
        realm.xnat.faults.add("GET", "authDetails/zed", 500, times=10**6)
        started(realm)
        before = realm.xnat.reads("authDetails/zed")
        run_for(realm, 3600)
        assert realm.xnat.reads("authDetails/zed") - before <= 5

    def test_background_reads_wait_out_the_backoff(self, realm):
        for login in ("h1", "h2", "h3"):
            realm.xnat.add(login, "Administrator")
        started(realm)
        realm.xnat.faults.add(
            "GET", r"authDetails/h\d", httpx.ReadTimeout("slow"), times=10**6
        )
        realm.clock.advance(realm.tuning.pending_read_interval)
        for _ in range(50):
            realm.worker.step()
            if realm.worker.waits["xnat"].active(realm.clock.now()):
                break
        assert realm.worker.waits["xnat"].active(realm.clock.now())
        assert realm.worker.step() > 0

    def test_removal_goes_before_the_reads_of_new_holders(self, realm):
        started(realm)
        for i in range(20):
            realm.xnat.add(f"new{i:02}", "Administrator", user=f"z{i}")
        realm.kc.leave("ann", SCOUT_ADMIN)
        before = len(realm.xnat.log)
        realm.tick()
        log = realm.xnat.log[before:]
        removal = log.index(("DELETE", "/xapi/users/ann_x/roles/Administrator"))
        first_read = next(i for i, (_, p) in enumerate(log) if "authDetails/new" in p)
        assert removal < first_read

    def test_local_holder_re_read_after_the_interval(self, realm):
        """A request delay that floats hold exactly, so the boundary is exact."""
        realm.tuning = replace(realm.tuning, xnat_request_delay=0.5)
        realm.xnat.add("loc", "Administrator")
        started(realm)
        due = realm.worker.links_read_at["loc"] + realm.tuning.pending_read_interval
        before = realm.xnat.reads("authDetails/loc")
        for at, reads in ((due - 1, before), (due, before + 1)):
            realm.clock.t = realm.worker.next_check = at
            realm.settle()
            assert realm.xnat.reads("authDetails/loc") == reads

    def test_full_read_counts_as_a_fresh_read(self, realm, caplog):
        realm.xnat.add("loc", "Administrator")
        started(realm)
        realm.tick(realm.tuning.daily_refresh_interval)
        assert "kind=daily_refresh" in events(caplog, "full_read_complete")[-1]
        before = realm.xnat.reads("authDetails/loc")
        for _ in range(int(realm.tuning.pending_read_interval // 60) - 1):
            realm.tick()
        assert realm.xnat.reads("authDetails/loc") == before

    def test_every_due_local_holder_re_read_once_oldest_first(self, realm):
        self.add_local_holders(realm, 250)
        run_for(realm, 300)
        realm.clock.advance(realm.tuning.pending_read_interval)
        before = len(realm.xnat.log)
        run_for(realm, 120)
        read = [
            p.rstrip("/").rsplit("/", 1)[1]
            for _, p in realm.xnat.log[before:]
            if "authDetails/loc" in p
        ]
        assert read == [f"loc{i:04}" for i in range(250)]

    def test_background_reads_take_turns_with_the_daily_refresh(self, realm):
        """The refresh reads the failing logins itself only after its login
        list, so every earlier read of one is a background read."""
        for login in ("zed0", "zed1", "zed2"):
            realm.xnat.add(login)
        realm.xnat.faults.add("GET", "authDetails/zed", 500, times=10**6)
        started(realm)
        realm.clock.advance(realm.tuning.daily_refresh_interval)
        before = len(realm.xnat.log)
        realm.settle()
        paths = [p for _, p in realm.xnat.log[before:]]
        login_list = paths.index("/xapi/users")
        retries = [
            i for i, p in enumerate(paths[:login_list]) if "authDetails/zed" in p
        ]
        assert len(retries) == 3
        assert all(b - a > 1 for a, b in zip(retries, retries[1:]))

    def test_holder_read_goes_before_re_reads(self, realm):
        self.add_local_holders(realm, 150)
        run_for(realm, 300)
        realm.clock.advance(realm.tuning.pending_read_interval)
        before = len(realm.xnat.log)
        realm.tick()
        log = [p for _, p in realm.xnat.log[before:]]
        holder_read = log.index("/xapi/users/roles/Administrator")
        assert all("authDetails" not in p for p in log[:holder_read])

    def test_protected_and_former_holders_not_re_read(self, realm):
        realm.xnat.add("gone", "Administrator")
        started(realm)
        realm.xnat.accounts["gone"].roles.clear()
        realm.tick()
        before = realm.xnat.reads("authDetails/admin"), realm.xnat.reads(
            "authDetails/gone"
        )
        realm.tick(2 * realm.tuning.pending_read_interval)
        realm.tick()
        after = realm.xnat.reads("authDetails/admin"), realm.xnat.reads(
            "authDetails/gone"
        )
        assert after == before

    def test_holder_of_two_roles_re_read_once(self, realm):
        realm.mappings = (ADMIN, FORMS)
        realm.kc.add_group(FORMS.group)
        realm.xnat.add("loc", "Administrator", FORMS.role)
        started(realm)
        before = realm.xnat.reads("authDetails/loc")
        realm.tick(realm.tuning.pending_read_interval)
        assert realm.xnat.reads("authDetails/loc") == before + 1

    def test_failing_re_read_is_retried_and_holds_no_grant(self, realm):
        realm.xnat.add("loc", "Administrator")
        started(realm)
        realm.xnat.faults.add("GET", "authDetails/loc/$", 500, times=10**6)
        realm.tick(realm.tuning.pending_read_interval)
        assert realm.worker.copy.link_retry == {"loc"}
        realm.kc.add_user("bob", SCOUT_ADMIN)
        before = realm.xnat.reads("authDetails/loc")
        realm.tick()
        assert realm.xnat.reads("authDetails/loc") == before + 1
        assert "Administrator" in realm.xnat.roles_of("bob_x")

    def test_re_read_runs_when_the_check_fails(self, realm):
        realm.xnat.add("loc", "Administrator")
        started(realm)
        realm.xnat.accounts["loc"].links.append(("openid", "keycloak", "bob"))
        realm.kc.faults.add("GET", "/groups$", 500)
        realm.tick(realm.tuning.pending_read_interval)
        assert realm.worker.copy.links["loc"] == {"bob"}

    def test_linked_local_holder_in_dry_run_changes_nothing(self, realm):
        realm.dry_run = True
        realm.xnat.add("loc", "Administrator")
        started(realm)
        realm.xnat.accounts["loc"].links.append(("openid", "keycloak", "bob"))
        realm.tick(realm.tuning.pending_read_interval)
        realm.tick()
        assert realm.xnat.writes() == []
        assert (
            realm.metric("planned_changes", action="remove", role="Administrator") == 1
        )

    def test_unread_holder_holds_no_grant(self, realm):
        started(realm)
        realm.xnat.add("hand", "Administrator", user="zed")
        realm.kc.add_user("bob", SCOUT_ADMIN)
        realm.tick()
        assert realm.worker.copy.links["hand"] == {"zed"}
        assert "Administrator" in realm.xnat.roles_of("bob_x")
        assert "Administrator" not in realm.xnat.roles_of("hand")

    def test_unreadable_holder_holds_no_grant(self, realm):
        started(realm)
        realm.xnat.add("1bad", "Administrator")
        realm.kc.add_user("bob", SCOUT_ADMIN)
        realm.tick()
        assert "Administrator" in realm.xnat.roles_of("bob_x")
        assert realm.xnat.reads("authDetails/1bad") == 0

    def test_holder_whose_link_read_keeps_failing_holds_no_grant(self, realm):
        started(realm)
        realm.xnat.add("hand", "Administrator", user="zed")
        realm.xnat.faults.add("GET", "authDetails/hand/$", 500, times=10**6)
        realm.tick()
        realm.kc.add_user("bob", SCOUT_ADMIN)
        realm.kc.leave("ann", SCOUT_ADMIN)
        realm.xnat.faults.add("GET", "roles/Administrator", 500)
        realm.tick()
        assert "Administrator" not in realm.xnat.roles_of("ann_x")
        assert "Administrator" in realm.xnat.roles_of("bob_x")
        assert "Administrator" in realm.xnat.roles_of("hand")

    def test_unread_holder_is_not_a_pending_user(self, realm, caplog):
        started(realm)
        realm.kc.add_user("carol", SCOUT_USER, SCOUT_ADMIN)
        realm.xnat.add("cx", "Administrator", user="carol")
        realm.tick()
        realm.tick()
        assert events(caplog, "pending_user") == []
        assert realm.metric("managed_holders", role="Administrator") == 2

    def test_failing_re_reads_do_not_starve_other_local_holders(self, realm):
        self.add_local_holders(realm, 150)
        realm.xnat.add("zloc", "Administrator")
        run_for(realm, 300)
        realm.xnat.faults.add("GET", "authDetails/loc", 500, times=10**6)
        realm.xnat.accounts["zloc"].links.append(("openid", "keycloak", "bob"))
        realm.tick(realm.tuning.pending_read_interval)
        realm.tick()
        assert realm.worker.copy.links["zloc"] == {"bob"}

    def test_every_local_holder_re_read_when_more_are_due_than_the_cap(self, realm):
        """With a short interval more holders fall due than one check reads."""
        realm.tuning = replace(realm.tuning, pending_read_interval=120.0)
        self.add_local_holders(realm, 250)
        run_for(realm, 300)
        before = len(realm.xnat.log)
        for _ in range(6):
            realm.tick()
        read = {
            p.rstrip("/").rsplit("/", 1)[1]
            for _, p in realm.xnat.log[before:]
            if "authDetails/loc" in p
        }
        assert read == {f"loc{i:04}" for i in range(250)}

    def test_failing_holder_holds_no_grant_of_a_new_account(self, realm):
        realm.kc.add_user("carol", SCOUT_USER, SCOUT_ADMIN)
        started(realm)
        realm.xnat.add("hand", "Administrator", user="zed")
        realm.xnat.faults.add("GET", "authDetails/hand/$", 500, times=10**6)
        realm.tick()
        realm.xnat.add("carol", user="carol")
        realm.tick(realm.tuning.pending_read_interval)
        realm.tick()
        assert realm.worker.copy.links["carol"] == {"carol"}
        assert "Administrator" in realm.xnat.roles_of("carol")


class TestPending:
    def test_pending_user_granted_after_the_pending_user_read(self, realm):
        realm.kc.add_user("carol", SCOUT_USER, SCOUT_ADMIN)
        started(realm)
        assert (
            realm.metric("pending_users", role="Administrator", reason="no_account")
            == 1
        )
        realm.xnat.add("carol", user="carol")
        realm.tick(realm.tuning.pending_read_interval)
        realm.tick()
        assert "Administrator" in realm.xnat.roles_of("carol")
        assert (
            realm.metric("pending_users", role="Administrator", reason="no_account")
            is None
        )

    def test_hand_link_on_an_existing_account_waits_for_the_daily_refresh(self, realm):
        realm.kc.add_user("carol", SCOUT_USER, SCOUT_ADMIN)
        realm.xnat.add("cx")
        started(realm)
        realm.xnat.accounts["cx"].links.append(("openid", "keycloak", "carol"))
        realm.tick(realm.tuning.pending_read_interval)
        realm.tick()
        assert "Administrator" not in realm.xnat.roles_of("cx")
        realm.tick(realm.tuning.daily_refresh_interval)
        realm.tick()
        assert "Administrator" in realm.xnat.roles_of("cx")

    def test_pending_read_only_while_pending_users_exist(self, realm):
        started(realm)
        login_list = ("GET", "/xapi/users")
        before = realm.xnat.log.count(login_list)
        realm.tick(realm.tuning.pending_read_interval)
        assert realm.xnat.log.count(login_list) == before

    def test_login_taken(self, realm, caplog):
        realm.kc.add_user("j@d", SCOUT_USER, SCOUT_ADMIN)
        realm.xnat.add("j_d", user="j_d")
        started(realm)
        assert "reason=login_taken" in events(caplog, "pending_user")[0]
        assert (
            realm.metric("pending_users", role="Administrator", reason="login_taken")
            == 1
        )

    def test_failed_pending_read_logged(self, realm, caplog):
        realm.kc.add_user("carol", SCOUT_USER, SCOUT_ADMIN)
        started(realm)
        realm.xnat.faults.add("GET", "/xapi/users$", 500)
        realm.tick(realm.tuning.pending_read_interval)
        assert "status=500" in events(caplog, "login_list_failed")[0]
        assert realm.metric("read_failures_total", call="logins") == 1

    def test_repeated_link_read_failure_warns_once(self, realm, caplog):
        caplog.set_level(logging.DEBUG, logger="xnat-role-reconciler")
        realm.kc.add_user("dan", SCOUT_USER, SCOUT_ADMIN)
        started(realm)
        realm.xnat.add("dan", user="dan")
        realm.xnat.faults.add("GET", "authDetails/dan", 500, times=3)
        for _ in range(4):
            realm.tick(realm.tuning.pending_read_interval)
        failures = levels(caplog, "link_read_failed")
        assert failures[0] == logging.WARNING
        assert len(failures) == 3 and set(failures[1:]) == {logging.DEBUG}
        assert "Administrator" in realm.xnat.roles_of("dan")
        realm.xnat.faults.add("GET", "authDetails/dan", 500)
        realm.worker._read_links("dan")
        assert levels(caplog, "link_read_failed").count(logging.WARNING) == 2

    def test_link_read_failure_after_the_retry_ended_warns_again(self, realm, caplog):
        realm.kc.add_user("dan", SCOUT_USER, SCOUT_ADMIN)
        started(realm)
        realm.xnat.add("dan", user="dan")
        realm.xnat.faults.add("GET", "authDetails/dan", 500, times=2)
        realm.worker._read_links("dan")
        realm.worker.copy.mark_unreadable("dan")
        realm.worker.step()
        realm.worker._read_links("dan")
        assert levels(caplog, "link_read_failed") == [logging.WARNING, logging.WARNING]

    def test_failed_link_read_keeps_the_user_pending_until_retried(self, realm, caplog):
        realm.kc.add_user("dan", SCOUT_USER, SCOUT_ADMIN)
        started(realm)
        realm.xnat.add("dan", user="dan")
        realm.xnat.faults.add("GET", "authDetails/dan", 500)
        realm.tick(realm.tuning.pending_read_interval)
        assert "Administrator" not in realm.xnat.roles_of("dan")
        assert (
            realm.metric("pending_users", role="Administrator", reason="no_account")
            == 1
        )
        assert "status=500" in events(caplog, "link_read_failed")[0]
        realm.tick()
        assert "Administrator" not in realm.xnat.roles_of("dan")
        realm.tick(realm.tuning.pending_read_interval)
        assert "Administrator" in realm.xnat.roles_of("dan")

    def test_failing_account_blocks_no_pending_user(self, realm):
        realm.xnat.add("bad")
        realm.xnat.faults.add("GET", "authDetails/bad", 500, times=10**6)
        realm.kc.add_user("carol", SCOUT_USER, SCOUT_ADMIN)
        started(realm)
        assert realm.worker.copy.full_read_done
        realm.xnat.add("carol", user="carol")
        realm.tick(realm.tuning.pending_read_interval)
        assert "Administrator" in realm.xnat.roles_of("carol")
        assert realm.metric("read_failures_total", call="links") >= 2

    def test_unavailable_pending_read_counted(self, realm, caplog):
        realm.kc.add_user("carol", SCOUT_USER, SCOUT_ADMIN)
        started(realm)
        realm.xnat.faults.add("GET", "/xapi/users$", httpx.ReadTimeout("slow"))
        realm.tick(realm.tuning.pending_read_interval)
        assert realm.metric("read_failures_total", call="logins") == 1
        assert events(caplog, "login_list_failed")


class TestFullRead:
    def test_empty_login_list_retried(self, realm, caplog):
        realm.xnat.empty_login_list = True
        realm.settle()
        assert not realm.worker.copy.full_read_done
        assert "step=logins" in events(caplog, "full_read_list_failed")[0]
        realm.xnat.empty_login_list = False
        realm.tick(realm.tuning.list_retry)
        assert realm.worker.copy.full_read_done

    @pytest.mark.parametrize(
        ("fault", "times", "call"),
        [
            ("siteConfig/primaryAdminUsername", 1, "settings"),
            ("/data/services/features", 1, "roles"),
        ],
        ids=["protected", "roles"],
    )
    def test_list_failures_retried(self, realm, fault, times, call):
        realm.xnat.faults.add("GET", fault, 500, times=times)
        realm.settle()
        assert not realm.worker.copy.full_read_done
        assert realm.metric("read_failures_total", call=call) == times
        realm.tick(realm.tuning.list_retry)
        assert realm.worker.copy.full_read_done

    def test_fill_completes_soon_after_xnat_starts_answering(self, realm):
        """XNAT starts after the reconciler, as after a node reboot."""
        for path in ("/data/services/features", "primaryAdminUsername", "/xapi/users$"):
            realm.xnat.faults.add("GET", path, httpx.ReadTimeout("down"))
        realm.settle()
        assert not realm.worker.copy.full_read_done
        run_for(realm, 2 * realm.tuning.check_interval)
        assert realm.worker.copy.full_read_done

    def test_unreadable_login_does_not_block_the_fill(self, realm, caplog):
        """XNAT answers 400 for one login."""
        realm.xnat.add("1abc")
        realm.settle()
        assert realm.worker.copy.full_read_done
        assert realm.metric("unreadable_accounts") == 1
        realm.tick()
        assert events(caplog, "account_unreadable") == [
            "event=account_unreadable login=1abc"
        ]

    @pytest.mark.parametrize(
        "answer", [500, httpx.ReadTimeout("slow"), 503], ids=["500", "timeout", "503"]
    )
    def test_failed_link_read_retried_at_the_next_check(self, realm, caplog, answer):
        """The fill completes and the removal waits one check, not the next
        refresh."""
        realm.kc.leave("ann", SCOUT_ADMIN)
        realm.xnat.faults.add("GET", "authDetails/ann_x", answer, times=2)
        realm.settle()
        assert realm.worker.copy.full_read_done
        assert "login=ann_x" in events(caplog, "link_read_failed")[0]
        assert realm.worker.copy.link_retry == {"ann_x"}
        realm.tick()
        assert "Administrator" not in realm.xnat.roles_of("ann_x")
        assert realm.worker.copy.link_retry == set()
        assert realm.metric("read_failures_total", call="links") == 2

    def test_link_read_failing_in_the_fill_waits_before_the_retry(self, realm):
        wait = realm.tuning.pending_read_interval
        realm.xnat.add("zed")
        realm.xnat.faults.add("GET", "authDetails/zed", 500, times=10**6)
        realm.settle()
        run_for(realm, wait / 2)
        assert realm.xnat.reads("authDetails/zed") == 1
        run_for(realm, wait)
        assert realm.xnat.reads("authDetails/zed") == 2

    def test_timeout_across_the_retry_time_is_recorded_for_the_sent_step(
        self, world, monkeypatch
    ):
        world.kc.add_user("ann", SCOUT_USER)
        world.xnat.add("ann_x", "Administrator", user="ann")
        world.xnat.add("zed")
        worker = world.worker
        world.xnat.faults.add("GET", "/data/services/features", 500)
        read = worker.full_read
        while worker.queue or not (read.queue and read.queue[0].name == "zed"):
            worker.step()
        retry_at = read.retry_at
        link = read.queue[0].name
        world.clock.t = retry_at - 2
        worker.next_check = retry_at + 10
        match = world.xnat.faults.match

        def slow(request):
            if "/authDetails/" in request.url.path:
                monkeypatch.setattr(world.xnat.faults, "match", match)
                world.clock.advance(5)
                raise httpx.ReadTimeout("slow")
            return match(request)

        monkeypatch.setattr(world.xnat.faults, "match", slow)
        worker.step()
        assert world.metric("read_failures_total", call="links") == 1
        assert world.metric("read_failures_total", call="roles") == 1
        assert link in worker.copy.link_retry
        assert read.queue[0].kind is StepKind.ROLES
        world.settle()
        world.tick()
        assert "Administrator" not in world.xnat.roles_of("ann_x")

    def test_failed_link_read_does_not_hold_the_refresh_open(self, realm, caplog):
        started(realm)
        realm.xnat.add("bad")
        realm.xnat.faults.add("GET", "authDetails/bad", 500, times=10**6)
        for _ in range(2):
            realm.tick(realm.tuning.daily_refresh_interval)
        assert len(events(caplog, "full_read_complete")) == 3

    def test_link_retry_reads_the_oldest_attempt_first(self, realm):
        """A permanent failure never starves another."""
        for i in range(100):
            realm.xnat.add(f"a{i:03}")
        realm.xnat.faults.add("GET", r"authDetails/a\d\d\d", 500, times=10**6)
        realm.xnat.faults.add("GET", "authDetails/ann_x", 500)
        realm.kc.leave("ann", SCOUT_ADMIN)
        started(realm)
        realm.tick()
        assert "Administrator" not in realm.xnat.roles_of("ann_x")

    def test_link_retry_runs_when_the_check_fails(self, realm):
        realm.kc.add_user("dan", SCOUT_USER, SCOUT_ADMIN)
        started(realm)
        realm.xnat.add("dan", user="dan")
        realm.xnat.faults.add("GET", "authDetails/dan", 500)
        realm.tick(realm.tuning.pending_read_interval)
        realm.kc.faults.add("GET", "/groups$", 500, times=10**6)
        realm.tick(realm.tuning.pending_read_interval)
        assert realm.worker.copy.links["dan"] == {"dan"}

    def test_link_retry_before_any_check_succeeds(self, realm):
        realm.kc.faults.add("GET", "/groups$", 500, times=10**6)
        realm.xnat.faults.add("GET", "authDetails/ann_x", 500)
        realm.settle()
        realm.tick()
        assert realm.worker.copy.links["ann_x"] == {"ann"}
        assert not realm.worker.ready

    def test_failing_holder_list_blocks_no_other_mapping(self, realm):
        realm.mappings = (ADMIN, FORMS)
        realm.kc.add_group(FORMS.group)
        realm.kc.add_user("ivy", SCOUT_USER, FORMS.group)
        realm.xnat.add("ivy_x", FORMS.role, user="ivy")
        realm.xnat.faults.add("GET", "roles/Administrator", 500, times=10**6)
        realm.settle()
        realm.kc.leave("ivy", FORMS.group)
        realm.tick()
        assert FORMS.role not in realm.xnat.roles_of("ivy_x")

    def test_failing_holder_list_does_not_hold_the_full_read_open(self, realm):
        """New accounts of the other mapping are still found."""
        realm.mappings = (ADMIN, FORMS)
        realm.kc.add_group(FORMS.group)
        realm.kc.add_user("ivy", SCOUT_USER, FORMS.group)
        realm.xnat.faults.add("GET", "roles/Administrator", 500, times=10**6)
        started(realm)
        assert realm.worker.copy.full_read_done
        realm.xnat.add("ivy", user="ivy")
        realm.tick(realm.tuning.pending_read_interval)
        assert FORMS.role in realm.xnat.roles_of("ivy")

    def test_holder_list_failing_after_a_retried_list_completes(self, realm):
        realm.mappings = (ADMIN, FORMS)
        realm.kc.add_group(FORMS.group)
        realm.xnat.faults.add("GET", "/data/services/features", 500)
        realm.xnat.faults.add("GET", "roles/Administrator", 500, times=10**6)
        realm.settle()
        realm.tick(realm.tuning.list_retry)
        assert realm.worker.copy.full_read_done

    def test_holder_list_failing_once_is_read_at_the_next_check(self, realm):
        realm.kc.leave("ann", SCOUT_ADMIN)
        realm.xnat.faults.add("GET", "roles/Administrator", 500)
        realm.settle()
        assert realm.worker.copy.full_read_done
        realm.tick()
        assert "Administrator" not in realm.xnat.roles_of("ann_x")

    @pytest.mark.parametrize(
        "answer", [504, httpx.ReadTimeout("slow")], ids=["504", "timeout"]
    )
    def test_unavailable_holder_list_blocks_no_other_mapping(self, realm, answer):
        realm.mappings = (ADMIN, FORMS)
        realm.kc.add_group(FORMS.group)
        realm.kc.add_user("ivy", SCOUT_USER)
        realm.xnat.add("ivy_x", FORMS.role, user="ivy")
        realm.xnat.faults.add("GET", "roles/Administrator", answer, times=10**6)
        realm.settle()
        realm.tick()
        assert FORMS.role not in realm.xnat.roles_of("ivy_x")
        assert realm.metric("read_failures_total", call="holders") >= 1

    def test_stuck_full_read_never_spins(self, realm):
        """A full read stays open past the daily refresh time."""
        realm.xnat.faults.add("GET", "/xapi/users$", 500, times=10**6)
        realm.settle()
        realm.clock.advance(realm.tuning.daily_refresh_interval + 1)
        waits = [realm.worker.step() for _ in range(10)]
        first = next(i for i, w in enumerate(waits) if w > 0)
        assert first <= 5 and all(w > 0 for w in waits[first:])

    def test_refresh_prunes_attempts(self, realm):
        started(realm)
        realm.kc.leave("ann", SCOUT_ADMIN)
        realm.tick()
        assert ("change", "ann_x", "Administrator") in realm.worker.last_attempt
        realm.tick(realm.tuning.daily_refresh_interval)
        worker = realm.worker
        assert ("change", "ann_x", "Administrator") not in worker.last_attempt
        assert all(t >= worker.check_started for t in worker.last_attempt.values())

    def test_refresh_keeps_attempts_of_the_current_check(self, realm):
        """A refused change is not tried again in the check in which the
        refresh completes."""
        started(realm)
        realm.kc.leave("ann", SCOUT_ADMIN)
        realm.xnat.faults.add("DELETE", "ann_x", 500, times=10**6)
        realm.tick(realm.tuning.daily_refresh_interval)
        assert len(events_of(realm, "DELETE")) == 1
        assert ("change", "ann_x", "Administrator") in realm.worker.last_attempt


class TestSkipped:
    @pytest.fixture
    def forms(self, realm):
        realm.mappings = (ADMIN, FORMS)
        realm.kc.add_group(FORMS.group)
        for user in ("ann", "bob"):
            realm.kc.add_user(user, FORMS.group)
        realm.xnat.accounts["bob_x"].roles.add(FORMS.role)
        realm.xnat.accounts["ann_x"].roles.add(FORMS.role)
        return started(realm)

    def test_deleted_group_skips_but_removes_disabled(self, forms, caplog):
        forms.kc.drop_group(FORMS.group)
        forms.kc.add_user("bob", enabled=False)
        forms.tick()
        assert FORMS.role not in forms.xnat.roles_of("bob_x")
        assert FORMS.role in forms.xnat.roles_of("ann_x")
        assert (
            forms.metric("skipped_mappings", role=FORMS.role, reason="group_missing")
            == 1
        )
        assert len(events(caplog, "mapping_skipped")) == 1
        forms.tick()
        assert len(events(caplog, "mapping_skipped")) == 1

    def test_departure_during_skip_handled_after_resume(self, forms):
        forms.kc.faults.add(
            "GET", f"/groups/{forms.kc.groups[FORMS.group]}/members", 500
        )
        forms.kc.leave("ann", FORMS.group)
        forms.tick()
        assert FORMS.role in forms.xnat.roles_of("ann_x")
        assert (
            forms.metric(
                "skipped_mappings", role=FORMS.role, reason="group_read_failed"
            )
            == 1
        )
        forms.tick()
        assert FORMS.role not in forms.xnat.roles_of("ann_x")
        assert (
            forms.metric(
                "skipped_mappings", role=FORMS.role, reason="group_read_failed"
            )
            is None
        )

    def test_check_past_its_time_limit_skips_unread_groups(self, realm):
        started(realm)
        realm.worker.tuning = replace(realm.worker.tuning, keycloak_check_limit=0.0)
        realm.kc.leave("ann", SCOUT_ADMIN)
        realm.tick()
        assert "Administrator" in realm.xnat.roles_of("ann_x")
        assert (
            realm.metric(
                "skipped_mappings", role="Administrator", reason="group_read_failed"
            )
            == 1
        )

    def test_next_check_resumes_lookups_where_the_last_stopped(
        self, realm, monkeypatch
    ):
        from scout_xnat_role_reconciler import worker as worker_module

        started(realm)
        real, seen = worker_module.run_check, []

        def spy(kc, expired, mappings, linked, resume):
            seen.append(resume)
            return replace(
                real(kc, expired, mappings, linked, resume), lookup_resume="m"
            )

        monkeypatch.setattr(worker_module, "run_check", spy)
        realm.tick()
        realm.tick()
        assert seen == ["", "m"]

    def test_user_lookup_failure_logged(self, forms, caplog):
        forms.kc.drop_group(FORMS.group)
        forms.kc.leave("ann", SCOUT_USER)
        forms.kc.leave("ann", SCOUT_ADMIN)
        forms.kc.faults.add("GET", "/users$", 500, times=10)
        forms.tick()
        assert events(caplog, "user_lookup_failed")

    def test_scout_user_missing_skips_forms_not_admin(self, forms):
        forms.kc.drop_group(SCOUT_USER)
        forms.kc.leave("ann", SCOUT_ADMIN)
        forms.tick()
        assert "Administrator" not in forms.xnat.roles_of("ann_x")
        assert (
            forms.metric(
                "skipped_mappings", role=FORMS.role, reason="approval_group_unavailable"
            )
            == 1
        )


class TestHolderReadFailure:
    def test_failed_read_after_a_success_plans_from_the_last_list(self, realm, caplog):
        realm.kc.add_user("dan", SCOUT_USER)
        realm.xnat.add("dan_x", user="dan")
        started(realm)
        realm.kc.add_user("dan", SCOUT_ADMIN)
        realm.kc.leave("ann", SCOUT_ADMIN)
        realm.xnat.faults.add("GET", "/xapi/users/roles/", 500)
        realm.tick()
        assert "Administrator" not in realm.xnat.roles_of("ann_x")
        assert "Administrator" in realm.xnat.roles_of("dan_x")
        assert realm.metric("read_failures_total", call="holders") == 1
        assert events(caplog, "holder_read_failed")

    def test_failed_read_before_any_success_changes_nothing(self, realm):
        realm.xnat.faults.add("GET", "/xapi/users/roles/", 500, times=10**6)
        realm.kc.add_user("bob", SCOUT_ADMIN)
        realm.kc.leave("ann", SCOUT_ADMIN)
        started(realm)
        realm.tick()
        assert realm.xnat.writes() == []
        realm.xnat.faults.rules.clear()
        realm.tick()
        assert "Administrator" not in realm.xnat.roles_of("ann_x")
        assert "Administrator" in realm.xnat.roles_of("bob_x")

    @pytest.mark.parametrize(
        "answer", [httpx.ReadTimeout("slow"), 503], ids=["timeout", "503"]
    )
    def test_unavailable_holder_read_plans_from_the_last_list(self, realm, answer):
        realm.mappings = (ADMIN, mapping("/gone", "OldRole", retire=True))
        started(realm)
        realm.kc.leave("ann", SCOUT_ADMIN)
        realm.kc.add_user("bob", SCOUT_ADMIN)
        realm.xnat.faults.add("GET", "roles/Administrator", answer)
        realm.tick()
        assert "Administrator" not in realm.xnat.roles_of("ann_x")
        assert "Administrator" in realm.xnat.roles_of("bob_x")
        assert realm.metric("read_failures_total", call="holders") == 1

    def test_unavailable_holder_read_before_any_success_changes_nothing(self, realm):
        realm.mappings = (ADMIN, mapping("/gone", "OldRole", retire=True))
        realm.kc.leave("ann", SCOUT_ADMIN)
        realm.xnat.faults.add("GET", "roles/Administrator", 503, times=2)
        realm.settle()
        assert realm.xnat.writes() == []
        realm.tick(realm.tuning.list_retry)
        assert "Administrator" not in realm.xnat.roles_of("ann_x")

    @pytest.mark.parametrize(
        "answer", [500, httpx.ReadTimeout("slow"), 503], ids=["500", "timeout", "503"]
    )
    def test_failed_link_read_of_a_new_holder_delays_only_its_removal(
        self, realm, answer
    ):
        realm.kc.add_user("dan", SCOUT_USER)
        realm.xnat.add("dan_x", user="dan")
        started(realm)
        realm.xnat.add("hand", "Administrator", user="zed")
        realm.xnat.add("hand2", "Administrator", user="zed2")
        realm.kc.add_user("dan", SCOUT_ADMIN)
        realm.kc.leave("ann", SCOUT_ADMIN)
        realm.xnat.faults.add("GET", "authDetails/hand/$", answer)
        realm.tick()
        assert "Administrator" not in realm.xnat.roles_of("hand2")
        assert "Administrator" not in realm.xnat.roles_of("ann_x")
        assert "Administrator" in realm.xnat.roles_of("dan_x")
        assert "Administrator" in realm.xnat.roles_of("hand")
        assert realm.worker.copy.link_retry == {"hand"}
        realm.tick()
        assert realm.worker.copy.link_retry == set()
        assert "Administrator" not in realm.xnat.roles_of("hand")

    def test_link_reads_of_a_holder_read_run_one_per_step(self, realm):
        started(realm)
        for i in range(5):
            realm.xnat.add(f"h{i}", "Administrator", user=f"z{i}")
        realm.kc.leave("ann", SCOUT_ADMIN)
        realm.clock.advance(realm.tuning.check_interval)
        worker = realm.worker
        worker.step()
        assert {i.login for i in worker.queue if i.login} == {f"h{i}" for i in range(5)}
        realm.settle()
        assert all(
            "Administrator" not in realm.xnat.roles_of(f"h{i}") for i in range(5)
        )

    def test_rejected_sign_in_removal_age_runs(self, realm):
        started(realm)
        realm.kc.leave("ann", SCOUT_ADMIN)
        realm.xnat.refuse_admin_removal = 500
        realm.tick()
        realm.xnat.password = "changed"
        realm.xnat.expire_sessions()
        for _ in range(5):
            realm.tick()
        assert (
            realm.metric("oldest_due_removal_age_seconds", role="Administrator") >= 300
        )


class TestRoleCheck:
    PLUGIN = mapping("/plugin-users", "PluginRole")

    @pytest.fixture
    def plugin_world(self, realm):
        realm.mappings = (ADMIN, self.PLUGIN)
        realm.kc.add_group("/plugin-users")
        realm.kc.add_user("ivy", SCOUT_USER, "/plugin-users")
        realm.xnat.add("ivy_x", "PluginRole", user="ivy")
        return realm

    def leave(self, world):
        world.kc.add_user("bob", "/plugin-users")
        world.kc.add_user("ivy", enabled=False)
        world.kc.leave("ivy", "/plugin-users")

    def test_undefined_role_changes_nothing(self, plugin_world, caplog):
        plugin_world.xnat.defined = {"Administrator"}
        started(plugin_world)
        self.leave(plugin_world)
        plugin_world.tick()
        assert "PluginRole" in plugin_world.xnat.roles_of("ivy_x")
        assert "PluginRole" not in plugin_world.xnat.roles_of("bob_x")
        assert plugin_world.xnat.writes() == []
        assert (
            plugin_world.metric(
                "skipped_mappings", role="PluginRole", reason="role_undefined"
            )
            == 1
        )
        assert "reason=role_undefined" in events(caplog, "mapping_skipped")[0]
        reads = plugin_world.xnat.reads("/xapi/users/roles/PluginRole")
        plugin_world.tick()
        assert plugin_world.xnat.reads("/xapi/users/roles/PluginRole") == reads

    def test_undefined_role_wins_over_a_missing_group(self, realm, caplog):
        realm.mappings = (ADMIN, mapping("/nope", "PluginRole"))
        realm.xnat.defined = {"Administrator", "non_expiring"}
        realm.kc.add_user("ivy", SCOUT_USER, enabled=False)
        realm.xnat.add("ivy_x", "PluginRole", user="ivy")
        started(realm)
        realm.tick()
        assert "PluginRole" in realm.xnat.roles_of("ivy_x")
        assert "reason=role_undefined" in events(caplog, "mapping_skipped")[-1]

    def test_undefined_role_wins_over_a_failed_group_read(self, plugin_world):
        plugin_world.xnat.defined = {"Administrator", "non_expiring"}
        plugin_world.kc.add_user("ivy", enabled=False)
        group = plugin_world.kc.groups["/plugin-users"]
        plugin_world.kc.faults.add("GET", f"/groups/{group}/members", 500, times=10**6)
        started(plugin_world)
        plugin_world.tick()
        assert "PluginRole" in plugin_world.xnat.roles_of("ivy_x")

    def test_resumes_once_defined(self, plugin_world):
        plugin_world.xnat.defined = {"Administrator"}
        started(plugin_world)
        self.leave(plugin_world)
        plugin_world.xnat.defined = {"Administrator", "PluginRole"}
        plugin_world.tick(plugin_world.tuning.daily_refresh_interval)
        plugin_world.tick()
        assert "PluginRole" not in plugin_world.xnat.roles_of("ivy_x")
        assert "PluginRole" in plugin_world.xnat.roles_of("bob_x")
        assert (
            plugin_world.metric(
                "skipped_mappings", role="PluginRole", reason="role_undefined"
            )
            is None
        )

    def test_resumes_within_two_checks_of_the_plugin_install(self, plugin_world):
        plugin_world.xnat.defined = {"Administrator"}
        started(plugin_world)
        self.leave(plugin_world)
        plugin_world.tick()
        plugin_world.xnat.defined = {"Administrator", "PluginRole"}
        plugin_world.tick()
        plugin_world.tick()
        assert "PluginRole" not in plugin_world.xnat.roles_of("ivy_x")
        assert "PluginRole" in plugin_world.xnat.roles_of("bob_x")

    def test_role_list_read_only_in_full_reads_while_none_is_skipped(self, realm):
        started(realm)
        reads = realm.xnat.reads("/data/services/features")
        for _ in range(5):
            realm.tick()
        assert realm.xnat.reads("/data/services/features") == reads

    @pytest.mark.parametrize("fault", [500, 503], ids=["error", "unavailable"])
    def test_failed_role_list_re_read_keeps_the_list(self, plugin_world, caplog, fault):
        plugin_world.xnat.defined = {"Administrator"}
        started(plugin_world)
        plugin_world.xnat.faults.add(
            "GET", "/data/services/features", fault, times=10**6
        )
        plugin_world.xnat.defined = {"Administrator", "PluginRole"}
        reads = plugin_world.xnat.reads("/data/services/features")
        plugin_world.tick()
        plugin_world.tick()
        assert plugin_world.xnat.reads("/data/services/features") - reads == 2
        assert plugin_world.worker.copy.defined_roles == {"Administrator"}
        assert plugin_world.metric("read_failures_total", call="roles") == 2
        assert len(events(caplog, "roles_read_failed")) == 2
        assert (
            plugin_world.metric(
                "skipped_mappings", role="PluginRole", reason="role_undefined"
            )
            == 1
        )

    def test_role_list_without_administrator_keeps_the_list(self, plugin_world):
        plugin_world.xnat.defined = {"Administrator"}
        started(plugin_world)
        plugin_world.xnat.defined = {"PluginRole"}
        plugin_world.tick()
        assert plugin_world.worker.copy.defined_roles == {"Administrator"}
        assert plugin_world.metric("read_failures_total", call="roles") == 1

    def test_link_retry_of_a_holder_sends_no_change_for_an_undefined_role(
        self, plugin_world
    ):
        started(plugin_world)
        plugin_world.worker.copy.defined_roles = frozenset({"Administrator"})
        self.leave(plugin_world)
        plugin_world.worker.copy.link_read_failed("ivy_x")
        plugin_world.tick()
        assert plugin_world.xnat.writes() == []

    def test_undefined_role_clears_its_due_removals(self, plugin_world):
        plugin_world.xnat.faults.add("DELETE", "ivy_x", 500, times=10**6)
        started(plugin_world)
        self.leave(plugin_world)
        plugin_world.tick()
        assert ("ivy_x", "PluginRole") in plugin_world.worker.due_since
        plugin_world.xnat.defined = {"Administrator"}
        plugin_world.tick(plugin_world.tuning.daily_refresh_interval)
        plugin_world.tick()
        assert plugin_world.worker.due_since == {}
        assert (
            plugin_world.metric("oldest_due_removal_age_seconds", role="PluginRole")
            == 0
        )

    def test_retiring_mapping_exempt(self, realm):
        realm.mappings = (ADMIN, mapping("/gone", "OldRole", retire=True))
        realm.xnat.defined = {"Administrator"}
        realm.xnat.add("old_x", "OldRole", user="ann")
        started(realm)
        assert "OldRole" not in realm.xnat.roles_of("old_x")

    def test_grants_wait_until_the_roles_are_read(self, realm):
        realm.kc.add_user("bob", SCOUT_ADMIN)
        realm.kc.leave("ann", SCOUT_ADMIN)
        realm.xnat.faults.add("GET", "/data/services/features", 500, times=2)
        started(realm)
        assert realm.worker.copy.defined_roles is None
        assert "Administrator" not in realm.xnat.roles_of("ann_x")
        assert "Administrator" not in realm.xnat.roles_of("bob_x")
        assert realm.metric("read_failures_total", call="roles") == 2
        realm.tick(realm.tuning.list_retry)
        realm.tick()
        assert "Administrator" in realm.xnat.roles_of("bob_x")

    def test_undefined_role_removes_nothing_at_start_up(self, plugin_world):
        plugin_world.xnat.defined = {"Administrator"}
        started(plugin_world)
        assert plugin_world.xnat.writes() == []

    def test_unavailable_roles_read_lets_removals_start(self, realm):
        realm.kc.leave("ann", SCOUT_ADMIN)
        realm.xnat.faults.add("GET", "/data/services/features", 503, times=2)
        started(realm)
        assert realm.worker.copy.defined_roles is None
        assert "Administrator" not in realm.xnat.roles_of("ann_x")
        assert realm.metric("read_failures_total", call="roles") == 2

    def test_malformed_roles_answer_lets_removals_start(self, realm):
        realm.kc.leave("ann", SCOUT_ADMIN)
        realm.xnat._features = lambda: httpx.Response(
            200, content=b'[{"groups": 5}]', headers={"content-type": "text/plain"}
        )
        started(realm)
        assert realm.worker.copy.defined_roles is None
        assert "Administrator" not in realm.xnat.roles_of("ann_x")
        assert realm.metric("read_failures_total", call="roles") == 2
        assert realm.metric("step_errors_total") == 0


class TestRetire:
    def test_retiring_mapping_removes_every_managed_holder(self, realm):
        realm.mappings = (mapping(retire=True),)
        realm.xnat.add("loc", "Administrator")
        started(realm)
        assert "Administrator" not in realm.xnat.roles_of("ann_x")
        assert "Administrator" in realm.xnat.roles_of("loc")
        assert "Administrator" in realm.xnat.roles_of("admin")
        reads = realm.xnat.reads("/xapi/users/roles/Administrator")
        realm.tick()
        assert realm.xnat.reads("/xapi/users/roles/Administrator") == reads + 1


class TestProtected:
    def test_unreadable_settings_change_nothing(self, realm, caplog):
        started(realm)
        realm.kc.leave("ann", SCOUT_ADMIN)
        realm.xnat.faults.add("GET", "siteConfig/primaryAdminUsername", 500)
        realm.tick()
        assert "Administrator" in realm.xnat.roles_of("ann_x")
        assert "status=500" in events(caplog, "protected_settings_unreadable")[0]
        assert (
            realm.metric(
                "change_failures_total",
                action="remove",
                role="Administrator",
                reason="protected_unreadable",
            )
            == 1
        )
        assert realm.metric("read_failures_total", call="settings") == 1
        realm.tick()
        assert "Administrator" not in realm.xnat.roles_of("ann_x")

    @pytest.mark.parametrize(
        ("setting", "value", "reason"),
        [
            ("primaryAdminUsername", "", "empty"),
            ("receivedFileUser", "1 bad", "not_a_login"),
            ("receivedFileUser", 5, "not_text"),
        ],
        ids=["empty", "not-a-login", "not-text"],
    )
    def test_unusable_setting_named_in_the_log(
        self, realm, caplog, setting, value, reason
    ):
        started(realm)
        realm.kc.leave("ann", SCOUT_ADMIN)
        if isinstance(value, str):
            realm.xnat.settings[setting] = value
        else:
            setting_answer = realm.xnat._setting
            realm.xnat._setting = lambda name: (
                httpx.Response(200, json=value)
                if name == setting
                else setting_answer(name)
            )
        realm.tick()
        line = events(caplog, "protected_settings_unreadable")[0]
        assert f"setting={setting}" in line
        assert f"reason={reason}" in line
        assert "1 bad" not in line
        assert "Administrator" in realm.xnat.roles_of("ann_x")

    def test_refused_setting_named_in_the_log(self, realm, caplog):
        started(realm)
        realm.kc.leave("ann", SCOUT_ADMIN)
        realm.xnat.faults.add("GET", "siteConfig/receivedFileUser", 500)
        realm.tick()
        line = events(caplog, "protected_settings_unreadable")[0]
        assert "setting=receivedFileUser" in line
        assert "reason=refused" in line

    def test_one_failed_read_counts_once_per_role_and_action(self, realm):
        """Three removals for one role, dropped by one failed read, are one
        failure of that role: one transient failure must not fire the
        "change keeps failing" alert (threshold 2.5 in 30 minutes)."""
        for name in ("cat", "dan"):
            realm.kc.add_user(name, SCOUT_USER, SCOUT_ADMIN)
            realm.xnat.add(f"{name}_x", "Administrator", user=name)
        started(realm)
        for name in ("ann", "cat", "dan"):
            realm.kc.leave(name, SCOUT_ADMIN)
        realm.xnat.faults.add("GET", "siteConfig/primaryAdminUsername", 500)
        realm.tick()
        assert (
            realm.metric(
                "change_failures_total",
                action="remove",
                role="Administrator",
                reason="protected_unreadable",
            )
            == 1
        )

    def test_unavailable_settings_drop_every_change(self, realm):
        """A stale protected set is never used."""
        realm.kc.add_user("cat", SCOUT_USER, SCOUT_ADMIN)
        realm.xnat.add("cat_x", "Administrator", user="cat")
        started(realm)
        realm.xnat.settings["primaryAdminUsername"] = "cat_x"
        realm.kc.leave("ann", SCOUT_ADMIN)
        realm.kc.leave("cat", SCOUT_ADMIN)
        realm.xnat.faults.add(
            "GET", "siteConfig/primaryAdminUsername", httpx.ConnectTimeout("x")
        )
        realm.tick()
        assert "Administrator" in realm.xnat.roles_of("cat_x")
        assert realm.metric("read_failures_total", call="settings") == 1
        realm.tick()
        assert "Administrator" in realm.xnat.roles_of("cat_x")
        assert "Administrator" not in realm.xnat.roles_of("ann_x")

    def test_failed_settings_fill_step_blocks_later_changes(self, realm):
        """The account named by primaryAdminUsername is never granted on a
        fallback protected set."""
        realm.xnat.settings["primaryAdminUsername"] = "padmin"
        realm.kc.add_user("carol", SCOUT_USER, SCOUT_ADMIN)
        started(realm)
        realm.kc.add_user("bob", SCOUT_ADMIN)
        realm.tick()
        assert "Administrator" in realm.xnat.roles_of("bob_x")
        realm.xnat.add("padmin", user="carol")
        worker = realm.worker
        worker.next_refresh = realm.clock.now() + 10
        worker.next_pending_read = realm.clock.now() + 10.05
        realm.xnat.faults.add("GET", "siteConfig/primaryAdminUsername", 500)
        realm.clock.advance(10)
        realm.settle()
        assert "Administrator" not in realm.xnat.roles_of("padmin")

    def test_failed_check_reads_the_settings_again_before_a_change(self, realm):
        """A change planned after a failed Keycloak check, from the last good
        check, still waits for a fresh read of the protected settings."""
        realm.kc.add_user("dan", SCOUT_USER)
        started(realm)
        realm.kc.add_user("bob", SCOUT_ADMIN)
        realm.xnat.add("dan_x", "Administrator", user="dan")
        realm.xnat.faults.add("GET", "/authDetails/dan_x/", 500)
        realm.tick()
        assert "Administrator" in realm.xnat.roles_of("bob_x")
        assert "Administrator" in realm.xnat.roles_of("dan_x")
        realm.kc.faults.add("GET", "/realms/scout/groups$", 500)
        realm.xnat.settings["primaryAdminUsername"] = "dan_x"
        realm.tick()
        assert realm.xnat.reads("/xapi/users/authDetails/dan_x/") >= 2
        assert "Administrator" in realm.xnat.roles_of("dan_x")

    def test_primary_admin_never_changed(self, realm):
        realm.xnat.settings["primaryAdminUsername"] = "ann_x"
        started(realm)
        realm.kc.leave("ann", SCOUT_ADMIN)
        realm.tick()
        assert "Administrator" in realm.xnat.roles_of("ann_x")


def test_no_change_means_one_holder_read_per_mapping(realm):
    """Protected local holders are not re-read."""
    realm.mappings = (ADMIN, FORMS)
    realm.kc.add_group(FORMS.group)
    started(realm)
    before = len(realm.xnat.log)
    realm.tick()
    realm.tick()
    per_check = [
        ("GET", "/xapi/users/roles/Administrator"),
        ("GET", "/xapi/users/roles/CustomFormManager"),
    ]
    assert sorted(realm.xnat.log[before:]) == sorted(per_check * 2)


class TestDryRun:
    @pytest.mark.parametrize(
        ("global_dry", "mappings"),
        [(True, (ADMIN,)), (False, (mapping(dry_run=True),))],
        ids=["global", "per-mapping"],
    )
    def test_plans_without_requests(self, realm, caplog, global_dry, mappings):
        realm.dry_run = global_dry
        realm.mappings = mappings
        realm.kc.add_user("bob", SCOUT_ADMIN)
        started(realm)
        realm.kc.leave("ann", SCOUT_ADMIN)
        realm.tick()
        realm.tick()
        assert realm.xnat.writes() == []
        assert realm.xnat.reads("/xapi/users/bob_x/roles") == 0
        lines = [m for m in caplog.messages if "dry_run=true" in m]
        assert len(lines) == 2
        assert (
            realm.metric("planned_changes", action="remove", role="Administrator") == 1
        )
        assert realm.metric("mapping_dry_run", role="Administrator") == 1
        assert realm.metric("oldest_due_removal_age_seconds", role="Administrator") == 0

    def test_one_planned_grant_for_an_account_with_two_links(self, realm):
        realm.dry_run = True
        realm.kc.add_user("cat", SCOUT_USER, SCOUT_ADMIN)
        realm.kc.add_user("dan", SCOUT_USER, SCOUT_ADMIN)
        realm.xnat.add("shared", users=("cat", "dan"))
        started(realm)
        assert realm.xnat.writes() == []
        assert (
            realm.metric("planned_changes", action="grant", role="Administrator") == 1
        )

    @staticmethod
    def _primary_admin_outside_the_group(realm):
        realm.dry_run = True
        realm.kc.add_user("boss", SCOUT_USER)
        realm.xnat.add("boss_x", "Administrator", user="boss")
        realm.xnat.settings["primaryAdminUsername"] = "boss_x"

    def test_plan_leaves_out_a_protected_account_from_the_start(self, realm, caplog):
        self._primary_admin_outside_the_group(realm)
        started(realm)
        realm.tick()
        assert not [m for m in caplog.messages if "boss_x" in m and "dry_run" in m]
        assert not realm.metric(
            "planned_changes", action="remove", role="Administrator"
        )

    @pytest.mark.parametrize("fault", [500, 503], ids=["error", "unavailable"])
    def test_unreadable_settings_withhold_the_plan(self, realm, caplog, fault):
        self._primary_admin_outside_the_group(realm)
        realm.kc.leave("ann", SCOUT_ADMIN)
        realm.xnat.faults.add("GET", "primaryAdminUsername", fault, times=10**6)
        started(realm)
        realm.tick()
        assert not [m for m in caplog.messages if "dry_run=true" in m]
        assert realm.metric("read_failures_total", call="settings") >= 1
        assert not realm.metric(
            "planned_changes", action="remove", role="Administrator"
        )
        if fault == 500:
            assert events(caplog, "protected_settings_unreadable")
        else:
            assert events(caplog, "request_unavailable") or events(caplog, "backoff")
        realm.xnat.faults.rules.clear()
        realm.tick(600)
        assert any("ann_x" in m for m in caplog.messages if "dry_run=true" in m)
        assert not [m for m in caplog.messages if "boss_x" in m and "dry_run" in m]

    def test_settings_read_at_each_check_in_dry_run(self, realm):
        realm.dry_run = True
        started(realm)
        reads = realm.xnat.reads("primaryAdminUsername")
        realm.tick()
        realm.tick()
        assert realm.xnat.reads("primaryAdminUsername") - reads == 2

    def test_entry_false_never_overrides_global(self, realm):
        realm.dry_run = True
        realm.mappings = (mapping(dry_run=False),)
        realm.kc.add_user("bob", SCOUT_ADMIN)
        started(realm)
        assert realm.xnat.writes() == []

    def test_switch_to_live_applies_removals_first(self, realm):
        realm.kc.add_user("bob", SCOUT_ADMIN)
        realm.kc.leave("ann", SCOUT_ADMIN)
        started(realm)
        assert [m for m, _ in realm.xnat.writes()] == ["DELETE", "PUT"]


class TestOutages:
    def test_one_unavailable_fails_only_the_item(self, realm, caplog):
        started(realm)
        realm.kc.leave("ann", SCOUT_ADMIN)
        realm.xnat.faults.add("GET", "/xapi/users/roles/", 503)
        realm.tick()
        assert events(caplog, "request_unavailable")
        assert realm.metric("backoff", service="xnat") == 0
        realm.tick()
        assert "Administrator" not in realm.xnat.roles_of("ann_x")

    def test_two_failures_in_a_row_start_no_wait(self, realm):
        for login in ("h1", "h2"):
            realm.xnat.add(login, "Administrator")
        started(realm)
        realm.xnat.faults.add(
            "GET", r"authDetails/h\d", httpx.ReadTimeout("slow"), times=10**6
        )
        realm.tick(realm.tuning.pending_read_interval)
        assert realm.metric("read_failures_total", call="links") == 2
        assert realm.metric("backoff", service="xnat") == 0

    def test_repeated_failures_start_the_wait_and_checks_continue(self, realm, caplog):
        started(realm)
        realm.kc.leave("ann", SCOUT_ADMIN)
        realm.xnat.faults.add("GET", "/xapi", httpx.ConnectError("down"), times=1000)
        realm.tick()
        realm.tick()
        assert realm.metric("backoff", service="xnat") == 1
        checks = realm.metric("last_check_success_timestamp_seconds")
        sent = len(realm.xnat.log)
        realm.tick(realm.tuning.check_interval / 2)
        assert len(realm.xnat.log) == sent
        realm.tick()
        assert realm.metric("backoff", service="xnat") == 1
        assert realm.metric("last_check_success_timestamp_seconds") > checks
        realm.xnat.faults.rules.clear()
        realm.tick(600)
        assert "Administrator" not in realm.xnat.roles_of("ann_x")
        assert realm.metric("backoff", service="xnat") == 0
        assert events(caplog, "backoff_end")

    def test_backoff_stays_at_the_check_interval(self, realm, caplog):
        caplog.set_level(logging.DEBUG, logger="xnat-role-reconciler")
        started(realm)
        realm.kc.add_user("bob", SCOUT_ADMIN)
        realm.xnat.faults.add("GET", "/xapi", 503, times=10_000)
        for _ in range(40):
            realm.tick()
        delays = [
            float(m.split("next_attempt_in=")[1].split()[0])
            for m in events(caplog, "backoff")
        ]
        assert len(delays) >= 5 and set(delays) == {realm.tuning.check_interval}

    def test_one_warning_per_outage_repeats_at_debug(self, realm, caplog):
        caplog.set_level(logging.DEBUG, logger="xnat-role-reconciler")
        started(realm)
        realm.xnat.faults.add("GET", "/xapi", 503, times=10)
        for _ in range(12):
            realm.tick()
        backoffs = levels(caplog, "backoff")
        assert backoffs[0] == logging.WARNING
        assert len(backoffs) > 1 and set(backoffs[1:]) == {logging.DEBUG}
        assert events(caplog, "backoff_end")
        realm.xnat.faults.add("GET", "/xapi", 503, times=10)
        for _ in range(4):
            realm.tick()
        assert levels(caplog, "backoff").count(logging.WARNING) == 2

    def test_successful_check_resets_the_failure_streak(self, realm):
        started(realm)
        realm.kc.faults.add("GET", "/groups$", 503, times=2)
        realm.tick()
        realm.tick()
        realm.tick()
        realm.kc.faults.add("GET", "/groups$", 503, times=1)
        realm.tick()
        assert realm.metric("backoff", service="keycloak") == 0

    def test_keycloak_wait_outlasts_the_next_check_time(self, realm):
        """The back-off starts after the check's own requests, so it ends after
        the next scheduled check; no Keycloak request is sent before it ends."""
        for name in ("carol", "dan"):
            realm.kc.add_user(name, SCOUT_USER, SCOUT_ADMIN)
            realm.xnat.add(f"{name}_x", "Administrator", user=name)
        started(realm)
        for name in ("ann", "carol", "dan"):
            realm.kc.leave(name, SCOUT_ADMIN)
        realm.kc.faults.add("GET", "/users$", httpx.ConnectError("x"), times=3)
        realm.tick()
        assert realm.metric("backoff", service="keycloak") == 1
        calls = len(realm.kc.log)
        realm.clock.t = realm.worker.next_check
        assert realm.worker.waits["keycloak"].until > realm.clock.now()
        realm.worker.step()
        assert len(realm.kc.log) == calls

    def test_check_duration_observed(self, realm):
        started(realm)
        assert realm.metric("check_duration_seconds_count") >= 1

    def test_keycloak_wait_stops_checks_and_changes(self, realm):
        started(realm)
        realm.kc.faults.add("GET", "/groups$", 503, times=3)
        realm.tick()
        realm.tick()
        realm.tick()
        assert realm.metric("backoff", service="keycloak") == 1
        calls = realm.kc.calls("/groups")
        realm.tick(30)
        assert realm.kc.calls("/groups") == calls

    def test_keycloak_wait_drops_queued_changes(self, realm, caplog):
        realm.kc.add_user("carol", SCOUT_USER, SCOUT_ADMIN)
        realm.xnat.add("carol_x", "Administrator", user="carol")
        started(realm)
        realm.xnat.add("hand", "Administrator", user="zed")
        realm.kc.leave("ann", SCOUT_ADMIN)
        realm.kc.leave("carol", SCOUT_ADMIN)
        realm.kc.faults.add("GET", "/users$", httpx.ConnectError("x"), times=3)
        realm.tick()
        assert realm.metric("backoff", service="keycloak") == 1
        assert realm.worker.queue == []
        assert {"Administrator"} <= realm.xnat.roles_of("ann_x") & realm.xnat.roles_of(
            "carol_x"
        )
        realm.settle()
        assert len(events(caplog, "backoff")) == 1
        realm.tick()
        assert not {"Administrator"} & (
            realm.xnat.roles_of("ann_x") | realm.xnat.roles_of("carol_x")
        )

    def test_live_read_resets_the_keycloak_streak(self, realm, monkeypatch):
        """Three non-consecutive failures start no wait."""
        for i in range(4):
            realm.kc.add_user(f"u{i}", SCOUT_USER, SCOUT_ADMIN)
            realm.xnat.add(f"u{i}_x", "Administrator", user=f"u{i}")
        started(realm)
        realm.kc.members[SCOUT_ADMIN].clear()
        kc = realm.worker.executor.kc
        real, calls = kc.user, []

        def flaky(username):
            calls.append(username)
            if len(calls) in (1, 3, 5):
                raise Unavailable("keycloak", "user")
            return real(username)

        monkeypatch.setattr(kc, "user", flaky)
        realm.tick()
        assert realm.metric("backoff", service="keycloak") == 0
        assert len(calls) >= 5

    def test_failed_check_logged_and_discards_queue(self, realm, caplog):
        started(realm)
        realm.kc.faults.add("GET", "/groups$", 500)
        realm.kc.leave("ann", SCOUT_ADMIN)
        realm.tick()
        assert "Administrator" in realm.xnat.roles_of("ann_x")
        assert events(caplog, "check_failed")
        realm.tick()
        assert "Administrator" not in realm.xnat.roles_of("ann_x")

    def test_keycloak_refusal_counted_and_cleared(self, realm):
        started(realm)
        realm.kc.secret = "rotated"
        realm.kc.tokens.clear()
        realm.tick()
        assert (
            realm.metric("auth_failures_total", service="keycloak", status="401") == 1
        )
        assert realm.metric("credentials_rejected", service="keycloak") == 1
        assert realm.metric("credentials_rejected", service="xnat") == 0
        realm.kc.secret = "kc-secret"
        realm.tick()
        assert realm.metric("credentials_rejected", service="keycloak") == 0

    def test_keycloak_groups_refusal_sets_credentials_rejected(self, realm):
        started(realm)
        realm.kc.faults.add("GET", "/groups$", 403)
        realm.tick()
        assert realm.metric("credentials_rejected", service="keycloak") == 1
        realm.tick()
        assert realm.metric("credentials_rejected", service="keycloak") == 0

    def test_keycloak_refusal_of_another_call_is_no_credentials_rejection(self, realm):
        started(realm)
        realm.kc.faults.add("GET", "/members$", 403, times=10)
        realm.tick()
        assert realm.metric("credentials_rejected", service="keycloak") == 0

    def test_signin_rejected_stops_xnat_until_the_password_changes(self, realm, caplog):
        """One refused sign-in, then no request."""
        realm.xnat.password = "changed"
        realm.kc.add_user("bob", SCOUT_ADMIN)
        for _ in range(60):
            realm.tick()
        assert realm.xnat.log == [("GET", "/xapi/siteConfig/buildInfo")]
        assert realm.metric("backoff", service="xnat") == 1
        assert realm.metric("credentials_rejected", service="xnat") == 1
        [line] = events(caplog, "xnat_signin_rejected")
        assert "status=401" in line and 'resume="password_change,restart,' in line
        assert realm.metric("auth_failures_total", service="xnat", status="401") == 1
        assert realm.metric("last_check_success_timestamp_seconds") is not None
        (realm.tmp / "xnat-password").write_text("changed")
        realm.tick()
        assert events(caplog, "xnat_password_changed")
        assert realm.metric("credentials_rejected", service="xnat") == 0
        assert realm.metric("backoff", service="xnat") == 0
        realm.tick()
        assert "Administrator" in realm.xnat.roles_of("bob_x")

    def test_unreadable_password_file_keeps_the_credentials_stop(self, realm, caplog):
        realm.xnat.password = "changed"
        realm.settle()
        (realm.tmp / "xnat-password").unlink()
        for _ in range(20):
            realm.tick()
        assert not events(caplog, "xnat_password_changed")
        assert realm.xnat.reads("buildInfo") == 1
        assert realm.metric("credentials_rejected", service="xnat") == 1

    def test_password_unreadable_at_the_refusal_resumes_after_a_change(
        self, realm, caplog, monkeypatch
    ):
        """The first readable file is the refused password, not a new one."""
        realm.xnat.password = "changed"
        client = realm.worker.executor.xnat
        readable = client.password_fingerprint
        monkeypatch.setattr(client, "password_fingerprint", lambda: None)
        realm.settle()
        monkeypatch.setattr(client, "password_fingerprint", readable)
        realm.tick()
        realm.tick()
        assert not events(caplog, "xnat_password_changed")
        assert realm.xnat.reads("buildInfo") == 1
        (realm.tmp / "xnat-password").write_text("changed")
        realm.tick()
        assert events(caplog, "xnat_password_changed")

    def test_credentials_stop_retries_once_after_six_hours(self, realm, caplog):
        realm.xnat.password = "changed"
        realm.settle()
        realm.tick(realm.tuning.credentials_stop - 1)
        assert realm.xnat.reads("buildInfo") == 1
        realm.tick(1)
        assert realm.xnat.reads("buildInfo") == 2
        assert len(events(caplog, "xnat_signin_rejected")) == 2
        realm.tick()
        assert realm.xnat.reads("buildInfo") == 2
        assert realm.metric("credentials_rejected", service="xnat") == 1

    def test_access_refused_stops_xnat(self, realm, caplog):
        started(realm)
        realm.xnat.faults.add("GET", "/xapi/users/roles/", 403)
        realm.tick()
        assert "call=holders" in events(caplog, "xnat_access_refused")[0]
        assert realm.metric("credentials_rejected", service="xnat") == 1
        sent = len(realm.xnat.log)
        realm.tick()
        assert len(realm.xnat.log) == sent

    def test_access_refused_at_the_settings_read_drops_the_changes(self, realm):
        started(realm)
        realm.kc.leave("ann", SCOUT_ADMIN)
        realm.xnat.faults.add("GET", "siteConfig/primaryAdminUsername", 403)
        realm.tick()
        assert realm.worker.queue == []
        assert realm.metric("credentials_rejected", service="xnat") == 1
        assert realm.metric("read_failures_total", call="settings") == 0
        assert "Administrator" in realm.xnat.roles_of("ann_x")

    def test_403_on_one_account_fails_only_its_change(self, realm, caplog):
        started(realm)
        realm.kc.add_user("bob", SCOUT_ADMIN)
        realm.kc.add_user("carol", SCOUT_ADMIN)
        realm.xnat.add("bob_x", user="bob")
        realm.xnat.add("carol_x", user="carol")
        realm.xnat.faults.add("PUT", "bob_x/roles", 403, times=10**6)
        realm.tick(realm.tuning.pending_read_interval)
        realm.tick()
        assert "Administrator" in realm.xnat.roles_of("carol_x")
        assert "Administrator" not in realm.xnat.roles_of("bob_x")
        assert events(caplog, "xnat_access_refused") == []
        assert realm.metric("credentials_rejected", service="xnat") == 0
        sent = len(realm.xnat.log)
        realm.tick()
        assert len(realm.xnat.log) > sent

    def test_change_not_queued_during_the_keycloak_wait_or_twice_a_check(self, realm):
        started(realm)
        worker = realm.worker
        key = ("change", "ann_x", ADMIN.role)
        item = Item(Order.REMOVAL_WORK, key, change=remove("ann_x"))
        worker.last_attempt[key] = worker.check_started
        worker._enqueue(item)
        assert worker.queue == []
        worker.last_attempt.clear()
        worker.waits["keycloak"] = Wait(realm.clock.now() + 60, 60)
        worker._enqueue(item)
        assert worker.queue == []

    def test_failed_signin_takes_the_normal_backoff(self, realm, caplog):
        started(realm)
        realm.xnat.expire_sessions()
        (realm.tmp / "xnat-password").write_text("")
        for _ in range(30):
            realm.tick()
        delays = [
            float(m.split("next_attempt_in=")[1].split()[0])
            for m in events(caplog, "xnat_signin_failed")
        ]
        assert len(delays) >= 5 and set(delays) == {realm.tuning.check_interval}
        assert not events(caplog, "xnat_signin_rejected")
        assert realm.metric("credentials_rejected", service="xnat") == 0
        assert realm.metric("backoff", service="xnat") == 1

    def test_signin_answered_500_takes_the_normal_backoff(self, realm, caplog):
        started(realm)
        realm.xnat.expire_sessions()
        realm.xnat.faults.add("GET", "buildInfo", 500, times=10**6)
        before = realm.xnat.reads("buildInfo")
        for _ in range(10):
            realm.tick()
        assert realm.xnat.reads("buildInfo") - before <= 10
        assert events(caplog, "xnat_signin_failed")
        assert realm.metric("backoff", service="xnat") == 1

    def test_session_expiry_signs_in_again(self, realm):
        started(realm)
        realm.xnat.expire_sessions()
        realm.kc.leave("ann", SCOUT_ADMIN)
        realm.tick()
        assert "Administrator" not in realm.xnat.roles_of("ann_x")

    def test_unexpected_error_counted_and_queue_cleared(
        self, realm, caplog, monkeypatch
    ):
        started(realm)
        realm.kc.leave("ann", SCOUT_ADMIN)
        monkeypatch.setattr(realm.worker.executor, "holders", lambda role: 1 / 0)
        realm.tick()
        assert realm.metric("step_errors_total") == 1
        assert realm.worker.queue == []

    def test_error_in_the_check_waits_before_the_next(self, realm, monkeypatch):
        """No tight loop."""
        started(realm)
        monkeypatch.setattr(realm.worker.kc, "top_level_groups", lambda: 1 / 0)
        realm.clock.advance(60)
        waits = [realm.worker.step() for _ in range(5)]
        assert waits[0] == realm.tuning.check_interval
        assert realm.metric("step_errors_total") == 1

    def test_error_in_a_fill_step_moves_it_back(self, realm, monkeypatch):
        calls = []
        monkeypatch.setattr(
            realm.worker.executor, "protected", lambda: calls.append(1) / 0
        )
        waits = [realm.worker.step() for _ in range(10)]
        assert realm.tuning.check_interval in waits
        assert realm.worker.full_read.failed
        realm.clock.advance(realm.tuning.check_interval)
        realm.worker.step()
        assert len(calls) == 1

    def test_backoff_starts_after_three_timeouts_in_the_fill(self, world):
        """Fill steps of holders whose links were already read send no request."""
        for i in range(20):
            world.kc.add_user(f"h{i:02}", SCOUT_USER, SCOUT_ADMIN)
            world.xnat.add(f"h{i:02}_x", "Administrator", user=f"h{i:02}")
        world.xnat.faults.add("GET", r"authDetails/h\d[13579]_x", 500, times=10)
        worker = world.worker
        while not (worker.full_read and worker.full_read.stage == 2):
            world.clock.advance(worker.step())
        world.xnat.faults.rules.clear()
        world.xnat.faults.add("GET", "", httpx.ReadTimeout("down"), times=10**6)
        sent = len(world.xnat.log)
        while not worker.waits["xnat"].active(world.clock.now()):
            world.clock.advance(worker.step())
        assert len(world.xnat.log) - sent == 3

    @pytest.mark.parametrize("answer", [500, None], ids=["500", "200"])
    def test_fill_step_after_a_backoff_ends_it(self, realm, caplog, answer):
        worker = realm.worker
        if answer:
            realm.xnat.faults.add("GET", "/data/services/features", answer)
        worker.waits["xnat"] = Wait(realm.clock.now(), realm.tuning.check_interval)
        worker.streak["xnat"] = 2
        worker.step()
        assert realm.metric("read_failures_total", call="roles") == (1 if answer else 0)
        assert events(caplog, "backoff_end") == ["event=backoff_end service=xnat"]
        assert worker.streak["xnat"] == 0

    def test_password_file_not_read_without_a_refusal(self, realm, monkeypatch):
        client = realm.worker.xnat
        reads = []
        real = client.password_fingerprint
        monkeypatch.setattr(
            client, "password_fingerprint", lambda: reads.append(1) or real()
        )
        started(realm)
        realm.kc.leave("ann", SCOUT_ADMIN)
        realm.tick()
        assert "Administrator" not in realm.xnat.roles_of("ann_x")
        assert reads == []

    @pytest.mark.parametrize("cause", ["500", "empty_password"])
    def test_failed_signin_is_no_auth_failure(self, realm, caplog, cause):
        started(realm)
        realm.xnat.expire_sessions()
        if cause == "500":
            realm.xnat.faults.add("GET", "buildInfo", 500)
        else:
            (realm.tmp / "xnat-password").write_text("")
        realm.kc.leave("ann", SCOUT_ADMIN)
        realm.tick()
        assert events(caplog, "xnat_signin_failed")
        assert realm.metric("auth_failures_total", service="xnat") is None

    def test_failed_signin_then_success_logs_no_backoff_end(self, realm, caplog):
        started(realm)
        realm.xnat.expire_sessions()
        realm.xnat.faults.add("GET", "buildInfo", 500)
        realm.kc.leave("ann", SCOUT_ADMIN)
        realm.tick()
        realm.tick()
        assert "Administrator" not in realm.xnat.roles_of("ann_x")
        assert events(caplog, "backoff") == []
        assert events(caplog, "backoff_end") == []

    def test_backoff_then_failed_signin_then_success_logs_one_pair(self, realm, caplog):
        started(realm)
        realm.xnat.faults.add("GET", "", httpx.ReadTimeout("down"), times=10**6)
        realm.kc.leave("ann", SCOUT_ADMIN)
        while not events(caplog, "backoff"):
            realm.tick()
        realm.xnat.faults.rules.clear()
        realm.xnat.expire_sessions()
        realm.xnat.faults.add("GET", "buildInfo", 500)
        for _ in range(4):
            realm.tick()
        assert events(caplog, "xnat_signin_failed")
        assert "Administrator" not in realm.xnat.roles_of("ann_x")
        assert len(events(caplog, "backoff")) == 1
        assert len(events(caplog, "backoff_end")) == 1

    @pytest.mark.parametrize(
        ("mode", "dry_run", "removal"),
        [
            (AccountSyncMode.OFF, False, False),
            (AccountSyncMode.OFF, True, False),
            (AccountSyncMode.OFF, False, True),
            (AccountSyncMode.LIVE, False, False),
        ],
        ids=["role-sync", "dry-run-mapping", "removal-queued", "account-sync-live"],
    )
    def test_outage_reads_stay_under_the_reads_failing_threshold(
        self, realm, caplog, mode, dry_run, removal
    ):
        """An hour of XNAT scaled down, then an hour of XNAT answering."""
        (threshold,) = THRESHOLD.findall(
            (ALERT_DIR / "xnat-role-reconciler-read-failing-alert.json.j2").read_text()
        )
        realm.mode, realm.mappings = mode, (mapping(dry_run=dry_run),)
        started(realm)
        if removal:
            realm.kc.leave("ann", SCOUT_ADMIN)
        before = sum(realm.samples("read_failures_total").values())
        for method in ("GET", "PUT", "POST", "DELETE"):
            realm.xnat.faults.add(method, "", httpx.ConnectError("down"), times=10**6)
        run_for(realm, 3600)
        during = sum(realm.samples("read_failures_total").values()) - before
        realm.xnat.faults.rules.clear()
        run_for(realm, 3600)
        after = sum(realm.samples("read_failures_total").values()) - before - during
        assert (during, after, len(events(caplog, "backoff_end"))) == (2, 0, 1)
        assert during < float(threshold)

    def test_settings_read_unavailable_during_the_backoff_is_not_counted(self, realm):
        """The first failed read of a queued removal is counted; the reads
        while XNAT is in the back-off are not."""
        started(realm)
        realm.kc.leave("ann", SCOUT_ADMIN)
        realm.xnat.faults.add("GET", "", httpx.ConnectError("down"), times=10**6)
        realm.tick()
        first = realm.metric("read_failures_total", call="settings")
        while not realm.metric("backoff", service="xnat"):
            realm.tick()
        counted = realm.metric("read_failures_total", call="settings")
        for _ in range(3):
            realm.tick()
        assert (
            first,
            realm.metric("read_failures_total", call="settings"),
            realm.metric("backoff", service="xnat"),
        ) == (1.0, counted, 1.0)

    @pytest.mark.parametrize("streak", [0, 2], ids=["first-failure", "backoff-start"])
    @pytest.mark.parametrize(
        ("item", "call"),
        [
            (Item(Order.PENDING, ("pending",)), "logins"),
            (Item(Order.PENDING, worker_module.ROLES_READ), "roles"),
            (Item(Order.PENDING, worker_module.PROFILES_READ), "profiles"),
            (Item(Order.PENDING, ("links", "bob_x"), login="bob_x"), "links"),
            (Step(StepKind.ROLES), "roles"),
            (Step(StepKind.LINKS, "bob_x"), "links"),
        ],
        ids=[
            "login-list",
            "defined-roles",
            "profiles",
            "link-read",
            "full-read-roles-step",
            "full-read-links-step",
        ],
    )
    def test_unavailable_read_counted_only_before_the_backoff(
        self, realm, item, call, streak
    ):
        """A `Step` runs as the start-up fill's first step."""
        realm.mode = AccountSyncMode.LIVE
        worker = realm.worker
        realm.xnat.faults.add("GET", "", httpx.ConnectError("down"), times=10**6)
        worker.streak["xnat"] = streak
        if isinstance(item, Step):
            worker.full_read.queue.appendleft(item)
            item = item.kind
        worker._run_one(item)
        assert (
            realm.metric("read_failures_total", call=call),
            worker.streak["xnat"],
        ) == ({0: 1.0, 2: 0.0}[streak], streak + 1)


PRIV = mapping("/privileged", "Privileged")


def slow(world, monkeypatch, holders=0.0, check=0.0):
    """Each holder read, and each Keycloak check, takes this long."""
    client, kc = world.worker.xnat, world.worker.kc
    real_holders, real_groups = client.holders, kc.top_level_groups

    def slow_holders(role):
        world.clock.advance(holders)
        return real_holders(role)

    def slow_groups():
        world.clock.advance(check)
        return real_groups()

    monkeypatch.setattr(client, "holders", slow_holders)
    monkeypatch.setattr(kc, "top_level_groups", slow_groups)


def queued(world, kind):
    return [i.key for i in world.worker.queue if i.key[0] == kind]


def run_holder_reads(world):
    """Run the due check and every holder read it queued."""
    world.worker.step()
    while queued(world, "holders"):
        world.worker.step()


def holder_reads(world, role, since=0):
    return sum(
        1
        for m, p in world.xnat.log[since:]
        if m == "GET" and p == f"/xapi/users/roles/{role}"
    )


class TestQueuedWork:
    """Holder reads and changes still queued when the next Keycloak check
    succeeds."""

    @pytest.fixture
    def three(self, realm):
        realm.mappings = (ADMIN, FORMS, PRIV)
        for group in (FORMS.group, PRIV.group):
            realm.kc.add_group(group)
        return started(realm)

    def changes_queued(self, world):
        """Run the due check and its holder reads, then stop at the next check
        time."""
        run_holder_reads(world)
        world.clock.t = world.worker.next_check

    @pytest.mark.parametrize(
        ("holder_seconds", "check_seconds"),
        [(19.5, 0), (19.9, 0), (20, 0), (21, 0), (45, 0), (70, 0), (21, 25)],
    )
    def test_slow_holder_reads_still_remove_and_grant(
        self, three, monkeypatch, holder_seconds, check_seconds
    ):
        slow(three, monkeypatch, holder_seconds, check_seconds)
        three.kc.leave("ann", SCOUT_ADMIN)
        three.kc.add_user("bob", SCOUT_ADMIN)
        run_for(three, 1800)
        assert "Administrator" not in three.xnat.roles_of("ann_x")
        assert "Administrator" in three.xnat.roles_of("bob_x")

    def test_grant_made_when_the_holder_reads_outlast_the_check(
        self, three, monkeypatch
    ):
        slow(three, monkeypatch, holders=21)
        three.kc.add_user("bob", SCOUT_ADMIN)
        run_for(three, 1800)
        assert "Administrator" in three.xnat.roles_of("bob_x")

    @pytest.mark.parametrize("seconds", [21, 25, 61, 70])
    def test_holder_with_unknown_links_removed_after_a_slow_start(
        self, realm, monkeypatch, seconds
    ):
        realm.mappings = (ADMIN, FORMS, PRIV)
        for group in (FORMS.group, PRIV.group):
            realm.kc.add_group(group)
        realm.kc.leave("ann", SCOUT_ADMIN)
        slow(realm, monkeypatch, holders=seconds)
        run_for(realm, 3600)
        assert "Administrator" not in realm.xnat.roles_of("ann_x")

    @pytest.mark.parametrize("seconds", [21, 25, 61, 70])
    def test_hand_granted_holder_removed_with_slow_holder_reads(
        self, three, monkeypatch, seconds
    ):
        slow(three, monkeypatch, holders=seconds)
        three.kc.add_user("eve", SCOUT_USER)
        three.xnat.add("eve_x", "Administrator", user="eve")
        run_for(three, 3600)
        assert "Administrator" not in three.xnat.roles_of("eve_x")

    def test_kept_removal_of_a_skipped_mapping_is_made(self, three):
        three.kc.add_user("ann", FORMS.group)
        three.xnat.accounts["ann_x"].roles.add(FORMS.role)
        three.tick()
        three.kc.leave("ann", FORMS.group)
        three.kc.add_user("bob", FORMS.group)
        three.clock.advance(three.tuning.check_interval)
        self.changes_queued(three)
        assert queued(three, "change") == [
            ("change", "ann_x", FORMS.role),
            ("change", "bob_x", FORMS.role),
        ]
        group = three.kc.groups[SCOUT_USER]
        three.kc.faults.add("GET", f"/groups/{group}/members", 500)
        three.settle()
        assert FORMS.role not in three.xnat.roles_of("ann_x")
        assert FORMS.role not in three.xnat.roles_of("bob_x")

    def test_undefined_role_drops_its_kept_removal(self, three):
        three.xnat.accounts["bob_x"].roles.add(FORMS.role)
        three.kc.leave("ann", SCOUT_ADMIN)
        three.clock.advance(three.tuning.check_interval)
        self.changes_queued(three)
        assert queued(three, "change") == [
            ("change", "ann_x", ADMIN.role),
            ("change", "bob_x", FORMS.role),
        ]
        three.xnat.defined.discard(FORMS.role)
        three.worker.copy.defined_roles = frozenset(three.xnat.defined)
        run_for(three, 120)
        assert "Administrator" not in three.xnat.roles_of("ann_x")
        assert FORMS.role in three.xnat.roles_of("bob_x")

    def test_unreadable_settings_at_a_kept_change_drop_it(self, three, caplog):
        three.kc.add_user("cat", SCOUT_USER, SCOUT_ADMIN)
        three.xnat.add("cat_x", "Administrator", user="cat")
        three.tick()
        three.kc.leave("ann", SCOUT_ADMIN)
        three.kc.leave("cat", SCOUT_ADMIN)
        three.clock.advance(three.tuning.check_interval)
        self.changes_queued(three)
        assert len(queued(three, "change")) == 2
        three.xnat.faults.add("GET", "siteConfig/primaryAdminUsername", 500)
        three.settle()
        assert "dropped=2" in events(caplog, "protected_settings_unreadable")[0]
        assert (
            three.metric(
                "change_failures_total",
                action="remove",
                role="Administrator",
                reason="protected_unreadable",
            )
            == 1
        )
        assert three.xnat.writes() == []
        three.tick()
        assert "Administrator" not in three.xnat.roles_of("ann_x")
        assert "Administrator" not in three.xnat.roles_of("cat_x")

    def test_queued_grants_delay_a_removal_by_at_most_one_check(self, realm):
        users = [f"u{i:04}" for i in range(900)]
        for user in users:
            realm.kc.add_user(user, SCOUT_USER)
            realm.xnat.add(f"{user}_x", user=user)
        realm.settle(max_steps=5000)
        realm.tick()
        for user in users:
            realm.kc.add_user(user, SCOUT_ADMIN)
        realm.clock.advance(realm.tuning.check_interval)
        run_for(realm, 20)
        granted = sum("Administrator" in realm.xnat.roles_of(f"{u}_x") for u in users)
        assert 0 < granted < len(users)
        realm.kc.leave("ann", SCOUT_ADMIN)
        left = realm.clock.now()
        while "Administrator" in realm.xnat.roles_of("ann_x"):
            realm.clock.advance(realm.worker.step())
            assert realm.clock.now() - left <= 2 * realm.tuning.check_interval + 5

    def test_kept_grant_not_sent_for_a_skipped_mapping(
        self, world, caplog, monkeypatch
    ):
        world.mappings = (ADMIN, FORMS)
        world.kc.add_group(FORMS.group)
        world.kc.add_user("bob", SCOUT_ADMIN)
        world.xnat.add("bob_x", "Administrator", user="bob")
        started(world)
        slow(world, monkeypatch, holders=35)
        world.kc.add_user("bob", FORMS.group)
        world.clock.advance(world.tuning.check_interval)
        world.worker.step()
        group = world.kc.groups[SCOUT_USER]
        world.kc.faults.add("GET", f"/groups/{group}/members", 500, times=10**6)
        run_for(world, 200)
        assert any(
            "reason=approval_group_unavailable" in m
            for m in events(caplog, "mapping_skipped")
        )
        assert FORMS.role not in world.xnat.roles_of("bob_x")
        assert world.xnat.writes() == []

    def test_undefined_role_drops_its_kept_holder_read(self, three, monkeypatch):
        slow(three, monkeypatch, holders=25)
        three.kc.add_user("bob", FORMS.group)
        worker = three.worker
        three.clock.advance(three.tuning.check_interval)
        worker.step()
        assert ("holders", FORMS.role) in queued(three, "holders")
        three.xnat.defined.discard(FORMS.role)
        worker.copy.defined_roles = frozenset(three.xnat.defined)
        three.clock.t = worker.next_check
        sent = len(three.xnat.log)
        worker.step()
        assert FORMS.role not in worker.awaiting
        run_for(three, 300)
        assert not [p for _, p in three.xnat.log[sent:] if p.endswith(FORMS.role)]
        assert three.metric("step_errors_total") == 0

    def test_undefined_role_drops_its_kept_grant(self, three):
        three.kc.add_user("bob", FORMS.group)
        three.kc.leave("ann", SCOUT_ADMIN)
        three.clock.advance(three.tuning.check_interval)
        self.changes_queued(three)
        assert queued(three, "change") == [
            ("change", "ann_x", ADMIN.role),
            ("change", "bob_x", FORMS.role),
        ]
        three.xnat.defined.discard(FORMS.role)
        three.worker.copy.defined_roles = frozenset(three.xnat.defined)
        sent = len(three.xnat.log)
        run_for(three, 120)
        assert "Administrator" not in three.xnat.roles_of("ann_x")
        assert not [p for _, p in three.xnat.log[sent:] if p.endswith(FORMS.role)]
        assert three.metric("step_errors_total") == 0

    def test_kept_change_reads_the_settings_again_first(self, three):
        three.kc.add_user("cat", SCOUT_USER, SCOUT_ADMIN)
        three.xnat.add("cat_x", "Administrator", user="cat")
        three.tick()
        three.kc.leave("ann", SCOUT_ADMIN)
        three.kc.leave("cat", SCOUT_ADMIN)
        three.clock.advance(three.tuning.check_interval)
        run_holder_reads(three)
        three.worker.step()
        assert "Administrator" not in three.xnat.roles_of("ann_x")
        three.clock.t = three.worker.next_check
        sent = len(three.xnat.log)
        three.worker.step()
        requests = [p for _, p in three.xnat.log[sent:]]
        assert requests[:2] == [
            "/xapi/siteConfig/primaryAdminUsername",
            "/xapi/siteConfig/receivedFileUser",
        ]
        assert ("DELETE", "/xapi/users/cat_x/roles/Administrator") in three.xnat.log[
            sent:
        ]
        assert not [p for p in requests if p.startswith("/xapi/users/roles/")]

    @pytest.mark.parametrize(
        "answer", [500, httpx.ReadTimeout("slow")], ids=["500", "timeout"]
    )
    def test_failed_check_drops_the_kept_work(self, three, answer):
        three.kc.leave("ann", SCOUT_ADMIN)
        three.clock.advance(three.tuning.check_interval)
        self.changes_queued(three)
        three.kc.faults.add("GET", "/groups$", answer)
        sent = len(three.xnat.log)
        three.settle()
        assert three.worker.queue == []
        assert three.xnat.log[sent:] == []
        three.tick()
        assert "Administrator" not in three.xnat.roles_of("ann_x")

    def test_holder_read_lost_to_a_failed_signin_is_sent_again(
        self, three, monkeypatch
    ):
        slow(three, monkeypatch, holders=25)
        client = three.worker.xnat
        timed = client.holders
        failed = []

        def holders(role):
            if role == FORMS.role and not failed:
                failed.append(role)
                three.xnat.expire_sessions()
                three.xnat.faults.add("GET", "buildInfo", 500)
            return timed(role)

        monkeypatch.setattr(client, "holders", holders)
        three.clock.advance(three.tuning.check_interval)
        sent = len(three.xnat.log)
        run_for(three, 170)
        assert failed
        assert [
            p.rpartition("/")[2]
            for _, p in three.xnat.log[sent:]
            if p.startswith("/xapi/users/roles/")
        ] == [ADMIN.role, FORMS.role, PRIV.role, FORMS.role]
        assert FORMS.role in three.worker.holders_ok

    def test_dry_run_plan_logged_once_with_slow_holder_reads(
        self, realm, caplog, monkeypatch
    ):
        realm.dry_run = True
        realm.mappings = (ADMIN, FORMS, PRIV)
        for group in (FORMS.group, PRIV.group):
            realm.kc.add_group(group)
        realm.kc.leave("ann", SCOUT_ADMIN)
        started(realm)
        slow(realm, monkeypatch, holders=35)
        worker, kept = realm.worker, []
        keep_queue = worker._keep_queue
        monkeypatch.setattr(
            worker, "_keep_queue", lambda: kept.append(keep_queue()) or kept[-1]
        )
        run_for(realm, 3 * realm.tuning.check_interval)
        assert True in kept
        lines = [m for m in events(caplog, "role_removed") if "login=ann_x" in m]
        assert len(lines) == 1 and "dry_run=true" in lines[0]
        assert realm.xnat.writes() == []

    def test_no_second_holder_read_for_a_mapping_already_read(self, three, monkeypatch):
        slow(three, monkeypatch, holders=25)
        worker = three.worker
        three.clock.advance(three.tuning.check_interval)
        sent = len(three.xnat.log)
        worker.step()
        three.clock.t = worker.next_check
        worker.step()
        while queued(three, "holders"):
            worker.step()
        assert [holder_reads(three, m.role, sent) for m in three.mappings] == [1, 1, 1]

    def test_retiring_mapping_removes_with_kept_work(self, realm):
        retiring = mapping(FORMS.group, FORMS.role, retire=True)
        realm.mappings = (ADMIN, retiring)
        realm.kc.add_group(FORMS.group)
        realm.kc.add_user("cat", SCOUT_USER, SCOUT_ADMIN)
        realm.xnat.add("cat_x", "Administrator", user="cat")
        started(realm)
        realm.xnat.accounts["bob_x"].roles.add(FORMS.role)
        realm.kc.leave("cat", SCOUT_ADMIN)
        realm.clock.advance(realm.tuning.check_interval)
        run_holder_reads(realm)
        assert len(queued(realm, "change")) == 2
        realm.clock.t = realm.worker.next_check
        realm.settle()
        assert FORMS.role not in realm.xnat.roles_of("bob_x")
        assert "Administrator" not in realm.xnat.roles_of("cat_x")


class TestStaleCheck:
    """No change is planned from a Keycloak check older than the last one
    that failed, nor for a role that XNAT no longer defines."""

    @pytest.mark.parametrize(
        ("answer", "times"),
        [(500, 10**6), (httpx.ReadTimeout("slow"), 2)],
        ids=["500", "timeout"],
    )
    def test_link_read_after_a_failed_check_removes_nothing(
        self, world, caplog, answer, times
    ):
        world.mappings = (ADMIN, FORMS)
        world.kc.add_group(FORMS.group)
        world.kc.add_user("cat", SCOUT_USER)
        world.xnat.add("cat_x", FORMS.role, user="cat")
        world.xnat.faults.add("GET", "authDetails/cat_x", 500, times=10**6)
        started(world)
        assert FORMS.role in world.xnat.roles_of("cat_x")
        world.kc.drop_group(FORMS.group)
        world.kc.faults.add("GET", "/admin/realms/scout/groups$", answer, times=times)
        world.xnat.faults.rules.clear()
        reads = world.xnat.reads("authDetails/cat_x")
        for _ in range(times if times < 3 else 3):
            world.tick()
        assert world.xnat.reads("authDetails/cat_x") > reads
        assert FORMS.role in world.xnat.roles_of("cat_x")
        assert world.xnat.writes() == []

    def test_first_roles_read_after_a_failed_check_removes_nothing(self, world, caplog):
        world.mappings = (ADMIN, FORMS)
        world.kc.add_group(FORMS.group)
        world.kc.add_user("cat", SCOUT_USER)
        world.xnat.add("cat_x", FORMS.role, user="cat")
        world.xnat.faults.add("GET", "buildInfo", 500, times=10**6)
        started(world)
        assert world.worker.result is not None and not world.worker.roles_tried
        world.kc.drop_group(FORMS.group)
        world.kc.faults.add("GET", "/admin/realms/scout/groups$", 500, times=10**6)
        world.tick()
        assert events(caplog, "check_failed")
        world.xnat.faults.rules.clear()
        for _ in range(3):
            world.tick()
        assert world.worker.roles_tried
        assert FORMS.role in world.xnat.roles_of("cat_x")
        assert world.xnat.writes() == []

    def test_failed_check_does_not_log_the_dry_run_plan_again(self, world, caplog):
        world.dry_run = True
        world.kc.add_user("ann", SCOUT_USER)
        world.xnat.add("ann_x", "Administrator", user="ann")
        world.xnat.add("loc", "Administrator")
        started(world)
        worker = world.worker
        assert len(events(caplog, "role_removed")) == 1
        world.kc.faults.add("GET", "/groups$", 500)
        world.clock.t = worker.next_check
        worker.links_read_at["loc"] = world.clock.now() - 900
        check_at = worker.next_check
        while world.clock.now() < check_at + world.tuning.check_interval:
            world.clock.advance(worker.step())
        assert events(caplog, "check_failed")
        assert world.xnat.reads("authDetails/loc") >= 2
        world.tick()
        assert len(events(caplog, "role_removed")) == 1

    def test_link_read_sends_no_change_for_a_role_found_undefined(self, world, caplog):
        world.mappings = (ADMIN, FORMS)
        world.kc.add_group(FORMS.group)
        world.kc.add_user("ann", SCOUT_USER, FORMS.group)
        world.xnat.add("ann_x", user="ann")
        for i in range(30):
            world.xnat.add(f"a{i:02}_x")
        world.xnat.faults.add("GET", "authDetails/ann_x", 500)
        started(world)
        worker = world.worker
        assert "ann_x" in worker.copy.link_retry
        world.xnat.defined.discard(FORMS.role)
        world.clock.t = worker.next_check
        worker.step()
        worker.next_refresh = world.clock.now()
        worker.last_attempt[("links", "ann_x")] = world.clock.now() - 900
        sent = len(world.xnat.log)
        while world.clock.now() < worker.next_check:
            world.clock.advance(worker.step())
        requests = [
            (m, p)
            for m, p in world.xnat.log[sent:]
            if "features" in p or m == "PUT" or "authDetails/ann_x" in p
        ]
        assert requests[0] == ("GET", "/data/services/features")
        assert any("authDetails/ann_x" in p for _, p in requests[1:])
        assert FORMS.role not in world.xnat.roles_of("ann_x")
        assert world.xnat.writes() == []


class TestLostWriteAnswer:
    """A write whose answer never arrived: XNAT may or may not have applied it."""

    @pytest.mark.parametrize(
        ("action", "method", "login", "known"),
        [
            (
                "remove",
                "DELETE",
                "ann_x",
                "keycloak_user=ann removal_reason=not_member",
            ),
            ("grant", "PUT", "bob_x", "keycloak_user=bob"),
        ],
    )
    def test_write_timeout_logged_and_counted(
        self, realm, caplog, action, method, login, known
    ):
        started(realm)
        realm.kc.leave("ann", SCOUT_ADMIN)
        realm.kc.add_user("bob", SCOUT_ADMIN)
        realm.xnat.faults.add(
            method, f"{login}/roles/Administrator", httpx.ReadTimeout("slow")
        )
        caplog.clear()
        realm.tick()
        [line] = events(caplog, "change_failed")
        assert line == (
            f"event=change_failed action={action} login={login} role=Administrator"
            f" reason=outcome_unknown status=0 {known}"
        )
        assert levels(caplog, "change_failed") == [logging.ERROR]
        assert (
            realm.metric(
                "change_failures_total",
                action=action,
                role="Administrator",
                reason="outcome_unknown",
            )
            == 1
        )
        assert "call=" + action in events(caplog, "request_unavailable")[0]

    def test_removal_applied_behind_a_504_is_logged_once(self, realm, caplog):
        started(realm)
        route = realm.xnat._route

        def applied_then_504(method, path):
            response = route(method, path)
            return httpx.Response(504) if method == "DELETE" else response

        realm.xnat._route = applied_then_504
        realm.kc.leave("ann", SCOUT_ADMIN)
        caplog.clear()
        realm.tick()
        assert "Administrator" not in realm.xnat.roles_of("ann_x")
        [line] = events(caplog, "change_failed")
        assert "login=ann_x" in line and "reason=outcome_unknown status=504" in line
        realm.xnat._route = route
        realm.tick()
        assert events(caplog, "role_removed") == []
        assert len(events(caplog, "change_failed")) == 1

    def test_write_refused_then_signin_timeout_logs_no_lost_answer(
        self, realm, caplog, monkeypatch
    ):
        started(realm)
        realm.kc.leave("ann", SCOUT_ADMIN)
        client = realm.worker.xnat
        real = client.remove

        def remove(login, role):
            realm.xnat.expire_sessions()
            realm.xnat.faults.add("GET", "buildInfo", httpx.ReadTimeout("slow"))
            return real(login, role)

        monkeypatch.setattr(client, "remove", remove)
        realm.tick()
        assert "call=signin" in events(caplog, "request_unavailable")[0]
        assert events(caplog, "change_failed") == []
        assert change_failures(realm) == 0

    def test_keycloak_timeout_in_the_live_read_logs_no_lost_answer(self, realm, caplog):
        started(realm)
        realm.kc.leave("ann", SCOUT_ADMIN)
        realm.kc.add_user("bob", SCOUT_ADMIN)
        realm.kc.faults.add("GET", "/users/[^/]+/groups$", httpx.ReadTimeout("slow"))
        realm.tick()
        assert "service=keycloak" in events(caplog, "request_unavailable")[0]
        assert events(caplog, "change_failed") == []
        assert change_failures(realm) == 0

    def test_same_write_timing_out_twice_counts_twice_logs_once(self, realm, caplog):
        started(realm)
        realm.kc.leave("ann", SCOUT_ADMIN)
        realm.xnat.faults.add(
            "DELETE", "ann_x/roles/Administrator", httpx.ReadTimeout("slow"), times=2
        )
        caplog.set_level(logging.DEBUG, logger="xnat-role-reconciler")
        realm.tick()
        realm.tick()
        assert levels(caplog, "change_failed") == [logging.ERROR, logging.DEBUG]
        assert (
            realm.metric(
                "change_failures_total",
                action="remove",
                role="Administrator",
                reason="outcome_unknown",
            )
            == 2
        )
        assert realm.worker.due_since
        realm.tick()
        assert "Administrator" not in realm.xnat.roles_of("ann_x")


class TestStepErrorInAFullRead:
    def test_error_in_a_links_step_lets_the_fill_complete(
        self, world, caplog, monkeypatch
    ):
        world.kc.add_user("ann", SCOUT_USER, SCOUT_ADMIN)
        world.xnat.add("ann_x", "Administrator", user="ann")
        world.xnat.add("zed_x", user="zed")
        world.xnat.add("zoe_x", user="zoe")
        worker = world.worker
        real = worker.executor.links

        def links(login):
            if login == "zed_x":
                raise KeyError("bug")
            return real(login)

        monkeypatch.setattr(worker.executor, "links", links)
        run_for(world, 2 * world.tuning.check_interval)
        assert world.metric("step_errors_total") == 1
        assert worker.copy.full_read_done
        assert worker.copy.link_retry == {"zed_x"}
        assert "zoe_x" in worker.copy.links

    def test_error_in_the_last_links_step_completes_the_fill(
        self, world, caplog, monkeypatch
    ):
        world.kc.add_user("ann", SCOUT_USER, SCOUT_ADMIN)
        world.xnat.add("ann_x", "Administrator", user="ann")
        world.xnat.add("zed_x", user="zed")
        worker = world.worker
        real = worker.executor.links

        def links(login):
            if login == "zed_x":
                raise KeyError("bug")
            return real(login)

        monkeypatch.setattr(worker.executor, "links", links)
        run_for(world, world.tuning.check_interval)
        assert world.metric("step_errors_total") == 1
        assert worker.full_read is None and worker.copy.full_read_done
        assert len(events(caplog, "full_read_complete")) == 1

    def test_error_in_the_roles_step_lets_removals_start(self, realm, monkeypatch):
        worker = realm.worker
        real, calls = worker.executor.defined_roles, []

        def defined_roles():
            calls.append(1)
            if len(calls) == 1:
                raise KeyError("bug")
            return real()

        monkeypatch.setattr(worker.executor, "defined_roles", defined_roles)
        realm.kc.leave("ann", SCOUT_ADMIN)
        realm.settle()
        assert realm.metric("step_errors_total") == 1
        assert worker.roles_tried
        assert queued(realm, "holders") == [("holders", ADMIN.role)]
        realm.tick()
        assert "Administrator" not in realm.xnat.roles_of("ann_x")

    def test_error_after_the_step_was_done_fails_no_other_step(
        self, world, monkeypatch
    ):
        world.kc.add_user("ann", SCOUT_USER, SCOUT_ADMIN)
        world.xnat.add("ann_x", "Administrator", user="ann")
        world.xnat.add("yan_x", user="yan")
        world.xnat.add("zed_x", user="zed")
        worker = world.worker
        real, raised = worker._try_complete, []

        def try_complete():
            read = worker.full_read
            if not raised and read.queue and read.queue[0].name == "zed_x":
                raised.append(1)
                raise KeyError("bug")
            real()

        monkeypatch.setattr(worker, "_try_complete", try_complete)
        while not raised:
            world.clock.advance(worker.step())
        assert [step.name for step in worker.full_read.queue] == ["zed_x"]
        assert worker.full_read.failed == []
        assert worker.copy.link_retry == set()
        run_for(world, 1)
        assert worker.copy.full_read_done
        assert "zed_x" in worker.copy.links


class TestStepErrorAfterTheStep:
    """An unexpected error after the step's request, in the step's own
    bookkeeping."""

    def fail_once(self, world, monkeypatch, when):
        worker, failed = world.worker, []
        succeeded = worker._succeeded

        def fail(service):
            succeeded(service)
            if not failed and when(worker):
                failed.append(1)
                raise KeyError("bug")

        monkeypatch.setattr(worker, "_succeeded", fail)
        return failed

    def test_error_after_the_full_read_closed(self, realm, monkeypatch):
        failed = self.fail_once(realm, monkeypatch, lambda w: w.full_read is None)
        realm.settle()
        assert failed and realm.metric("step_errors_total") == 1
        assert realm.worker.copy.full_read_done
        realm.tick()
        assert realm.metric("step_errors_total") == 1

    def test_error_after_the_last_queued_step_failed(self, realm, monkeypatch):
        realm.xnat.faults.add("GET", "/xapi/users$", 500)
        failed = self.fail_once(
            realm,
            monkeypatch,
            lambda w: w.full_read is not None and w.full_read.failed,
        )
        realm.settle()
        assert failed and realm.metric("step_errors_total") == 1
        run_for(realm, realm.tuning.list_retry)
        assert realm.worker.copy.full_read_done


def test_outcome_unknown_counted_from_zero(realm):
    realm.worker.step()
    for action in ("grant", "remove"):
        assert (
            realm.metric(
                "change_failures_total",
                action=action,
                role="Administrator",
                reason="outcome_unknown",
            )
            == 0
        )


class TestReportedStates:
    PLUGIN = mapping("/plugin-users", "PluginRole")

    def test_pending_user_logged_again_when_the_role_returns(self, realm, caplog):
        realm.mappings = (ADMIN, self.PLUGIN)
        realm.kc.add_group(self.PLUGIN.group)
        realm.kc.add_user("dan", SCOUT_USER, self.PLUGIN.group)
        started(realm)
        assert len(events(caplog, "pending_user")) == 1
        realm.xnat.defined = {"Administrator", "non_expiring"}
        realm.tick(realm.tuning.daily_refresh_interval)
        realm.tick()
        assert "reason=role_undefined" in events(caplog, "mapping_skipped")[0]
        assert not [k for k in realm.worker.states.current if k[0] == "pending"]
        realm.xnat.defined = {"Administrator", "non_expiring", "PluginRole"}
        realm.tick(realm.tuning.daily_refresh_interval)
        realm.tick()
        assert len(events(caplog, "pending_user")) == 2
        assert (
            realm.metric("pending_users", role="PluginRole", reason="no_account") == 1
        )

    def test_approval_group_unavailable_shows_its_status(self, realm, caplog):
        realm.mappings = (ADMIN, FORMS)
        realm.kc.add_group(FORMS.group)
        started(realm)
        group = realm.kc.groups[SCOUT_USER]
        realm.kc.faults.add("GET", f"/groups/{group}/members", 503, times=10**6)
        realm.tick()
        [line] = events(caplog, "mapping_skipped")
        assert f"role={FORMS.role}" in line
        assert "reason=approval_group_unavailable status=503" in line

    def test_missing_group_shows_no_approval_group_status(self, realm, caplog):
        realm.mappings = (ADMIN, mapping("/nope", "Privileged"))
        group = realm.kc.groups[SCOUT_USER]
        realm.kc.faults.add("GET", f"/groups/{group}/members", 500, times=10**6)
        started(realm)
        [line] = [m for m in events(caplog, "mapping_skipped") if "group_missing" in m]
        assert line.endswith("reason=group_missing status=0")

    def test_failed_group_read_shows_its_own_status(self, realm, caplog):
        realm.mappings = (ADMIN, FORMS)
        realm.kc.add_group(FORMS.group)
        started(realm)
        group = realm.kc.groups[FORMS.group]
        realm.kc.faults.add("GET", f"/groups/{group}/members", 502)
        realm.tick()
        [line] = events(caplog, "mapping_skipped")
        assert line.endswith("reason=group_read_failed status=502")


def test_change_lines_carry_no_secret(realm, caplog):
    started(realm)
    realm.kc.leave("ann", SCOUT_ADMIN)
    realm.tick()
    text = "\n".join(caplog.messages)
    for secret in ("xnat-secret", "kc-secret", "JSESSIONID", "example.org", "Bearer"):
        assert secret not in text


def test_run_forever_stops_when_sleep_is_interrupted(realm):
    realm.clock.sleep = lambda seconds: (shutdown.requested.set(), False)[1]
    realm.worker.run_forever()
    assert realm.worker.ready


def test_run_forever_loops_until_requested(realm, monkeypatch):
    worker = realm.worker
    steps = []
    step = worker.step

    def counted():
        steps.append(1)
        return step()

    def sleep(seconds):
        if len(steps) == 3:
            shutdown.requested.set()
        return True

    monkeypatch.setattr(worker, "step", counted)
    realm.clock.sleep = sleep
    worker.run_forever()
    assert len(steps) == 3


def test_run_forever_exits_when_already_requested(realm):
    shutdown.requested.set()
    realm.worker.run_forever()
    assert not realm.worker.ready


def test_own_login_constant():
    assert OWN == "xnat-role-reconciler"


class TestBackgroundShare:
    """While holder reads outlast the Keycloak check, background work takes a
    quarter of XNAT time."""

    @pytest.fixture
    def three(self, realm):
        realm.mappings = (ADMIN, FORMS, PRIV)
        for group in (FORMS.group, PRIV.group):
            realm.kc.add_group(group)
        return realm

    def local_holders(self, world, count):
        for i in range(count):
            world.xnat.add(f"l{i:03}", "Administrator")

    def timed(self, world, monkeypatch):
        """Record (background, contended, seconds) for every item run."""
        worker, runs = world.worker, []
        run = worker._run

        def timed_run(item):
            contended, started = worker._contended(), world.clock.now()
            run(item)
            background = not isinstance(item, Item) or item.order is Order.PENDING
            runs.append((background, contended, world.clock.now() - started))

        monkeypatch.setattr(worker, "_run", timed_run)
        return runs

    @pytest.mark.parametrize("dry_mapping", [False, True], ids=["live", "dry"])
    @pytest.mark.parametrize("check_seconds", [0, 25])
    @pytest.mark.parametrize("holder_seconds", [21, 25, 61, 70])
    def test_background_work_runs_while_holder_reads_outlast_the_check(
        self, three, monkeypatch, holder_seconds, check_seconds, dry_mapping
    ):
        if dry_mapping:
            three.mappings = (ADMIN, FORMS, replace(PRIV, dry_run=True))
        three.kc.add_user("bob", SCOUT_ADMIN)
        three.kc.add_user("lin", SCOUT_USER)
        three.kc.add_user("neo", SCOUT_USER, SCOUT_ADMIN)
        three.xnat.add("loc", "Administrator")
        slow(three, monkeypatch, holder_seconds, check_seconds)
        worker, end = three.worker, three.clock.now() + 4 * 3600
        while not worker.copy.full_read_done and three.clock.now() < end:
            three.clock.advance(worker.step())
        assert worker.copy.full_read_done
        three.xnat.add("neo_x", user="neo")
        three.xnat.accounts["loc"].links.append(("openid", "keycloak", "lin"))
        three.kc.leave("ann", SCOUT_ADMIN)
        run_for(three, end - three.clock.now())
        assert "Administrator" in three.xnat.roles_of("bob_x")
        assert "Administrator" in three.xnat.roles_of("neo_x")
        assert "Administrator" not in three.xnat.roles_of("loc")
        assert "Administrator" not in three.xnat.roles_of("ann_x")

    def test_background_work_takes_at_most_a_quarter(self, three, monkeypatch):
        for i in range(300):
            three.xnat.add(f"a{i:03}", user=f"u{i:03}")
        self.local_holders(three, 100)
        client = three.worker.xnat
        links = client.auth_links

        def slow_links(login):
            if login == "l000":
                three.clock.advance(30)
            return links(login)

        monkeypatch.setattr(client, "auth_links", slow_links)
        slow(three, monkeypatch, holders=25)
        runs = self.timed(three, monkeypatch)
        run_for(three, 3600)
        contended = [(bg, s) for bg, c, s in runs if c]
        background = sum(s for bg, s in contended if bg)
        check = sum(s for bg, s in contended if not bg)
        longest = max(s for bg, s in contended if bg)
        assert longest >= 30
        assert background > 0
        share = three.tuning.background_share
        ratio = share / (1 - share)
        assert background <= check * ratio + longest
        long_items = [i for i, (bg, s) in enumerate(contended) if bg and s >= 30]
        assert long_items
        for i in long_items:
            later = [j for j in range(i + 1, len(contended)) if contended[j][0]]
            if later:
                between = sum(s for _, s in contended[i + 1 : later[0]])
                assert between >= (30 - 25 * ratio) / ratio

    def test_dry_run_settings_read_goes_before_background_work(
        self, three, monkeypatch
    ):
        three.dry_run = True
        self.local_holders(three, 100)
        three.kc.add_user("zed", SCOUT_USER, SCOUT_ADMIN)
        three.xnat.add("zed_x", "Administrator", user="zed")
        run_for(three, 1800)
        three.kc.leave("zed", SCOUT_ADMIN)
        slow(three, monkeypatch, holders=21)
        worker = three.worker
        run_for(three, 300)
        end = three.clock.now() + 3600
        while three.clock.now() < end:
            checked = worker.next_check
            sent = len(three.xnat.log)
            three.clock.advance(worker.step())
            if worker.check_started >= checked and len(three.xnat.log) > sent:
                assert three.xnat.log[sent][1].startswith("/xapi/siteConfig/")
            assert len(worker.plans[ADMIN.role].removals) == 1

    def test_malformed_holder_is_marked_unreadable_without_a_request(
        self, realm, caplog
    ):
        realm.mappings = (ADMIN, FORMS)
        realm.kc.add_group(FORMS.group)
        started(realm)
        realm.xnat.add("9bad", "Administrator")
        realm.xnat.faults.add(
            "GET", f"/xapi/users/roles/{FORMS.role}$", httpx.ReadTimeout("slow")
        )
        realm.tick()
        worker = realm.worker
        assert "9bad" in worker.copy.unreadable
        assert realm.xnat.reads("authDetails/9bad") == 0
        assert worker.streak["xnat"] == 1
        assert events(caplog, "account_unreadable")

    def test_xnat_wait_clears_the_credit(self, three, monkeypatch):
        self.local_holders(three, 300)
        run_for(three, 1800)
        worker = three.worker

        def timeout(role):
            three.clock.advance(30)
            raise Unavailable("xnat", "holders", 0)

        monkeypatch.setattr(worker.xnat, "holders", timeout)
        sent, waits = None, 0
        end = three.clock.now() + 3600
        while three.clock.now() < end:
            three.clock.advance(worker.step())
            if worker.waits["xnat"].active(three.clock.now()):
                waits += 1
                sent = len(three.xnat.log) if sent is None else sent
                assert worker.background_credit == 0
        assert waits
        assert not any("authDetails/l" in p for _, p in three.xnat.log[sent:])
        assert three.metric("read_failures_total", call="holders") > 0

    def test_holder_timeouts_start_the_back_off_while_background_work_is_due(
        self, three, monkeypatch
    ):
        for i in range(300):
            three.xnat.add(f"a{i:03}")
        run_for(three, 1800)
        worker = three.worker
        worker.next_refresh = three.clock.now()
        while worker.full_read is None or (
            worker.full_read.current(three.clock.now()).kind is not StepKind.LINKS
        ):
            three.clock.advance(worker.step())
        links = worker.xnat.auth_links

        def slow_links(login):
            three.clock.advance(1)
            return links(login)

        def timeout(role):
            three.clock.advance(30)
            raise Unavailable("xnat", "holders", 0)

        monkeypatch.setattr(worker.xnat, "auth_links", slow_links)
        monkeypatch.setattr(worker.xnat, "holders", timeout)
        while worker.full_read is not None:
            three.clock.advance(worker.step())
            if worker.waits["xnat"].active(three.clock.now()):
                break
        assert worker.full_read is not None
        assert worker.waits["xnat"].active(three.clock.now())

    def test_daily_refresh_starts_and_completes_while_check_work_is_queued(
        self, three, monkeypatch
    ):
        self.local_holders(three, 50)
        run_for(three, 1800)
        worker = three.worker
        slow(three, monkeypatch, holders=25)
        worker.next_refresh = three.clock.now() + 10
        for _ in range(1000):
            queued_check = any(i.order is not Order.PENDING for i in worker.queue)
            three.clock.advance(worker.step())
            if worker.full_read is not None:
                break
        assert worker.full_read is not None
        assert queued_check
        run_for(three, 3600)
        assert worker.full_read is None
        assert FullReadKind.DAILY_REFRESH in worker.full_read_complete

    def test_holder_read_made_by_the_fill_plans_without_a_request(self, realm):
        started(realm)
        realm.kc.add_user("zed", SCOUT_USER)
        realm.xnat.add("hx", "Administrator", user="zed")
        worker = realm.worker
        worker.copy.set_holders(ADMIN.role, worker.copy.holders[ADMIN.role] | {"hx"})
        worker.copy.set_links("hx", frozenset({"zed"}))
        worker.queue.append(Item(Order.REMOVAL_WORK, ("links", "hx"), login="hx"))
        worker.streak["xnat"] = 2
        sent = len(realm.xnat.log)
        worker.step()
        assert realm.xnat.log[sent:] == []
        assert worker.streak["xnat"] == 2
        assert ("change", "hx", ADMIN.role) in [i.key for i in worker.queue]
        realm.settle()
        assert "Administrator" not in realm.xnat.roles_of("hx")


# --- account sync (ADR 0049) ----------------------------------------------------

LIVE, DRY, OFF = AccountSyncMode.LIVE, AccountSyncMode.DRY_RUN, AccountSyncMode.OFF
ANN = Person("ann")
NEW_ANN = Person("ann", account=None)
POST = "POST /xapi/users"
SETTLE = World.settle
TICK = World.tick
QUARTER = 900.0
DAY = 86400.0


def put(login: str, name: str, flag: bool) -> str:
    return f"PUT /xapi/users/{login}/{name}/{str(flag).lower()}"


def leave(user, *groups):
    def step(w):
        for group in groups or (SCOUT_USER, SCOUT_ADMIN):
            w.kc.leave(user, group)

    return step


def join(user, *groups):
    return lambda w: w.kc.add_user(user, *(groups or (SCOUT_USER,)))


def kc_disable(user):
    return lambda w: w.kc.add_user(user, enabled=False)


def kc_delete(user):
    return lambda w: w.kc.delete_user(user)


def recreate(user, *groups):
    """A new Keycloak user takes the username a second later."""

    def step(w):
        w.kc.delete_user(user)
        w.later()
        w.kc.add_user(user, *(groups or (SCOUT_USER,)))

    return step


def by_hand(login, name, flag):
    """An XNAT site administrator's PUT, not sent by the reconciler."""
    value = "true" if flag else "false"
    return lambda w: w.xnat._put_flag(login, name, value)


def wait(seconds):
    return lambda w: w.tick(seconds)


def before(method, pattern, action, fake="xnat"):
    """Another writer's `action` (a step), once, before the matching request."""
    return lambda w: getattr(w, fake).before(method, pattern, lambda: action(w))


def unlinked(login):
    """An account saved without any auth row, as a sign-in in progress does."""

    def step(w):
        w.xnat.add(login).local_row = False

    return step


def link(login, user):
    return lambda w: w.xnat.accounts[login].links.append(("openid", "keycloak", user))


def fault(method, pattern, answer, times=1, fake="xnat"):
    return lambda w: getattr(w, fake).faults.add(method, pattern, answer, times)


def kc_first_name(user, name):
    return lambda w: setattr(w.kc.users[user], "first_name", name)


def xnat_backoff(seconds):
    return lambda w: setattr(w.worker.waits["xnat"], "until", w.clock.now() + seconds)


def so_far(*writes, blocked=None):
    """The XNAT writes and the blocks at this point of the run."""

    def step(w):
        assert (account_writes(w), blocks(w)) == (list(writes), blocked or {})

    return step


def xnat_silent(*steps):
    """`steps` send no XNAT request."""

    def step(w):
        mark = len(w.xnat.log)
        w.play(*steps)
        assert w.xnat.log[mark:] == []

    return step


def xnat_credential_refused(w):
    w.xnat.expire_sessions()
    w.xnat.password = "changed"


def xnat_password_changed(w):
    (w.tmp / "xnat-password").write_text("changed")


def no_requests_about(login):
    """The next check sends no XNAT request about `login`."""

    def step(w):
        mark = len(w.xnat.log)
        w.tick()
        assert [p for _, p in w.xnat.log[mark:] if f"/{login}/" in p] == []

    return step


def account_writes(world) -> list[str]:
    return [f"{m} {p}" for m, p in world.xnat.writes()]


def blocks(world) -> dict[tuple[str, str], str]:
    return {k: b.reason.value for k, b in world.worker.blocked.items()}


@pytest.fixture
def live(world):
    world.mode = LIVE
    return world


def play_case(world, people, steps):
    world.mode = LIVE
    world.people(*people)
    world.play(*steps)
    return account_writes(world), blocks(world)


SCENARIOS = [
    pytest.param(
        [], [SETTLE, join("ann"), TICK], [POST], {}, id="approved-user-gets-account"
    ),
    pytest.param(
        [Person("ann", account=None), Person("bob", account=None)],
        [SETTLE],
        [POST, POST],
        {},
        id="existing-users-at-switch-on",
    ),
    pytest.param(
        [Person("old", groups=())],
        [SETTLE],
        [put("old", "enabled", False)],
        {},
        id="former-users-at-switch-on",
    ),
    pytest.param(
        [ANN],
        [SETTLE, leave("ann"), TICK],
        [put("ann", "enabled", False)],
        {},
        id="offboarded-leave",
    ),
    pytest.param(
        [ANN],
        [SETTLE, kc_disable("ann"), TICK],
        [put("ann", "enabled", False)],
        {},
        id="offboarded-disabled",
    ),
    pytest.param(
        [ANN],
        [SETTLE, kc_delete("ann"), TICK],
        [put("ann", "enabled", False)],
        {},
        id="offboarded-deleted",
    ),
    pytest.param(
        [ANN],
        [SETTLE, leave("ann"), TICK, join("ann"), TICK],
        [put("ann", "enabled", False), put("ann", "enabled", True)],
        {},
        id="reapproved",
    ),
    pytest.param(
        [ANN],
        [SETTLE, leave("ann"), before("GET", "authDetails/ann/$", join("ann")), TICK],
        [],
        {},
        id="approved-again-before-disable",
    ),
    pytest.param(
        [],
        [SETTLE, join("ann"), before("POST", "/xapi/users$", leave("ann")), TICK, TICK],
        [POST, put("ann", "enabled", False)],
        {},
        id="removed-after-live-read",
    ),
    pytest.param(
        [ANN, Person("bob")],
        [SETTLE, leave("ann"), leave("bob"), TICK, join("ann"), join("bob"), TICK],
        [
            put("ann", "enabled", False),
            put("bob", "enabled", False),
            put("ann", "enabled", True),
            put("bob", "enabled", True),
        ],
        {},
        id="wrong-list",
    ),
    pytest.param(
        [ANN],
        [SETTLE, *[leave("ann"), TICK, join("ann"), TICK] * 2],
        [put("ann", "enabled", False), put("ann", "enabled", True)] * 2,
        {},
        id="alternating-list",
    ),
    pytest.param(
        [ANN, Person("old", groups=())],
        [
            SETTLE,
            by_hand("ann", "enabled", False),
            by_hand("old", "enabled", True),
            TICK,
            wait(QUARTER),
        ],
        [
            put("old", "enabled", False),
            put("old", "enabled", False),
            put("ann", "enabled", True),
        ],
        {},
        id="hand-changes",
    ),
    pytest.param(
        [Person("ann", login="ann_old")],
        [
            fault("GET", "authDetails/ann_old/$", 400),
            lambda w: setattr(w.xnat, "fail_link_save", True),
            SETTLE,
            TICK,
        ],
        [POST],
        {("ann", "ann"): "login_taken"},
        id="second-account-blocked",
    ),
    pytest.param(
        [],
        [
            SETTLE,
            join("ann"),
            before("POST", "/xapi/users$", unlinked("ann")),
            TICK,
            link("ann", "ann"),
            TICK,
        ],
        [POST],
        {},
        id="409-no-row-then-link",
    ),
    pytest.param(
        [ANN],
        [SETTLE, leave("ann"), TICK, recreate("ann"), TICK],
        [put("ann", "enabled", False), put("ann", "enabled", True)],
        {},
        id="recreated-user-enabled-again",
    ),
    pytest.param(
        [Person("ann", account=None), Person("bob")],
        [
            fault("GET", "authDetails/bob/$", 500, times=2),
            SETTLE,
            so_far(),
            TICK,
            TICK,
            TICK,
        ],
        [POST],
        {},
        id="create-waits-for-a-failed-link-read",
    ),
    pytest.param(
        [Person("ann", account=None), Person("bob")],
        [fault("GET", "authDetails/bob/$", 500, times=20), SETTLE, TICK, TICK],
        [],
        {},
        id="no-create-while-a-link-read-keeps-failing",
    ),
    pytest.param(
        [NEW_ANN, Person("zed", account=None)],
        [before("GET", "authDetails/ann/$", unlinked("ann")), SETTLE],
        [POST],
        {("ann", "ann"): "login_taken"},
        id="account-without-link-does-not-hold-creates",
    ),
    pytest.param(
        [Person("ann", groups=(SCOUT_USER, SCOUT_ADMIN))],
        [
            lambda w: w.xnat.accounts["ann"].old_roles.add("Administrator"),
            SETTLE,
            fault("DELETE", "/ann/roles/Administrator$", 500),
            kc_delete("ann"),
            TICK,
            World.later,
            join("ann"),
            TICK,
            wait(QUARTER),
        ],
        [
            "DELETE /xapi/users/ann/roles/Administrator",
            put("ann", "enabled", False),
            "DELETE /xapi/users/ann/roles/Administrator",
            put("ann", "enabled", True),
        ],
        {},
        id="late-old-role-removal",
    ),
    pytest.param(
        [Person("ann", account=None)],
        [kc_first_name("ann", "A<b"), SETTLE, TICK, wait(DAY), TICK],
        [POST, POST],
        {("ann", "ann"): "create_rejected"},
        id="retried-at-daily-refresh",
    ),
    pytest.param(
        [],
        [
            SETTLE,
            join("ann", SCOUT_USER, SCOUT_ADMIN),
            TICK,
            so_far(POST),
            TICK,
        ],
        [POST, "PUT /xapi/users/ann/roles/Administrator"],
        {},
        id="grant-a-check-after-the-create",
    ),
    pytest.param(
        [ANN],
        [SETTLE, leave("ann"), xnat_backoff(300), xnat_silent(TICK, TICK), wait(300)],
        [put("ann", "enabled", False)],
        {},
        id="xnat-backoff-holds-account-items",
    ),
    pytest.param(
        [ANN],
        [
            SETTLE,
            leave("ann"),
            xnat_credential_refused,
            TICK,
            xnat_silent(TICK, TICK),
            xnat_password_changed,
            TICK,
        ],
        [put("ann", "enabled", False)],
        {},
        id="refused-credential-holds-account-items",
    ),
]


@pytest.mark.parametrize(("people", "steps", "writes", "blocked"), SCENARIOS)
def test_scenario(world, people, steps, writes, blocked):
    """Account sync writes only create calls, enabled and verified flags."""
    assert play_case(world, people, steps) == (writes, blocked)


RACES = [
    pytest.param(
        [],
        [
            SETTLE,
            join("ann"),
            before("POST", "/xapi/users$", lambda w: w.xnat.add("ann", user="ann")),
            TICK,
            TICK,
        ],
        [POST],
        {},
        id="sign-in-before-create",
    ),
    pytest.param(
        [],
        [
            SETTLE,
            join("a@b"),
            lambda w: setattr(w.kc.users["a@b"], "email", "ab@example.org"),
            before("POST", "/xapi/users$", lambda w: w.xnat.add("a_b", user="a_b")),
            TICK,
            TICK,
        ],
        [POST],
        {("a@b", "a_b"): "login_taken"},
        id="other-user-same-login",
    ),
    pytest.param(
        [ANN],
        [
            SETTLE,
            leave("ann"),
            before("PUT", "/ann/enabled/false$", join("ann")),
            TICK,
            TICK,
        ],
        [put("ann", "enabled", False), put("ann", "enabled", True)],
        {},
        id="reapproved-after-live-read",
    ),
    pytest.param(
        [Person("ann", account="disabled")],
        [before("PUT", "/ann/enabled/true$", leave("ann")), SETTLE, TICK],
        [put("ann", "enabled", True), put("ann", "enabled", False)],
        {},
        id="offboarded-after-live-read",
    ),
    pytest.param(
        [ANN],
        [
            SETTLE,
            leave("ann"),
            TICK,
            before("GET", "/xapi/users/profiles$", by_hand("ann", "enabled", True)),
            wait(QUARTER),
        ],
        [put("ann", "enabled", False), put("ann", "enabled", False)],
        {},
        id="hand-enable-before-disable",
    ),
    pytest.param(
        [Person("ann", account="disabled")],
        [
            before(
                "PUT",
                "/ann/enabled/true$",
                before("GET", "/xapi/users/ann/$", by_hand("ann", "enabled", False)),
            ),
            SETTLE,
            TICK,
        ],
        [put("ann", "enabled", True), put("ann", "enabled", True)],
        {},
        id="hand-disable-after-enable",
    ),
    pytest.param(
        [Person(u) for u in "abcd"],
        [
            SETTLE,
            before("GET", r"/members\?.*first=2", leave("a"), fake="kc"),
            TICK,
            no_requests_about("c"),
        ],
        [put("a", "enabled", False)],
        {},
        id="membership-change-within-check",
    ),
]


@pytest.mark.parametrize(("people", "steps", "writes", "blocked"), RACES)
def test_race_with_other_writer(world, people, steps, writes, blocked):
    world.tuning = replace(world.tuning, member_page_size=2)
    assert play_case(world, people, steps) == (writes, blocked)
    assert world.worker.account_failures == {}


def test_two_workers_overlap(live):
    """Two reconcilers share both services; the second one's create call lands
    first, and the first one's 409 finds the user's own link: one account."""
    first = live.worker
    live.settle()
    second = live.new_worker()
    live.step_until(lambda wait: wait != 0, worker=second)

    def second_runs_its_create():
        for _ in range(50):
            if second.step() > 0:
                return

    live.kc.add_user("ann", SCOUT_USER)
    live.xnat.before("POST", "/xapi/users$", second_runs_its_create)
    live.tick()
    assert (
        account_writes(live),
        live.xnat.accounts["ann"].links,
        first.account_failures,
        first.blocked,
        second.blocked,
    ) == ([POST, POST], [("openid", "keycloak", "ann")], {}, {}, {})


def ann_administrator(w):
    w.kc.add_user("ann", SCOUT_ADMIN)
    w.xnat.accounts["ann"].roles.add("Administrator")


def scout_user_unreadable(w):
    w.kc.faults.add("GET", f"/groups/{w.kc.groups[SCOUT_USER]}/members$", 500)


def check_only(w):
    """The next Keycloak check, without the items it queues."""
    w.clock.advance(w.tuning.check_interval)
    w.worker.step()


OFFBOARDED_ANN = [SETTLE, leave("ann")]


@pytest.mark.parametrize(
    "steps",
    [
        pytest.param(
            [*OFFBOARDED_ANN, lambda w: w.kc.drop_group(SCOUT_USER), TICK, TICK],
            id="scout-user-missing",
        ),
        pytest.param(
            [
                *OFFBOARDED_ANN,
                fault("GET", "/groups$", 503, times=20, fake="kc"),
                TICK,
                TICK,
                TICK,
                TICK,
            ],
            id="keycloak-backoff",
        ),
        pytest.param(
            [fault("GET", "/xapi/users$", 500, times=50), leave("ann"), SETTLE, TICK],
            id="start-up-fill-unfinished",
        ),
        pytest.param(
            [
                *OFFBOARDED_ANN,
                fault("GET", "/siteConfig/primaryAdminUsername$", 500, times=50),
                TICK,
                TICK,
            ],
            id="protected-settings-unreadable",
        ),
        pytest.param(
            [
                SETTLE,
                fault("GET", "/xapi/users/profiles$", 500, times=50),
                wait(QUARTER),
                leave("ann"),
                TICK,
            ],
            id="flags-unknown",
        ),
        pytest.param(
            [
                ann_administrator,
                SETTLE,
                leave("ann"),
                check_only,
                scout_user_unreadable,
                check_only,
                SETTLE,
            ],
            id="queued-items-of-the-last-check",
        ),
    ],
)
def test_waits_until_inputs_known(world, steps):
    """Account sync changes nothing while an input is unknown, also when the
    last check's removals keep its queue; the offboarded user's account stays
    enabled."""
    writes, blocked = play_case(world, [ANN], steps)
    assert ([w for w in writes if "/roles/" not in w], blocked) == ([], {})


def test_queue_order(world):
    """Removals, disables, grants, enables, then create calls."""
    people = [
        Person("rem", groups=(SCOUT_USER, SCOUT_ADMIN)),
        Person("dis"),
        Person("gra"),
        Person("ena", groups=(), account="disabled"),
    ]
    play_case(world, people, [SETTLE, TICK])
    world.xnat.log.clear()
    play_case(
        world,
        [],
        [
            leave("rem", SCOUT_ADMIN),
            leave("dis"),
            join("gra", SCOUT_ADMIN),
            join("ena"),
            join("new"),
            TICK,
        ],
    )
    assert account_writes(world) == [
        "DELETE /xapi/users/rem/roles/Administrator",
        put("dis", "enabled", False),
        "PUT /xapi/users/gra/roles/Administrator",
        put("ena", "enabled", True),
        POST,
    ]


def test_queue_removal_before_disables(world):
    """A removal of a later check goes before the disables still queued."""
    people = [Person(u) for u in ("d1", "d2", "d3")]
    play_case(
        world,
        [*people, Person("adm", groups=(SCOUT_USER, SCOUT_ADMIN))],
        [SETTLE, TICK],
    )
    world.xnat.log.clear()
    world.play(leave("d1"), leave("d2"), leave("d3"))
    world.clock.advance(world.tuning.check_interval)
    world.step_until(lambda _: bool(world.xnat.writes()))
    world.play(leave("adm", SCOUT_ADMIN), TICK)
    assert account_writes(world) == [
        put("d1", "enabled", False),
        "DELETE /xapi/users/adm/roles/Administrator",
        put("d2", "enabled", False),
        put("d3", "enabled", False),
    ]


ADMIN_ANN = Person("ann", groups=(SCOUT_USER, SCOUT_ADMIN), account="disabled")
GRANT_ANN = "PUT /xapi/users/ann/roles/Administrator"


@pytest.mark.parametrize(
    ("mode", "people", "steps", "writes"),
    [
        pytest.param(
            LIVE,
            [ADMIN_ANN],
            [fault("PUT", "/enabled/true$", 500, times=50), SETTLE, TICK],
            [put("ann", "enabled", True)] * 2,
            id="disabled",
        ),
        pytest.param(
            LIVE,
            [Person("current", groups=(SCOUT_USER, SCOUT_ADMIN))],
            [SETTLE, TICK],
            [],
            id="fixed-path-enabled",
        ),
        pytest.param(
            LIVE,
            [ADMIN_ANN],
            [SETTLE, TICK],
            [put("ann", "enabled", True), GRANT_ANN],
            id="granted-a-check-after-the-enable",
        ),
        pytest.param(
            LIVE,
            [Person("ann", groups=(SCOUT_USER, SCOUT_ADMIN))],
            [
                fault("GET", "/xapi/users/profiles$", 500, times=50),
                SETTLE,
                TICK,
            ],
            [GRANT_ANN],
            id="unknown-flags-granted-after-live-read",
        ),
        pytest.param(
            LIVE,
            [ANN],
            [SETTLE, by_hand("ann", "enabled", False), join("ann", SCOUT_ADMIN), TICK],
            [],
            id="stale-flags-dropped-at-live-read",
        ),
        pytest.param(
            DRY,
            [ADMIN_ANN],
            [SETTLE, TICK],
            [GRANT_ANN],
            id="dry-run-grants-as-before",
        ),
    ],
)
def test_live_grants(world, mode, people, steps, writes):
    world.mode = mode
    world.people(*people)
    world.play(*steps)
    assert account_writes(world) == writes


def settings_reads(world) -> int:
    return sum(1 for _, p in world.xnat.log if p.startswith("/xapi/siteConfig/primary"))


SETTINGS_FAIL = fault("GET", "/siteConfig/primaryAdminUsername$", 500, times=50)


@pytest.mark.parametrize(
    ("mode", "steps", "expected"),
    [
        pytest.param(DRY, [TICK, TICK], (2, []), id="dry-run-every-check"),
        pytest.param(LIVE, [TICK, TICK], (0, []), id="live-only-while-unknown"),
        pytest.param(
            LIVE,
            [lambda w: setattr(w.worker.copy, "protected_settings", None), TICK, TICK],
            (1, []),
            id="live-unknown-read-once",
        ),
        pytest.param(
            LIVE,
            [
                leave("ann"),
                lambda w: w.xnat.settings.update(primaryAdminUsername="ann"),
                TICK,
            ],
            (1, []),
            id="live-changed-settings-replan",
        ),
        pytest.param(
            LIVE,
            [leave("ann"), TICK],
            (1, [put("ann", "enabled", False)]),
            id="live-item-reads-once",
        ),
    ],
)
def test_protected_settings_read(world, mode, steps, expected):
    world.mode = mode
    world.people(ANN)
    world.play(SETTLE)
    world.xnat.log.clear()
    world.play(*steps)
    assert (settings_reads(world), account_writes(world)) == expected


def test_protected_settings_failure_drops_account_items(live, caplog):
    """Each distinct action counts once; `dropped` counts every item."""
    live.people(ANN, Person("bob"))
    live.play(SETTLE, leave("ann"), leave("bob"), join("new"), SETTINGS_FAIL, TICK)
    assert (
        account_writes(live),
        live.samples("account_change_failures_total"),
        events(caplog, "protected_settings_unreadable"),
    ) == (
        [],
        {
            f"action={a},reason={r}": float(
                r == "protected_unreadable" and a in ("create", "disable")
            )
            for a in ("create", "disable", "enable")
            for r in (
                "not_confirmed",
                "confirm_read_failed",
                "xnat_refused",
                "keycloak_failed",
                "bad_response",
                "protected_unreadable",
                "outcome_unknown",
            )
        },
        [
            "event=protected_settings_unreadable setting=primaryAdminUsername "
            "reason=refused status=500 dropped=3"
        ],
    )


def profiles_raise(exc):
    def raise_(*_):
        raise exc

    return lambda w: setattr(w.worker.executor, "profiles", raise_)


def profiles_reads(world) -> int:
    return world.xnat.log.count(("GET", "/xapi/users/profiles"))


def profiles_failures(world) -> float | None:
    return world.metric("read_failures_total", call="profiles")


@pytest.mark.parametrize(
    ("mode", "steps", "expected"),
    [
        pytest.param(
            LIVE,
            [
                lambda w: w.xnat.add("newbie", user="nb"),
                wait(QUARTER),
                TICK,
            ],
            (1, True, 0.0, {"newbie": frozenset({"nb"})}),
            id="success-reads-the-links-of-new-logins",
        ),
        pytest.param(
            LIVE,
            [fault("GET", "/xapi/users/profiles$", 500), wait(QUARTER), TICK],
            (2, True, 1.0, {}),
            id="refused-retried-after-a-check-interval",
        ),
        pytest.param(
            LIVE,
            [fault("GET", "/xapi/users/profiles$", 200), wait(QUARTER)],
            (1, False, 1.0, {}),
            id="bad-response-leaves-flags-unknown",
        ),
        pytest.param(
            LIVE,
            [fault("GET", "/xapi/users/profiles$", 503), wait(QUARTER)],
            (1, False, 1.0, {}),
            id="unavailable-leaves-flags-unknown",
        ),
        pytest.param(
            LIVE,
            [profiles_raise(SigninRejected("xnat", "profiles", 401)), wait(QUARTER)],
            (0, False, 0.0, {}),
            id="signin-rejected-leaves-flags-unknown",
        ),
        pytest.param(DRY, [wait(QUARTER)], (1, True, 0.0, {}), id="dry-run-reads"),
        pytest.param(OFF, [wait(QUARTER)], (0, False, None, {}), id="off-never-reads"),
    ],
)
def test_profiles_read(world, mode, steps, expected):
    """After the start-up fill's read, the next ones every 15 minutes."""
    world.mode = mode
    world.people(ANN)
    world.play(SETTLE)
    world.xnat.log.clear()
    world.play(*steps)
    copy = world.worker.copy
    new_links = {k: v for k, v in copy.links.items() if k == "newbie"}
    assert (
        profiles_reads(world),
        copy.flags_read,
        profiles_failures(world),
        new_links,
    ) == expected


def test_profiles_read_waits_for_the_start_up_fill(live):
    live.people(ANN)
    live.play(fault("GET", "/xapi/users$", 500, times=50), SETTLE, wait(QUARTER))
    assert profiles_reads(live) == 0


def test_profiles_read_during_a_failed_check_plans_nothing(live):
    """A read whose check did not complete waits for the next check's plan."""
    live.people(ANN)
    live.play(
        SETTLE,
        leave("ann"),
        fault("GET", "/groups$", 500, fake="kc"),
        wait(QUARTER),
    )
    writes = account_writes(live)
    live.tick()
    assert (writes, account_writes(live)) == ([], [put("ann", "enabled", False)])


def test_profiles_read_failure_logged(live, caplog):
    live.people(ANN)
    live.play(SETTLE, fault("GET", "/xapi/users/profiles$", 500), wait(QUARTER))
    assert events(caplog, "profiles_read_failed") == [
        "event=profiles_read_failed status=500"
    ]


def test_repeated_profiles_read_failure_warns_once_per_status(live, caplog):
    caplog.set_level(logging.DEBUG, logger="xnat-role-reconciler")
    live.people(ANN)
    live.play(
        SETTLE,
        fault("GET", "/xapi/users/profiles$", 500, times=3),
        wait(QUARTER),
        TICK,
        TICK,
        fault("GET", "/xapi/users/profiles$", 503),
        TICK,
        TICK,
        fault("GET", "/xapi/users/profiles$", 503),
        wait(QUARTER),
    )
    assert levels(caplog, "profiles_read_failed") == [
        logging.WARNING,
        logging.DEBUG,
        logging.DEBUG,
        logging.WARNING,
        logging.WARNING,
    ]
    assert profiles_failures(live) == 5


def test_created_account_disabled_while_flags_read_fails(live):
    """The flags that a successful create call stores are used while the
    flags read keeps failing (ADR 0049)."""
    live.people(ANN)
    live.play(SETTLE, PROFILES_DOWN, wait(QUARTER), join("new"), TICK)
    assert account_writes(live) == [POST]
    live.play(leave("new"), TICK, TICK, TICK)
    assert account_writes(live) == [POST, put("new", "enabled", False)]


def test_reapproved_user_enabled_after_live_read_while_flags_read_fails(live):
    """The flags that a live read stores are used while the flags read keeps
    failing (ADR 0049)."""
    live.people(ANN)
    live.play(SETTLE, PROFILES_DOWN, wait(QUARTER), by_hand("ann", "enabled", False))
    assert live.worker.copy.flags_read is False
    stored = live.worker.executor._flags("ann")
    assert stored.enabled is False
    live.play(TICK, TICK, TICK)
    assert account_writes(live) == [put("ann", "enabled", True)]


PLANNED_ONCE = [
    "event=account_planned action=disable login=old keycloak_user=old dry_run=true",
    "event=account_planned action=create login=new keycloak_user=new dry_run=true",
]


PROFILES_FAIL = fault("GET", "/xapi/users/profiles$", 500)


@pytest.mark.parametrize(
    ("mode", "mappings", "steps", "writes", "planned"),
    [
        pytest.param(
            DRY,
            (ADMIN,),
            [SETTLE],
            [],
            PLANNED_ONCE,
            id="logs-plan-writes-nothing",
        ),
        pytest.param(
            DRY,
            (ADMIN,),
            [SETTLE, join("old", SCOUT_ADMIN), TICK],
            ["PUT /xapi/users/old/roles/Administrator"],
            PLANNED_ONCE,
            id="roles-still-change",
        ),
        pytest.param(
            DRY,
            (ADMIN,),
            [SETTLE, TICK, fault("GET", "/primaryAdminUsername$", 500), TICK, TICK],
            [],
            PLANNED_ONCE,
            id="failed-settings-read-keeps-plan",
        ),
        pytest.param(
            DRY,
            (ADMIN,),
            [SETTLE, xnat_backoff(90), TICK, TICK, TICK],
            [],
            PLANNED_ONCE,
            id="xnat-backoff-keeps-plan",
        ),
        pytest.param(
            DRY,
            (ADMIN,),
            [SETTLE, PROFILES_FAIL, wait(QUARTER), TICK, TICK],
            [],
            PLANNED_ONCE,
            id="profiles-read-failed-keeps-plan",
        ),
        pytest.param(
            DRY,
            (ADMIN,),
            [SETTLE, leave("new"), TICK, join("new"), TICK],
            [],
            [*PLANNED_ONCE, PLANNED_ONCE[1]],
            id="create-planned-again-logged-again",
        ),
        pytest.param(
            LIVE,
            (mapping(dry_run=True),),
            [SETTLE],
            [put("old", "enabled", False), POST],
            [],
            id="mapping-dry-run-ignored",
        ),
    ],
)
def test_dry_run(world, caplog, mode, mappings, steps, writes, planned):
    world.mode, world.mappings = mode, mappings
    world.people(Person("old", groups=()), Person("new", account=None))
    world.play(*steps)
    assert (account_writes(world), events(caplog, "account_planned")) == (
        writes,
        planned,
    )


PLANNED = {"action=create": 1.0, "action=disable": 1.0, "action=enable": 0.0}
PROFILES_DOWN = fault("GET", "/xapi/users/profiles$", 500, times=50)


@pytest.mark.parametrize(
    ("steps", "expected"),
    [
        pytest.param([SETTLE], PLANNED, id="complete-plan"),
        pytest.param([SETTINGS_FAIL, SETTLE], {}, id="none-before-first-settings-read"),
        pytest.param(
            [fault("GET", "/xapi/users$", 500, times=50), SETTLE, TICK],
            {},
            id="none-during-start-up-fill",
        ),
        pytest.param(
            [lambda w: w.kc.drop_group(SCOUT_USER), SETTLE, TICK],
            {},
            id="none-while-approval-group-unread",
        ),
        pytest.param([PROFILES_DOWN, SETTLE, TICK], {}, id="none-before-flags-read"),
        pytest.param(
            [SETTLE, PROFILES_DOWN, wait(QUARTER), TICK],
            {},
            id="none-once-flags-unknown",
        ),
        pytest.param(
            [SETTLE, PROFILES_DOWN, wait(QUARTER), TICK, wait(QUARTER), TICK],
            {},
            id="none-while-flags-stay-unknown",
        ),
        pytest.param(
            [SETTLE, PROFILES_FAIL, wait(QUARTER), TICK, TICK],
            PLANNED,
            id="back-after-flags-read-again",
        ),
        pytest.param(
            [SETTLE, fault("GET", "/primaryAdminUsername$", 500), TICK],
            PLANNED,
            id="kept-after-a-failed-settings-read",
        ),
    ],
)
def test_dry_run_planned_gauge(world, steps, expected):
    """The dry-run gauge has no sample until a plan is made with every input
    known, the account flags included, so a 0 is always a planned count."""
    world.mode = DRY
    world.people(Person("old", groups=()), Person("new", account=None))
    world.play(*steps)
    assert world.samples("planned_account_changes") == expected


def ignore_puts(ignored_name):
    """XNAT answers a PUT of the flag with success and changes nothing."""

    def step(w):
        put_flag = w.xnat._put_flag

        def ignored(login, name, flag):
            if name == ignored_name:
                return httpx.Response(200)
            return put_flag(login, name, flag)

        w.xnat._put_flag = ignored

    return step


def unverified(login):
    return lambda w: setattr(w.xnat.accounts[login], "verified", False)


def failures(world) -> dict[tuple[str, str], int]:
    return {(a.value, s): len(t) for (a, s), t in world.worker.account_failures.items()}


ENABLE_ANN = put("ann", "enabled", True)
DISABLED_ANN = Person("ann", account="disabled")
UNANSWERED = (
    ("502", 502),
    ("503", 503),
    ("504", 504),
    ("timeout", httpx.ReadTimeout("slow")),
    ("connect-error", httpx.ConnectError("refused")),
)


@pytest.mark.parametrize(
    ("people", "steps", "expected"),
    [
        pytest.param(
            [NEW_ANN],
            [fault("POST", "/xapi/users$", 500, times=5), SETTLE, TICK, TICK, TICK],
            ([POST] * 3, {("ann", "ann"): "repeated_failure"}, {}),
            id="create-three-failures",
        ),
        *(
            pytest.param(
                [NEW_ANN],
                [
                    fault("POST", "/xapi/users$", answer, times=3),
                    SETTLE,
                    TICK,
                    TICK,
                    TICK,
                ],
                ([POST] * 4, {}, {}),
                id=f"create-{name}-not-counted",
            )
            for name, answer in UNANSWERED
        ),
        pytest.param(
            [NEW_ANN],
            [
                fault("POST", "/xapi/users$", 500, times=3),
                SETTLE,
                TICK,
                lambda w: w.worker._link_read_failed("zed", 500),
                TICK,
                lambda w: w.worker.copy.set_links("zed", frozenset()),
                TICK,
            ],
            ([POST] * 3, {("ann", "ann"): "repeated_failure"}, {}),
            id="create-count-survives-a-held-check",
        ),
        pytest.param(
            [DISABLED_ANN],
            [fault("PUT", "/enabled/true$", 500, times=5), SETTLE, TICK, TICK, TICK],
            ([ENABLE_ANN] * 3, {("ann", "ann"): "repeated_failure"}, {}),
            id="enable-three-failures",
        ),
        pytest.param(
            [DISABLED_ANN],
            [ignore_puts("enabled"), SETTLE, TICK, TICK, TICK],
            ([ENABLE_ANN] * 3, {("ann", "ann"): "repeated_failure"}, {}),
            id="enable-three-not-confirmed",
        ),
        pytest.param(
            [Person("ann", account="unverified")],
            [ignore_puts("verified"), SETTLE, TICK, TICK],
            (
                [put("ann", "verified", True)] * 3,
                {("ann", "ann"): "repeated_failure"},
                {},
            ),
            id="verified-three-not-confirmed",
        ),
        pytest.param(
            [DISABLED_ANN],
            [fault("PUT", "/enabled/true$", 503, times=3), SETTLE, TICK, TICK, TICK],
            ([ENABLE_ANN] * 4, {}, {}),
            id="enable-unanswered-not-counted",
        ),
        pytest.param(
            [DISABLED_ANN],
            [unverified("ann"), fault("PUT", "/verified/true$", 503), SETTLE, TICK],
            (
                [
                    ENABLE_ANN,
                    put("ann", "verified", True),
                    put("ann", "verified", True),
                ],
                {},
                {},
            ),
            id="verify-unanswered-after-enable-not-counted",
        ),
        pytest.param(
            [DISABLED_ANN],
            [fault("GET", "/users$", 503, fake="kc"), SETTLE, TICK],
            ([ENABLE_ANN], {}, {}),
            id="keycloak-unavailable-at-live-read-not-counted",
        ),
        pytest.param(
            [Person("ann", groups=())],
            [fault("PUT", "/enabled/false$", 500, times=5), SETTLE, TICK, TICK, TICK],
            ([put("ann", "enabled", False)] * 4, {}, {}),
            id="disable-retried-not-blocked",
        ),
        pytest.param(
            [NEW_ANN],
            [
                fault("POST", "/xapi/users$", 500, times=3),
                SETTLE,
                wait(1000),
                wait(1000),
            ],
            ([POST] * 3, {}, {("create", "ann"): 2}),
            id="failure-older-than-the-window-dropped",
        ),
        pytest.param(
            [NEW_ANN],
            [fault("POST", "/xapi/users$", 500, times=2), SETTLE, TICK, TICK],
            ([POST] * 3, {}, {}),
            id="success-clears",
        ),
        pytest.param(
            [NEW_ANN],
            [
                fault("POST", "/xapi/users$", 500, times=2),
                SETTLE,
                TICK,
                leave("ann"),
                TICK,
            ],
            ([POST] * 2, {}, {}),
            id="no-longer-planned-forgotten",
        ),
        pytest.param(
            [DISABLED_ANN],
            [
                fault("PUT", "/enabled/true$", 500, times=2),
                SETTLE,
                fault("GET", "/xapi/users/profiles$", 500, times=50),
                wait(QUARTER),
                leave("ann"),
                TICK,
            ],
            ([ENABLE_ANN] * 2, {}, {("enable", "ann"): 2}),
            id="enable-kept-while-flags-unknown",
        ),
    ],
)
def test_counted_failures(world, people, steps, expected):
    """A create call or an enable failing 3 times within 30 minutes blocks."""
    writes, blocked = play_case(world, people, steps)
    assert (writes, blocked, failures(world)) == expected


@pytest.mark.parametrize("answer", [pytest.param(a, id=name) for name, a in UNANSWERED])
def test_unanswered_create_reaches_the_failed_change_metric(world, answer):
    """An unanswered create call blocks no one but still feeds the
    failed-change alert."""
    steps = [fault("POST", "/xapi/users$", answer, times=3), SETTLE, TICK, TICK, TICK]
    writes, blocked = play_case(world, [NEW_ANN], steps)
    failed = world.metric(
        "account_change_failures_total", action="create", reason="outcome_unknown"
    )
    assert (failed, blocked) == (3.0, {})


def test_refused_credentials_after_a_confirmed_enable_report_the_enable(live, caplog):
    play_case(
        live,
        [DISABLED_ANN],
        [unverified("ann"), fault("PUT", "/verified/true$", 401, times=2), SETTLE],
    )
    assert (
        live.metric(
            "account_change_failures_total", action="enable", reason="outcome_unknown"
        ),
        live.metric("account_changes_total", action="enable"),
        len(events(caplog, "account_enabled")),
        events(caplog, "account_change_failed"),
        len(events(caplog, "xnat_signin_rejected")),
        live.metric("credentials_rejected", service="xnat"),
    ) == (0.0, 1.0, 1, [], 1, 1.0)


def queued_creates(world) -> list[str]:
    return [key[2] for key in queued(world, "account") if key[1] == "create"]


@pytest.mark.parametrize(
    ("people", "seeded"),
    [
        pytest.param([NEW_ANN], {"ann": 2}, id="keeps-counts-and-logs-nothing"),
        pytest.param(
            [Person(f"u{i:02}", account=None) for i in range(50)], {}, id="many-creates"
        ),
    ],
)
def test_send_time_hold(live, caplog, people, seeded):
    """A failed link read found at send time drops the queued create calls
    silently; the next Keycloak check plans them again."""
    live.people(*people)
    live.step_until(lambda _: bool(queued_creates(live)))
    w = live.worker
    for user, count in seeded.items():
        w.account_failures[(AccountAction.CREATE, user)] = [live.clock.now()] * count
    before_failures = dict(w.account_failures)
    w._link_read_failed("zed", 500)
    w.streak["xnat"] = 1
    streak = w.streak.copy()
    rendered = live.metrics.render()
    caplog.clear()
    w.step()
    assert (
        account_writes(live),
        queued_creates(live),
        w.account_failures,
        w.streak,
        live.metrics.render(),
        [r.getMessage() for r in caplog.records if r.levelno >= logging.INFO],
    ) == ([], [], before_failures, streak, rendered, [])


def test_send_time_create_dropped_when_another_login_names_the_user(live, caplog):
    """A link that a background read records after the plan stops the create
    call at send time."""
    live.people(NEW_ANN)
    live.step_until(lambda _: bool(queued_creates(live)))
    w = live.worker
    w.copy.set_links("ann_other", frozenset({"ann"}))
    caplog.clear()
    w.step()
    assert (
        account_writes(live),
        queued_creates(live),
        [r.getMessage() for r in caplog.records if r.levelno >= logging.INFO],
    ) == ([], [], [])


def first_reads(world, logins) -> dict[str, float]:
    """The clock at the first auth-link read of each login, with the worker
    run on the fake clock."""
    found: dict[str, float] = {}
    mark = len(world.xnat.log)

    def all_read(wait: float) -> bool:
        nonlocal mark
        for _, p in world.xnat.log[mark:]:
            for login in logins:
                if p.endswith(f"/authDetails/{login}/"):
                    found.setdefault(login, world.clock.now())
        mark = len(world.xnat.log)
        world.clock.advance(wait)
        return found.keys() == set(logins)

    world.step_until(all_read, max_steps=3000)
    return found


BOB_OUT = Person("bob", groups=(), account="disabled")
BOB_FAILS = fault("GET", "authDetails/bob/$", 500, times=50)


def bob_holds_administrator(w):
    w.xnat.accounts["bob"].roles.add("Administrator")


@pytest.mark.parametrize(
    ("mode", "people", "steps", "expected"),
    [
        pytest.param(
            LIVE,
            [NEW_ANN, BOB_OUT],
            [BOB_FAILS, SETTLE],
            {"bob": "check_interval"},
            id="live-create-held-60s",
        ),
        pytest.param(
            LIVE,
            [ANN, BOB_OUT],
            [BOB_FAILS, SETTLE],
            {"bob": "pending_read_interval"},
            id="live-nothing-held-900s",
        ),
        pytest.param(
            LIVE,
            [Person("ann", account=None, profile=False), BOB_OUT],
            [BOB_FAILS, SETTLE],
            {"bob": "pending_read_interval"},
            id="live-only-blocked-user-900s",
        ),
        pytest.param(
            LIVE,
            [NEW_ANN, Person("zed", account=None), BOB_OUT],
            [
                before("GET", "authDetails/ann/$", unlinked("ann")),
                SETTLE,
                join("yan"),
                BOB_FAILS,
                lambda w: w.worker._link_read_failed("bob", 500),
                TICK,
            ],
            {"ann": "pending_read_interval", "bob": "check_interval"},
            id="live-re-read-without-failure-900s",
        ),
        pytest.param(
            DRY,
            [NEW_ANN, BOB_OUT],
            [BOB_FAILS, SETTLE],
            {"bob": "pending_read_interval"},
            id="dry-run-900s",
        ),
        pytest.param(
            OFF,
            [ANN, BOB_OUT],
            [BOB_FAILS, SETTLE],
            {"bob": "pending_read_interval"},
            id="off-900s",
        ),
        pytest.param(
            OFF,
            [ANN, BOB_OUT],
            [bob_holds_administrator, BOB_FAILS, SETTLE],
            {"bob": "check_interval"},
            id="holder-60s",
        ),
    ],
)
def test_link_retry_interval(world, mode, people, steps, expected):
    """A failed auth-link read is read again after a minute while its login
    holds a mapped role, or while account sync is live and holds a create
    call; otherwise after `pending_read_interval`."""
    world.mode = mode
    world.people(*people)
    world.play(*steps)
    last = {login: world.worker.last_attempt[("links", login)] for login in expected}
    reads = first_reads(world, list(expected))
    assert {
        login: pytest.approx(reads[login] - last[login], abs=1) for login in expected
    } == {login: getattr(world.tuning, name) for login, name in expected.items()}


def test_failing_link_read_counts_toward_reads_failing(live):
    """While a create call is held, the failing read repeats every Keycloak
    check, so `read_failures_total{call="links"}` passes the alert's 3.5 an
    hour."""
    play_case(live, [NEW_ANN, BOB_OUT], [BOB_FAILS, SETTLE, TICK, TICK, TICK, TICK])
    assert live.samples("read_failures_total")["call=links"] == 5.0


def test_one_read_that_keeps_timing_out_is_still_counted(live):
    """Each timed-out read follows requests XNAT answered, so no back-off
    starts and every failure is counted."""
    times_out = fault("GET", "authDetails/bob/$", httpx.ReadTimeout("slow"), times=50)
    play_case(live, [NEW_ANN, BOB_OUT], [times_out, SETTLE, TICK, TICK, TICK, TICK])
    assert live.samples("read_failures_total")["call=links"] == 5.0


UNAPPROVED_CREATE = AccountChange(AccountAction.CREATE, "ann", user="ann")


def stops_after_keycloak(world):
    """A create item whose user left the approval groups after planning; its
    live read of Keycloak finds the user not approved."""
    world.people(Person("ann", groups=(), account=None))
    world.settle()
    return worker_module.account_item(UNAPPROVED_CREATE)


def test_create_stopped_after_keycloak_keeps_the_xnat_failure_streak(live):
    item = stops_after_keycloak(live)
    worker = live.worker
    worker.protected_read = True
    worker.streak["xnat"] = 2
    mark = len(live.xnat.log)
    worker._run_one(item)
    sent, streak = live.xnat.log[mark:], worker.streak["xnat"]
    live.xnat.faults.add("GET", "", httpx.ConnectError("down"))
    worker._run_one(Item(Order.PENDING, ("pending",)))
    assert (sent, streak, live.metric("backoff", service="xnat")) == ([], 2, 0)
    worker._publish()
    assert live.metric("backoff", service="xnat") == 1


def test_create_stopped_after_keycloak_logs_no_backoff_end(live, caplog):
    item = stops_after_keycloak(live)
    worker = live.worker
    worker.protected_read = True
    worker.streak["xnat"] = 3
    worker.waits["xnat"] = Wait(live.clock.now() - 1, live.tuning.check_interval)
    worker._run_one(item)
    ended = events(caplog, "backoff_end")
    worker._run_one(Item(Order.PENDING, ("pending",)))
    assert (ended, events(caplog, "backoff_end")) == (
        [],
        ["event=backoff_end service=xnat"],
    )


def test_account_item_after_a_settings_read_counts_as_sent(live):
    item = stops_after_keycloak(live)
    worker = live.worker
    worker.protected_read = False
    worker.streak["xnat"] = 2
    mark = len(live.xnat.log)
    worker._run_one(item)
    assert (
        all("siteConfig" in path for _, path in live.xnat.log[mark:]),
        len(live.xnat.log) > mark,
        worker.streak["xnat"],
    ) == (True, True, 0)


PROFILE = ("Zelda", "Quuxley", "zq@example.org")


def profile_of(user, first=PROFILE[0]):
    def step(w):
        u = w.kc.users[user]
        u.first_name, u.last_name, u.email = first, *PROFILE[1:]

    return step


def named(*names):
    return lambda m: any(m.startswith(f"event={n} ") for n in names)


def carries_profile(message):
    return any(value in message for value in PROFILE)


@pytest.mark.parametrize(
    ("mode", "people", "steps", "select", "expected"),
    [
        pytest.param(
            LIVE,
            [NEW_ANN, Person("bob", account=None)],
            [
                profile_of("ann"),
                profile_of("bob", first="Ze<lda"),
                fault("GET", "/xapi/users/bob/$", 404, times=1),
                SETTLE,
                TICK,
            ],
            carries_profile,
            [],
            id="no-profile-values",
        ),
        pytest.param(
            DRY,
            [NEW_ANN],
            [profile_of("ann"), SETTLE],
            carries_profile,
            [],
            id="no-profile-values-dry-run",
        ),
        pytest.param(
            LIVE,
            [ANN],
            [SETTLE, lambda w: w.kc.drop_group(SCOUT_USER), TICK, TICK],
            named("approval_group_unavailable"),
            [
                "event=approval_group_unavailable group=/scout-user "
                "reason=group_missing status=0"
            ],
            id="group-missing",
        ),
        pytest.param(
            LIVE,
            [ANN],
            [
                SETTLE,
                lambda w: w.kc.faults.add(
                    "GET", f"/groups/{w.kc.groups[SCOUT_USER]}/members", 500
                ),
                TICK,
            ],
            named("approval_group_unavailable"),
            [
                "event=approval_group_unavailable group=/scout-user "
                "reason=group_read_failed status=500"
            ],
            id="group-read-failed",
        ),
        pytest.param(
            LIVE,
            [NEW_ANN, Person("old", groups=()), Person("dis", account="disabled")],
            [unverified("dis"), SETTLE],
            named(
                "account_created",
                "account_disabled",
                "account_enabled",
                "account_verified",
            ),
            [
                "event=account_disabled login=old keycloak_user=old dry_run=false",
                "event=account_enabled login=dis keycloak_user=dis dry_run=false",
                "event=account_verified login=dis",
                "event=account_created login=ann keycloak_user=ann dry_run=false",
            ],
            id="changes",
        ),
        pytest.param(
            LIVE,
            [Person("old", groups=())],
            [fault("PUT", "/enabled/false$", 500, times=3), SETTLE, TICK],
            named("account_change_failed"),
            [
                "event=account_change_failed action=disable login=old "
                "keycloak_user=old reason=xnat_refused status=500"
            ]
            * 2,
            id="repeated-failure-again-at-debug",
        ),
        pytest.param(
            LIVE,
            [Person("ann", account=None, profile=False)],
            [SETTLE, TICK],
            named("account_blocked"),
            [
                "event=account_blocked keycloak_user=ann login=ann "
                "reason=no_profile dry_run=false status=0"
            ],
            id="block-logged-once",
        ),
        pytest.param(
            LIVE,
            [NEW_ANN],
            [profile_of("ann", first="A<b"), SETTLE],
            named("account_blocked"),
            [
                "event=account_blocked keycloak_user=ann login=ann "
                "reason=create_rejected dry_run=false status=400"
            ],
            id="item-block-carries-status",
        ),
        pytest.param(
            LIVE,
            [ANN],
            [
                SETTLE,
                leave("ann"),
                before("GET", "authDetails/ann/$", join("ann")),
                TICK,
            ],
            named("account_change_dropped"),
            ["event=account_change_dropped action=disable login=ann"],
            id="dropped",
        ),
    ],
)
def test_logged(world, caplog, mode, people, steps, select, expected):
    caplog.set_level(logging.DEBUG, logger="xnat-role-reconciler")
    world.mode = mode
    world.people(*people)
    world.play(*steps)
    assert [m for m in caplog.messages if select(m)] == expected


@pytest.mark.parametrize(
    ("steps", "expected"),
    [
        pytest.param(
            [SETTLE, TICK], [logging.ERROR, logging.DEBUG], id="again-at-debug"
        ),
        pytest.param(
            [
                SETTLE,
                TICK,
                fault("GET", "/members$", 500, times=2, fake="kc"),
                TICK,
                TICK,
            ],
            [logging.ERROR, logging.DEBUG, logging.DEBUG],
            id="kept-through-an-unevaluated-plan",
        ),
        pytest.param(
            [SETTLE, TICK, PROFILES_FAIL, wait(QUARTER), TICK, TICK],
            [logging.ERROR] + [logging.DEBUG] * 4,
            id="kept-through-a-failed-profiles-read",
        ),
    ],
)
def test_repeated_failure_logged_at_debug(world, caplog, steps, expected):
    caplog.set_level(logging.DEBUG, logger="xnat-role-reconciler")
    play_case(
        world,
        [Person("old", groups=())],
        [fault("PUT", "/enabled/false$", 500, times=100), *steps],
    )
    assert levels(caplog, "account_change_failed") == expected


def gauges(world) -> tuple:
    """The account gauges; ages to 10 s, as each fake request takes 0.1 s."""
    ages = {"oldest_blocked_user_age_seconds", "oldest_due_disable_age_seconds"}
    return tuple(
        {k: round(v, -1) if name in ages else v for k, v in world.samples(name).items()}
        for name in (
            "blocked_users",
            "oldest_blocked_user_age_seconds",
            "oldest_due_disable_age_seconds",
            "approval_group_unavailable",
            "pending_users",
        )
    )


def blocked_users(**counts) -> dict[str, float]:
    reasons = (
        "create_rejected",
        "invalid_login",
        "login_taken",
        "no_profile",
        "protected_login",
        "repeated_failure",
    )
    return {f"reason={r}": float(counts.get(r, 0)) for r in reasons}


QUIET = (blocked_users(), {"": 0.0}, {"": 0.0}, {}, {})


@pytest.mark.parametrize(
    ("people", "steps", "expected"),
    [
        pytest.param([ANN], [SETTLE, TICK], QUIET, id="quiet"),
        pytest.param(
            [Person("ann", account=None, profile=False)],
            [SETTLE, wait(3600)],
            (blocked_users(no_profile=1), {"": 3600.0}, {"": 0.0}, {}, {}),
            id="blocked-age",
        ),
        pytest.param(
            [NEW_ANN],
            [profile_of("ann", first="A<b"), SETTLE, wait(DAY), TICK],
            (blocked_users(create_rejected=1), {"": DAY + 60}, {"": 0.0}, {}, {}),
            id="blocked-kept-through-retry",
        ),
        pytest.param(
            [Person("ann", account=None, profile=False)],
            [SETTLE, TICK, profile_of("ann"), TICK, TICK],
            QUIET,
            id="blocked-cleared-after-the-create",
        ),
        pytest.param(
            [ANN],
            [SETTLE, leave("ann"), TICK],
            QUIET,
            id="due-disable-set-and-cleared",
        ),
        pytest.param(
            [ANN],
            [
                SETTLE,
                fault("PUT", "/enabled/false$", 500, times=5),
                leave("ann"),
                TICK,
                TICK,
                TICK,
            ],
            (blocked_users(), {"": 0.0}, {"": 120.0}, {}, {}),
            id="due-disable-kept-after-failure",
        ),
        pytest.param(
            [ANN],
            [
                SETTLE,
                fault("PUT", "/enabled/false$", 500, times=50),
                leave("ann"),
                TICK,
                fault("GET", "/xapi/users/profiles$", 500, times=50),
                wait(QUARTER),
            ],
            (blocked_users(), {"": 0.0}, {"": QUARTER}, {}, {}),
            id="due-disable-kept-flags-unknown",
        ),
        pytest.param(
            [ANN],
            [SETTLE, lambda w: w.kc.drop_group(SCOUT_USER), TICK],
            (blocked_users(), {"": 0.0}, {"": 0.0}, {"group=/scout-user": 1.0}, {}),
            id="group-missing",
        ),
        pytest.param(
            [Person("ann", groups=(SCOUT_USER, SCOUT_ADMIN), account=None)],
            [
                lambda w: setattr(w.xnat, "fail_link_save", True),
                SETTLE,
                TICK,
                TICK,
            ],
            (blocked_users(login_taken=1), {"": 60.0}, {"": 0.0}, {}, {}),
            id="no-pending-users-live",
        ),
    ],
)
def test_gauges(world, people, steps, expected):
    play_case(world, people, steps)
    assert gauges(world) == expected


@pytest.mark.parametrize(
    ("mode", "expected"),
    [
        pytest.param(
            DRY,
            (
                {},
                {},
                {},
                {},
                {"action=create": 1.0, "action=disable": 0.0, "action=enable": 0.0},
            ),
            id="dry-run-only-planned",
        ),
        pytest.param(OFF, (None,) * 5, id="off-no-family"),
    ],
)
def test_gauges_by_mode(world, mode, expected):
    world.mode = mode
    world.people(
        Person("ann", account=None, profile=False), Person("new", account=None)
    )
    world.play(SETTLE, TICK)
    text = world.metrics.render().decode()
    families = (
        "blocked_users",
        "oldest_blocked_user_age_seconds",
        "oldest_due_disable_age_seconds",
        "approval_group_unavailable",
        "planned_account_changes",
    )
    assert (
        tuple(
            world.samples(f) if f"scout_xnat_role_reconciler_{f} " in text else None
            for f in families
        )
        == expected
    )


def role_outcome(world) -> tuple:
    """Removals, grants and pending users per mapping, and the skips."""
    return (
        [w for w in account_writes(world) if "/roles/" in w],
        world.samples("pending_users"),
        world.samples("skipped_mappings"),
    )


SKIPS = [
    pytest.param(None, id="no-skip"),
    pytest.param(lambda w: w.kc.drop_group(FORMS.group), id="group-missing"),
    pytest.param(
        lambda w: w.kc.faults.add(
            "GET", f"/groups/{w.kc.groups[FORMS.group]}/members", 500, 50
        ),
        id="group-read-failed",
    ),
    pytest.param(
        lambda w: w.kc.drop_group(SCOUT_USER), id="approval-group-unavailable"
    ),
    pytest.param(
        lambda w: setattr(w.xnat, "defined", {"Administrator"}), id="role-undefined"
    ),
]


@pytest.mark.parametrize("skip", SKIPS)
def test_account_sync_keeps_role_plans(tmp_path, skip):
    """Modes off and dry_run plan the same role changes."""
    outcomes = []
    for mode in (OFF, DRY):
        (tmp_path / mode.value).mkdir()
        world = make_world(tmp_path / mode.value)
        world.mode, world.mappings = mode, (ADMIN, FORMS)
        world.kc.add_group(FORMS.group)
        world.people(
            Person("ann", groups=(SCOUT_USER, SCOUT_ADMIN, FORMS.group)),
            Person("bob", groups=(SCOUT_USER,)),
            Person("fo", groups=(FORMS.group,), account=None),
            Person("pen", groups=(SCOUT_USER, FORMS.group), account=None),
        )
        world.xnat.accounts["bob"].roles.add("Administrator")
        world.play(*([skip] if skip else []), SETTLE, TICK)
        outcomes.append(role_outcome(world))
    assert outcomes[0] == outcomes[1]


class CountingStr(str):
    compared = 0

    def __eq__(self, other):
        CountingStr.compared += 1
        return str.__eq__(self, other)

    __hash__ = str.__hash__


def disables(n: int) -> AccountPlan:
    """A plan of `n` disables whose logins are new objects, so that each key
    lookup compares strings instead of matching by identity."""
    return AccountPlan(
        disables=tuple(
            AccountChange(AccountAction.DISABLE, CountingStr(f"u{i}")) for i in range(n)
        ),
        evaluated=True,
    )


def test_requeue_linear(live, monkeypatch):
    """Planning again with 50,000 disables already queued compares keys a
    bounded number of times per disable."""
    live.people(ANN)
    live.play(SETTLE)
    counts = []
    for n in (25_000, 50_000):
        monkeypatch.setattr(worker_module, "plan_accounts", lambda *_: disables(n))
        live.worker._plan_accounts()
        CountingStr.compared = 0
        live.worker._plan_accounts()
        counts.append(CountingStr.compared)
    assert (len(live.worker.queue), counts[0] > 0, counts[1] <= 2.2 * counts[0]) == (
        50_000,
        True,
        True,
    )


CHANGE = AccountChange(AccountAction.ENABLE, "ann", users=frozenset({"ann"}))
CREATE_ANN = AccountChange(AccountAction.CREATE, "ann", user="ann")
DISABLE_ANN = AccountChange(AccountAction.DISABLE, "ann", users=frozenset({"ann"}))
NO_RESULT = AccountResult(Outcome.FAILED)


@pytest.mark.parametrize(
    ("change", "result", "lines", "counted"),
    [
        pytest.param(
            CHANGE,
            AccountResult(
                Outcome.APPLIED,
                users=frozenset({"ann"}),
                enable_confirmed=True,
                verify_confirmed=True,
            ),
            [
                "INFO event=account_enabled login=ann keycloak_user=ann dry_run=false",
                "INFO event=account_verified login=ann",
            ],
            {"changes": {"enable": 1.0}},
            id="enable-and-verify",
        ),
        pytest.param(
            CHANGE,
            AccountResult(Outcome.APPLIED, verify_confirmed=True),
            ["INFO event=account_verified login=ann"],
            {},
            id="verify-only-not-counted",
        ),
        pytest.param(
            CREATE_ANN,
            AccountResult(Outcome.APPLIED),
            ["INFO event=account_created login=ann keycloak_user=ann dry_run=false"],
            {"changes": {"create": 1.0}},
            id="created",
        ),
        pytest.param(
            DISABLE_ANN,
            AccountResult(Outcome.APPLIED, keycloak_users=frozenset({"ann", "x"})),
            [
                'INFO event=account_disabled login=ann keycloak_user="ann,x" '
                "dry_run=false"
            ],
            {"changes": {"disable": 1.0}},
            id="disabled-names-every-linked-user",
        ),
        pytest.param(
            DISABLE_ANN,
            AccountResult(
                Outcome.SENT,
                last_write="set_enabled",
                status=503,
                keycloak_users=frozenset(),
            ),
            [
                'WARNING event=account_disabled login=ann keycloak_user="" '
                "dry_run=false confirmed=false status=503"
            ],
            {"failures": {("disable", "confirm_read_failed"): 1.0}},
            id="sent-not-confirmed-read",
        ),
        pytest.param(
            CHANGE,
            AccountResult(Outcome.SENT, last_write="set_verified", status=500),
            ["WARNING event=account_verified login=ann confirmed=false status=500"],
            {"failures": {("enable", "confirm_read_failed"): 1.0}},
            id="sent-verify",
        ),
        pytest.param(
            CHANGE,
            AccountResult(Outcome.DROPPED),
            ["INFO event=account_change_dropped action=enable login=ann"],
            {},
            id="dropped",
        ),
        pytest.param(CHANGE, AccountResult(Outcome.BLOCKED), [], {}, id="blocked"),
        pytest.param(
            CHANGE,
            AccountResult(Outcome.NOT_CONFIRMED),
            [
                "ERROR event=account_change_failed action=enable login=ann "
                "keycloak_user=ann reason=not_confirmed status=0"
            ],
            {"failures": {("enable", "not_confirmed"): 1.0}},
            id="not-confirmed",
        ),
        pytest.param(
            CREATE_ANN,
            AccountResult(Outcome.FAILED, failure="xnat_refused", status=500),
            [
                "ERROR event=account_change_failed action=create login=ann "
                "keycloak_user=ann reason=xnat_refused status=500"
            ],
            {"failures": {("create", "xnat_refused"): 1.0}},
            id="failed",
        ),
    ],
)
def test_report_account_change(caplog, change, result, lines, counted):
    caplog.set_level(logging.INFO, logger="xnat-role-reconciler")
    metrics = Metrics(["Administrator"], account_sync=True)
    report_account_change(metrics, States(), change, result)
    nonzero = {
        "changes": {
            k: v
            for k in AccountAction
            if (v := metrics.account_changes.labels(k.value)._value.get())
            for k in [k.value]
        },
        "failures": {
            (a.value, r): v
            for a in AccountAction
            for r in FAILURE_REASONS
            if (v := metrics.account_change_failures.labels(a.value, r)._value.get())
        },
    }
    assert (
        [f"{r.levelname} {r.getMessage()}" for r in caplog.records],
        {k: v for k, v in nonzero.items() if v},
    ) == (lines, counted)


def unknown_flags(w):
    w.worker.copy.flags.pop("ann", None)


@pytest.mark.parametrize(
    ("field", "value"),
    [
        pytest.param("blocked_since", {"ann": 0.0}, id="blocked-since"),
        pytest.param("disable_due_since", {"ann": 0.0}, id="due-disable"),
        pytest.param(
            "account_failures",
            {(AccountAction.ENABLE, "ann"): [0.0]},
            id="enable-failures",
        ),
    ],
)
@pytest.mark.parametrize(
    ("setup", "kept"),
    [
        pytest.param(unknown_flags, True, id="flags-unknown-kept"),
        pytest.param(lambda w: None, False, id="flags-known-dropped"),
    ],
)
def test_tracking_needs_known_flags(live, field, value, setup, kept):
    """An evaluated plan without the account's change forgets its tracking
    only once the account's flags are known."""
    live.people(ANN)
    live.play(SETTLE, setup)
    setattr(live.worker, field, dict(value))
    live.worker._update_blocked_since(AccountPlan(evaluated=True))
    live.worker._update_due_disables(AccountPlan(evaluated=True))
    live.worker._forget_failures(AccountPlan(evaluated=True))
    assert getattr(live.worker, field) == (value if kept else {})
