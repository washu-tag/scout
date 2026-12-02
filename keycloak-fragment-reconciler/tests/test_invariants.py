"""The properties the design claims, one class each.

Several are claims about writes that must *not* happen, which is why the fakes
keep a write log rather than only modelling state.
"""

from __future__ import annotations

import base64

import pytest
from conftest import (
    ApiError,
    FakeKeycloak,
    KeycloakError,
    TIERS,
    TransportError,
    fragment_text,
    fragment_text_without_roles,
    principal_text,
    translate,
    with_fields,
)

from scout_keycloak_fragment_reconciler import core, metrics
from scout_keycloak_fragment_reconciler.core import (
    APPLIED,
    FAILED,
    INVALID,
    REJECTED,
    Reconciler,
)


class TestConvergence:
    """A second pass over unchanged inputs issues zero writes."""

    def test_second_pass_writes_nothing(self, reconciler, kc):
        reconciler.reconcile_once()
        assert kc.writes, "the first pass should have created something"
        after_first = list(kc.writes)

        reconciler.reconcile_once()
        assert kc.writes == after_first, "a second pass wrote: " + ", ".join(
            kc.writes[len(after_first) :]
        )

    def test_first_pass_writes_exactly_the_expected_objects(self, reconciler, kc):
        reconciler.reconcile_once()
        assert kc.writes == [
            "create_client:hello",
            "create_role:hello-admin",
            "create_role:hello-user",
            "create_mapper:client-roles",
            "add_edge:scout-user->hello-user",
            "add_edge:scout-admin->hello-admin",
        ]

    def test_reordered_redirect_uris_are_not_drift(self, reconciler, kc):
        """Keycloak does not promise list order back; treating it as drift
        would make every pass a write."""
        reconciler.reconcile_once()
        uuid = next(iter(kc.clients))
        kc.clients[uuid]["redirectUris"] = list(
            reversed(kc.clients[uuid]["redirectUris"])
        )
        kc.clients[uuid]["defaultClientScopes"] = list(
            reversed(kc.clients[uuid]["defaultClientScopes"])
        )
        before = list(kc.writes)
        reconciler.reconcile_once()
        assert kc.writes == before


class TestSteadyStateCost:
    """What a pass over one unchanged fragment is allowed to read.

    Call counts rather than behaviour, because every reuse here is meant to be
    invisible: `TestConvergence` asserts the pass still converges and writes
    nothing, and these numbers are what keeps it from reading the same thing
    twice to get there.
    """

    def test_a_listed_client_is_not_fetched_again(self, reconciler, kc):
        """GC lists every client in the realm in full, so the apply that
        follows in the same pass has the representation it would fetch."""
        reconciler.reconcile_once()
        before = kc.calls["find_client"]

        reconciler.reconcile_once()

        assert kc.calls["find_client"] == before
        assert kc.calls["list_clients"] == 2

    def test_the_client_roles_are_read_once(self, reconciler, kc):
        """Tier edges diff against the same collection the role reconcile
        already read, and only re-read it when that reconcile created a role
        whose id nothing knows yet."""
        reconciler.reconcile_once()
        before = kc.calls["client_roles"]

        reconciler.reconcile_once()

        assert kc.calls["client_roles"] - before == 1

    def test_a_newly_created_role_still_gets_its_edge(self, reconciler, kc, k8s):
        """The re-read that costs: a role created this pass has no id until
        something looks, and an edge is written by id."""
        reconciler.reconcile_once()
        k8s.add_fragment(
            fragment_text()
            .replace("      - hello-admin", "      - hello-admin\n      - hello-viewer")
            .replace(
                "scout-user: [hello-user]", "scout-user: [hello-user, hello-viewer]"
            )
        )

        reconciler.reconcile_once()

        assert kc.edges("scout-user") == {"hello-user", "hello-viewer"}

    def test_a_certain_update_does_not_read_the_credential_back(
        self, reconciler, kc, k8s
    ):
        """The read-back only decides whether an otherwise-clean client needs
        a PUT. Once a field has drifted the PUT is going to happen and the
        representation carries the credential either way."""
        reconciler.reconcile_once()
        k8s.add_fragment(fragment_text().replace("Hello Scout", "Hello Again"))
        before = kc.calls["client_secret"]

        reconciler.reconcile_once()

        assert kc.calls["client_secret"] == before
        assert "update_client:hello" in kc.writes
        assert kc.find_client("hello")["name"] == "Hello Again"

    def test_a_rotation_with_nothing_else_to_write_is_still_noticed(
        self, reconciler, kc, k8s
    ):
        reconciler.reconcile_once()
        k8s.add_secret("rotated")
        before = kc.calls["client_secret"]

        reconciler.reconcile_once()

        assert kc.calls["client_secret"] == before + 1
        assert kc.secrets[next(iter(kc.clients))] == "rotated"

    def test_a_client_with_no_roles_reads_no_tier_edges(self, reconciler, kc, k8s):
        """An edge can only point at one of this client's own roles, so with no
        roles every per-tier read can only come back empty."""
        k8s.add_fragment(fragment_text_without_roles())

        reconciler.reconcile_once()

        assert kc.find_client("hello") is not None
        assert kc.calls["tier_edges_for_client"] == 0

    def test_dropping_every_role_still_revokes_the_edges(self, reconciler, kc, k8s):
        """The other side of skipping that read: a client that used to have
        roles and now declares none still has to lose its grants. Deleting the
        role is what takes the edge with it."""
        reconciler.reconcile_once()
        assert kc.edges("scout-user") == {"hello-user"}

        k8s.add_fragment(fragment_text_without_roles())
        reconciler.reconcile_once()

        for tier in TIERS:
            assert kc.edges(tier) == set(), "a grant survived its role"
        assert kc.client_roles(next(iter(kc.clients))) == []

    def test_an_unlistable_realm_is_still_applied_against(self, reconciler, kc):
        """There is not always a listing to reuse -- GC returns before it lists
        when `list_clients` fails -- so the apply falls back to fetching, and
        must not read the missing listing as the client being absent."""
        reconciler.reconcile_once()
        after_first = list(kc.writes)
        kc.fail_on["list_clients"] = KeycloakError(503, "keycloak restarting")
        before = kc.calls["find_client"]

        reconciler.reconcile_once()

        assert kc.calls["find_client"] == before + 1
        assert kc.writes == after_first, "the client was applied as if it were new"


class TestWriteCounters:
    """`writes` counts writes that landed; `write_attempts` counts the ones a
    pass decided to make.

    The first backs a metric whose help text promises a converged realm stops
    advancing it, so a write Keycloak keeps refusing must not read as churn.
    The second is what tells a pass that identified work from one that found
    none, which is the only thing true of a dry run.
    """

    def test_a_refused_write_never_advances_the_success_counter(
        self, settings, k8s, kc
    ):
        kc.fail_on["create_client"] = KeycloakError(500, "boom")
        reconciler = Reconciler(settings, k8s, kc)

        for _ in range(3):
            reconciler.reconcile_once()

        assert kc.clients == {}
        assert reconciler.writes == 0
        assert reconciler.write_attempts == 3

    def test_a_dry_run_pass_identifies_work_without_writing(self, settings, k8s, kc):
        """Which is what `reconcile_once` compares to decide between "nothing
        to do" and a pass that found something, so under dry-run it cannot be
        the writes that landed."""
        settings.dry_run = True
        reconciler = Reconciler(settings, k8s, kc)

        reconciler.reconcile_once()

        assert reconciler.writes == 0
        assert reconciler.write_attempts > 0

    def test_both_counters_are_exposed(self, reconciler):
        reconciler.reconcile_once()
        text = metrics.render(reconciler)
        assert "writes_total " in text
        assert "write_attempts_total " in text


class TestTheExposition:
    """One table of series, and one closed set of outcome statuses."""

    def test_every_series_is_exposed_with_its_declared_type(self, reconciler):
        reconciler.reconcile_once()
        text = metrics.render(reconciler)
        for name, kind in [
            ("clients", "gauge"),
            ("client_state", "gauge"),
            ("tier_roles_present", "gauge"),
            ("last_successful_list_timestamp_seconds", "gauge"),
            ("orphans_pending", "gauge"),
            ("writes_total", "counter"),
            ("write_attempts_total", "counter"),
            ("deletions_total", "counter"),
            ("drift_repairs_total", "counter"),
        ]:
            assert f"# TYPE {metrics.PREFIX}_{name} {kind}\n" in text

    def test_every_outcome_status_has_an_event_reason(self):
        """Neither the reporter nor the exposition defends against a status it
        does not know, so the two tables have to agree."""
        assert set(core.EVENT_REASONS) == set(metrics.STATES)


class TestNonAdoption:
    """Never mutate a Keycloak object lacking our stamp.

    What makes disjointness from the base realm structural rather than
    conventional.
    """

    def test_unstamped_client_is_never_touched(
        self, reconciler, kc, k8s, unowned_client
    ):
        kc.seed_client(unowned_client)
        before = dict(kc.clients)

        reconciler.reconcile_once()

        assert kc.writes == []
        assert kc.clients == before
        assert "FragmentRejected" in k8s.reasons()

    def test_rejection_names_the_reason(self, reconciler, kc, unowned_client):
        kc.seed_client(unowned_client)
        reconciler.reconcile_once()
        outcome = next(o for o in reconciler.snapshot.outcomes)
        assert outcome.status == REJECTED
        assert "does not carry" in outcome.detail

    def test_gc_ignores_unstamped_clients(self, reconciler, kc, k8s, unowned_client):
        """An orphan is a *stamped* client with no fragment. A base-realm
        client has no fragment either, and must never be collected."""
        kc.seed_client(unowned_client)
        k8s.remove_fragment()
        reconciler.reconcile_once()
        reconciler.collect(reconciler.snapshot, now=1e9)
        assert kc.writes == []
        assert len(kc.clients) == 1


class TestBoundedBlastRadius:
    """Only stamped clients, their roles, mappers, tier edges, and offered
    client scopes."""

    def test_writes_touch_nothing_else(self, reconciler, kc):
        reconciler.reconcile_once()
        kinds = {w.split(":")[0] for w in kc.writes}
        assert kinds <= {
            "create_client",
            "update_client",
            "delete_client",
            "create_role",
            "delete_role",
            "create_mapper",
            "update_mapper",
            "delete_mapper",
            "add_scope",
            "remove_scope",
            "add_edge",
            "remove_edge",
        }

    def test_the_admin_surface_has_no_group_or_user_verb(self):
        """Structural: there is no method here to touch a group or a user, so
        no bug in `core` can reach one. Users and groups also stay 403 under
        the measured RBAC, so this is belt and braces."""
        from scout_keycloak_fragment_reconciler.keycloak import Admin

        surface = {name for name in dir(Admin) if not name.startswith("_")}
        assert not [n for n in surface if "group" in n or "user" in n]

    def test_a_hostile_name_cannot_walk_out_of_its_collection(self):
        """Structural, and the second lock behind the fragment contract.

        The default `quote` leaves `/` alone and httpx resolves `..` before the
        request goes out, so an unencoded name in a path could turn a delete
        aimed at a fragment's own client role into one aimed at a base realm
        tier role -- the one thing ADR 0037 says this service can never do.
        """
        import httpx2 as httpx

        from scout_keycloak_fragment_reconciler.keycloak import _seg

        hostile = "../../../roles/scout-admin"
        url = httpx.URL(
            f"https://kc/admin/realms/scout/clients/UUID/roles/{_seg(hostile)}"
        )
        assert url.raw_path.decode().startswith(
            "/admin/realms/scout/clients/UUID/roles/"
        )

    def test_tier_edges_only_name_our_own_roles(self, reconciler, kc):
        reconciler.reconcile_once()
        uuid = next(iter(kc.clients))
        ours = {r["name"] for r in kc.client_roles(uuid)}
        for tier in TIERS:
            assert kc.edges(tier) <= ours


class TestInvalidityDoesNotRemove:
    """Absence removes; invalidity does not.

    Otherwise a typo becomes an outage for a running app.
    """

    def test_invalid_edit_leaves_the_working_client(self, reconciler, kc, k8s):
        reconciler.reconcile_once()
        uuid = next(iter(kc.clients))
        before = dict(kc.clients[uuid])

        k8s.add_fragment(fragment_text().replace("displayName:", "displayNme:"))
        reconciler.reconcile_once()

        assert kc.clients[uuid] == before
        assert "FragmentInvalid" in k8s.reasons()

    def test_invalid_edit_does_not_start_a_grace_clock(self, reconciler, k8s):
        reconciler.reconcile_once()
        k8s.add_fragment("this: is not a fragment at all")
        reconciler.reconcile_once()
        assert (
            reconciler.first_absent_at == {}
        ), "a present-but-invalid fragment was treated as an orphan"

    def test_unreadable_secret_does_not_remove_the_client(self, reconciler, kc, k8s):
        reconciler.reconcile_once()
        uuid = next(iter(kc.clients))
        k8s.secrets.clear()
        reconciler.reconcile_once()
        assert uuid in kc.clients
        assert "FragmentFailed" in k8s.reasons()

    def test_a_named_but_invalid_client_survives_the_grace_period(
        self, reconciler, kc, k8s
    ):
        """The document parses, so we know which client it is about, and it is
        protected however long it stays broken."""
        reconciler.reconcile_once()
        k8s.add_fragment(
            fragment_text().replace(
                "https://hello.scout.example.edu/auth/callback",
                "https://evil.example.com/steal",
            )
        )

        snapshot = reconciler.take_snapshot()
        reconciler.collect(snapshot, now=1000.0)
        reconciler.collect(snapshot, now=1000.0 + 10_000)

        assert kc.find_client("hello") is not None
        assert reconciler.first_absent_at == {}

    def test_a_wholly_unparsable_fragment_still_protects_its_client(
        self, reconciler, kc, k8s
    ):
        """No clientId to key on, so the only signal left is that the ConfigMap
        which produced this client is still there and still broken."""
        reconciler.reconcile_once()
        k8s.add_fragment("{{{ not yaml at all")

        snapshot = reconciler.take_snapshot()
        reconciler.collect(snapshot, now=1000.0)
        reconciler.collect(snapshot, now=1000.0 + 10_000)

        assert kc.find_client("hello") is not None

    def test_a_configmap_emptied_of_data_keeps_its_client(self, reconciler, kc, k8s):
        """A rendering that produced no `data` says nothing about which client
        the ConfigMap was about -- the same epistemic state as a document that
        does not parse, so the client is kept until the fragment is fixed."""
        reconciler.reconcile_once()
        item = k8s.get_configmap("demo", "hello-keycloak")
        item["data"] = {}
        k8s.configmaps = [item]

        snapshot = reconciler.take_snapshot()
        for now in (0.0, reconciler.settings.orphan_grace_seconds + 1):
            reconciler.collect(snapshot, now=now)

        assert kc.find_client("hello") is not None
        assert not [w for w in kc.writes if w.startswith("delete_client")]

    def test_a_fragment_shipped_under_binarydata_keeps_its_client(
        self, reconciler, kc, k8s
    ):
        """The same state reached the other way: the document is there, under a
        key this service does not read, so it declares nothing it can see."""
        reconciler.reconcile_once()
        item = k8s.get_configmap("demo", "hello-keycloak")
        item["binaryData"] = {
            "fragment.yaml": base64.b64encode(fragment_text().encode()).decode()
        }
        del item["data"]
        k8s.configmaps = [item]

        snapshot = reconciler.take_snapshot()
        for now in (0.0, reconciler.settings.orphan_grace_seconds + 1):
            reconciler.collect(snapshot, now=now)

        assert kc.find_client("hello") is not None

    def test_dropping_one_client_from_a_valid_fragment_does_collect_it(
        self, reconciler, kc, k8s
    ):
        """The other side of the coin: once the fragment parses again and
        simply no longer declares the client, the author's intent is legible
        and the client goes."""
        two = fragment_text("hello") + fragment_text("second").split("clients:")[1]
        k8s.add_fragment(two)
        k8s.add_secret("second-secret", name="second-keycloak-client")
        reconciler.reconcile_once()
        assert {c["clientId"] for c in kc.clients.values()} == {"hello", "second"}

        k8s.add_fragment(fragment_text("hello"))
        snapshot = reconciler.take_snapshot()
        reconciler.collect(snapshot, now=1000.0)
        reconciler.collect(snapshot, now=1000.0 + 301)

        assert {c["clientId"] for c in kc.clients.values()} == {"hello"}


class TestIsolation:
    """An invalid fragment produces no writes and blocks no other fragment."""

    def test_a_broken_fragment_does_not_block_a_good_one(self, reconciler, kc, k8s):
        k8s.add_fragment("nonsense: true", namespace="other", name="broken")
        k8s.add_fragment(fragment_text("second"), namespace="other", name="second")
        k8s.add_secret(
            "second-secret", namespace="other", name="second-keycloak-client"
        )

        reconciler.reconcile_once()

        assert {c["clientId"] for c in kc.clients.values()} == {"hello", "second"}

    def test_two_documents_in_one_configmap_fail_independently(
        self, reconciler, kc, k8s
    ):
        item = k8s.get_configmap("demo", "hello-keycloak")
        item["data"]["broken.yaml"] = "apiVersion: nope/v1\nkind: KeycloakFragment"
        k8s.configmaps = [item]

        reconciler.reconcile_once()

        assert "hello" in {c["clientId"] for c in kc.clients.values()}
        assert "FragmentInvalid" in k8s.reasons()

    def test_a_broken_sibling_document_protects_the_other_client(
        self, reconciler, kc, k8s
    ):
        """A typo in one document must not collect the client another document
        in the same ConfigMap declared. The broken document cannot say which
        clientId it was about, so any unclaimed client from that source might
        be the one it meant -- one sibling parsing says nothing about it."""
        item = k8s.get_configmap("demo", "hello-keycloak")
        item["data"]["second.yaml"] = fragment_text("second")
        k8s.configmaps = [item]
        k8s.add_secret("second-secret", name="second-keycloak-client")
        reconciler.reconcile_once()
        assert {c["clientId"] for c in kc.clients.values()} == {"hello", "second"}

        item["data"]["second.yaml"] = "{{{ not yaml at all"
        for now in (0.0, reconciler.settings.orphan_grace_seconds + 1):
            snapshot = reconciler.take_snapshot()
            reconciler.collect(snapshot, now=now)

        assert kc.find_client("second") is not None
        assert not [w for w in kc.writes if w.startswith("delete_client")]

    def test_a_repaired_sibling_document_releases_the_protection(
        self, reconciler, kc, k8s
    ):
        """The protection is presence-of-a-broken-document, not permanence:
        once every document parses and none declares the client, it collects.
        This is how removing one client out of several works."""
        item = k8s.get_configmap("demo", "hello-keycloak")
        item["data"]["second.yaml"] = fragment_text("second")
        k8s.configmaps = [item]
        k8s.add_secret("second-secret", name="second-keycloak-client")
        reconciler.reconcile_once()

        del item["data"]["second.yaml"]
        for now in (0.0, reconciler.settings.orphan_grace_seconds + 1):
            snapshot = reconciler.take_snapshot()
            reconciler.collect(snapshot, now=now)

        assert kc.find_client("second") is None
        assert kc.find_client("hello") is not None

    def test_an_unknown_apiversion_is_skipped_whole(self, reconciler, kc, k8s):
        k8s.add_fragment(
            fragment_text().replace("v1alpha1", "v99"),
        )
        reconciler.reconcile_once()
        assert kc.clients == {}
        message = next(m for m in (e["message"] for e in k8s.events))
        assert "apiVersion" in message and "skipping" in message


class TestPreconditions:
    """The tier roles must pre-exist. Absent is retryable, never repaired."""

    def test_present_tier_roles_are_not_re_read_every_pass(self, reconciler, kc):
        """Nothing this service does can remove them, so a pass that has
        already found them does not ask again."""
        reconciler.reconcile_once()
        before = kc.calls["realm_role"]
        assert before == len(TIERS)

        for _ in range(3):
            reconciler.reconcile_once()

        assert kc.calls["realm_role"] == before
        assert reconciler.tiers_present

    def test_a_tier_role_deleted_under_us_is_noticed(self, reconciler, kc):
        """The cache is a rate limit, not a decision: `/readyz` reports this,
        and a tier role that genuinely went away has to stop being reported as
        present."""
        reconciler.reconcile_once()

        del kc.realm_roles["scout-user"]
        reconciler.reconcile_once()
        assert reconciler.tiers_present, "re-read inside the interval"

        # The recheck interval, elapsed.
        reconciler._tiers_trusted_until -= core.TIER_RECHECK_SECONDS + 1
        reconciler.reconcile_once()

        assert not reconciler.tiers_present

    def test_absent_tier_roles_are_re_read_every_pass(self, settings, k8s):
        """Nothing caches a negative: the base realm being applied is what the
        service is waiting for, and it has to notice promptly."""
        kc = FakeKeycloak(tier_roles=[])
        reconciler = Reconciler(settings, k8s, kc)

        reconciler.reconcile_once()
        reconciler.reconcile_once()

        assert kc.calls["realm_role"] == 2 * len(TIERS)

    def test_absent_tier_roles_block_the_pass(self, settings, k8s):
        kc = FakeKeycloak(tier_roles=[])
        reconciler = Reconciler(settings, k8s, kc)

        reconciler.reconcile_once()

        assert kc.writes == []
        assert kc.realm_roles == {}, "the reconciler created a tier role"
        assert not reconciler.tiers_present

    def test_a_partial_tier_set_also_blocks(self, settings, k8s):
        kc = FakeKeycloak(tier_roles=["scout-user"])
        reconciler = Reconciler(settings, k8s, kc)
        reconciler.reconcile_once()
        assert kc.writes == []
        assert not reconciler.tiers_present

    def test_it_recovers_once_the_realm_is_applied(self, settings, k8s):
        kc = FakeKeycloak(tier_roles=[])
        reconciler = Reconciler(settings, k8s, kc)
        reconciler.reconcile_once()

        for name in TIERS:
            kc.realm_roles[name] = {"id": f"realm-{name}", "name": name}
            kc.composites[name] = {}
        reconciler.reconcile_once()

        assert reconciler.tiers_present
        assert "create_client:hello" in kc.writes

    def test_an_unreadable_realm_is_retryable_not_fatal(self, settings, k8s, kc):
        from scout_keycloak_fragment_reconciler.keycloak import KeycloakError

        kc.fail_on["realm_role"] = KeycloakError(503, "keycloak restarting")
        reconciler = Reconciler(settings, k8s, kc)
        reconciler.reconcile_once()
        assert not reconciler.tiers_present
        assert kc.writes == []


class TestSafePartialState:
    """Any interruption leaves something inert, never over-permissive.

    Hence `fullScopeAllowed: false` at create time rather than patched in after.
    """

    def test_full_scope_is_false_on_the_create_call(self, reconciler, kc):
        reconciler.reconcile_once()
        client = kc.find_client("hello")
        assert client["fullScopeAllowed"] is False

    def test_every_prefix_of_the_apply_is_inert(self, reconciler, kc):
        """A client with no roles yields an empty claim and the app 403s. Walk
        the write order and assert no prefix grants anything."""
        reconciler.reconcile_once()
        order = [w for w in kc.writes]
        first_edge = next(i for i, w in enumerate(order) if w.startswith("add_edge"))
        # Nothing before the first edge can make a role reach a user.
        assert all(not w.startswith("add_edge") for w in order[:first_edge])
        # And the client itself was created before any role existed.
        assert order[0].startswith("create_client")

    def test_a_failure_midway_leaves_no_edges(self, settings, k8s, kc):
        from scout_keycloak_fragment_reconciler.keycloak import KeycloakError

        kc.fail_on["create_protocol_mapper"] = KeycloakError(500, "boom")
        reconciler = Reconciler(settings, k8s, kc)
        reconciler.reconcile_once()

        assert kc.find_client("hello") is not None
        for tier in TIERS:
            assert kc.edges(tier) == set(), "an edge survived a failed apply"


SCOPE = "xnat-audience"
ASKS = f"    clientScopes: [{SCOPE}]"


class TestClientScopes:
    """A fragment's clientScopes become the client's optional scopes, linked
    last and kept in step every pass, with token exchange on to use them. No
    other scope on the client is touched."""

    @pytest.fixture
    def missing_scope(self, settings, k8s, kc) -> Reconciler:
        """A site that offers a scope the realm does not have."""
        settings.offered_client_scopes = [SCOPE]
        k8s.add_fragment(with_fields(ASKS))
        return Reconciler(settings, k8s, kc)

    @pytest.fixture
    def offering(self, missing_scope, kc) -> Reconciler:
        kc.add_scope(SCOPE)
        return missing_scope

    @staticmethod
    def scopes(kc) -> list[str]:
        return kc.optional_scopes[next(iter(kc.clients))]

    @staticmethod
    def exchange(kc) -> str:
        client = next(iter(kc.clients.values()))
        return client["attributes"][translate.TOKEN_EXCHANGE_ATTRIBUTE]

    def test_the_scope_is_linked_as_optional_after_the_grants(self, offering, kc):
        """A linked scope is itself a grant, so it goes where grants go."""
        offering.reconcile_once()
        assert kc.writes[-1] == f"add_scope:{SCOPE}"
        assert all(w.startswith("add_edge") for w in kc.writes[-3:-1])
        assert SCOPE in self.scopes(kc)

    def test_token_exchange_is_on_only_for_a_client_that_asks(self, offering, kc, k8s):
        offering.reconcile_once()
        assert self.exchange(kc) == "true"

        k8s.add_fragment(fragment_text())
        offering.reconcile_once()
        assert self.exchange(kc) == "false"

    def test_a_steady_pass_writes_nothing_and_reads_no_scopes(self, offering, kc):
        offering.reconcile_once()
        after_first, lookups = list(kc.writes), kc.calls["client_scopes"]
        offering.reconcile_once()
        assert kc.writes == after_first
        assert kc.calls["client_scopes"] == lookups

    def test_a_scope_removed_by_hand_is_put_back(self, offering, kc):
        """Keycloak ignores scope lists on update, so this is the only repair
        there is."""
        offering.reconcile_once()
        self.scopes(kc).remove(SCOPE)
        offering.reconcile_once()
        assert kc.writes[-1:] == [f"add_scope:{SCOPE}"]
        assert SCOPE in self.scopes(kc)

    def test_an_existing_client_gains_the_scope_when_its_fragment_asks(
        self, settings, k8s, kc
    ):
        settings.offered_client_scopes = [SCOPE]
        kc.add_scope(SCOPE)
        reconciler = Reconciler(settings, k8s, kc)
        reconciler.reconcile_once()
        assert SCOPE not in self.scopes(kc)

        k8s.add_fragment(with_fields(ASKS))
        reconciler.reconcile_once()
        assert kc.writes[-1:] == [f"add_scope:{SCOPE}"]
        assert self.exchange(kc) == "true"

    def test_dropping_the_scope_removes_only_that_scope(self, offering, kc, k8s):
        offering.reconcile_once()
        k8s.add_fragment(fragment_text())
        offering.reconcile_once()
        assert kc.writes[-1:] == [f"remove_scope:{SCOPE}"]
        assert self.scopes(kc) == translate.OPTIONAL_CLIENT_SCOPES

    def test_a_scope_the_site_does_not_offer_is_left_alone(self, offering, kc):
        """Added by hand, or offered once and since withdrawn: either way not
        this service's to remove."""
        offering.reconcile_once()
        kc.add_scope("site-audience")
        self.scopes(kc).append("site-audience")
        offering.reconcile_once()
        assert "site-audience" in self.scopes(kc)
        assert not [w for w in kc.writes if w.startswith("remove_scope")]

    def test_a_site_that_offers_none_never_reads_scopes(self, reconciler, kc):
        reconciler.reconcile_once()
        reconciler.reconcile_once()
        assert kc.calls["client_scopes"] == 0

    def test_a_scope_the_site_does_not_offer_creates_nothing(self, reconciler, k8s, kc):
        k8s.add_fragment(with_fields(ASKS))
        reconciler.reconcile_once()
        assert kc.clients == {}
        outcome = next(o for o in reconciler.snapshot.outcomes)
        assert outcome.status == INVALID
        assert "does not offer" in outcome.detail

    def test_a_scope_missing_from_the_realm_fails_after_the_grants(
        self, missing_scope, kc
    ):
        """The outcome names the scope, and the grants have still landed:
        without the scope the app can do less, never more."""
        missing_scope.reconcile_once()
        outcome = next(o for o in missing_scope.snapshot.outcomes)
        assert outcome.status == FAILED
        assert SCOPE in outcome.detail
        assert kc.edges("scout-user") == {"hello-user"}

    def test_a_missing_scope_does_not_hold_back_a_revocation(
        self, missing_scope, kc, k8s
    ):
        missing_scope.reconcile_once()
        assert kc.edges("scout-admin") == {"hello-admin"}

        k8s.add_fragment(
            with_fields(ASKS).replace("      scout-admin: [hello-admin]\n", "")
        )
        missing_scope.reconcile_once()
        assert kc.edges("scout-admin") == set()

    def test_dry_run_identifies_the_scope_without_writing(self, offering, kc):
        offering.reconcile_once()
        self.scopes(kc).remove(SCOPE)
        offering.settings.dry_run = True
        attempts = offering.write_attempts
        offering.reconcile_once()
        assert offering.write_attempts == attempts + 1
        assert SCOPE not in self.scopes(kc)


SENDS = "    sendNotifications: true"


class TestSendNotifications:
    """sendNotifications becomes a service account and the base realm's
    notifications scope, linked as optional and last. Nothing else, and no
    user or role-mapping write: the scope carries the send role."""

    @pytest.fixture
    def missing_scope(self, settings, k8s, kc) -> Reconciler:
        k8s.add_fragment(with_fields(SENDS))
        return Reconciler(settings, k8s, kc)

    @pytest.fixture
    def sender(self, missing_scope, kc) -> Reconciler:
        kc.add_scope(translate.NOTIFICATIONS_SCOPE)
        return missing_scope

    @staticmethod
    def client(kc) -> dict:
        return kc._rep(next(iter(kc.clients)))

    def test_the_service_account_and_the_scope_come_last(self, sender, kc):
        sender.reconcile_once()
        assert kc.writes[-1] == f"add_scope:{translate.NOTIFICATIONS_SCOPE}"
        assert all(w.startswith("add_edge") for w in kc.writes[-3:-1])
        client = self.client(kc)
        assert client["serviceAccountsEnabled"] is True
        assert translate.NOTIFICATIONS_SCOPE in client["optionalClientScopes"]
        assert translate.NOTIFICATIONS_SCOPE not in client["defaultClientScopes"]

    def test_a_steady_pass_writes_nothing_and_reads_no_scopes(self, sender, kc):
        sender.reconcile_once()
        after_first, lookups = list(kc.writes), kc.calls["client_scopes"]
        sender.reconcile_once()
        assert kc.writes == after_first
        assert kc.calls["client_scopes"] == lookups

    def test_a_plain_fragment_has_no_service_account_and_reads_no_scopes(
        self, reconciler, kc
    ):
        kc.add_scope(translate.NOTIFICATIONS_SCOPE)
        reconciler.reconcile_once()
        assert self.client(kc)["serviceAccountsEnabled"] is False
        assert kc.calls["client_scopes"] == 0

    def test_an_existing_client_gains_it_when_its_fragment_asks(
        self, reconciler, kc, k8s
    ):
        kc.add_scope(translate.NOTIFICATIONS_SCOPE)
        reconciler.reconcile_once()
        k8s.add_fragment(with_fields(SENDS))
        reconciler.reconcile_once()
        assert kc.writes[-2:] == [
            "update_client:hello",
            f"add_scope:{translate.NOTIFICATIONS_SCOPE}",
        ]

    def test_dropping_it_removes_both(self, sender, kc, k8s):
        sender.reconcile_once()
        k8s.add_fragment(fragment_text())
        sender.reconcile_once()
        assert kc.writes[-2:] == [
            "update_client:hello",
            f"remove_scope:{translate.NOTIFICATIONS_SCOPE}",
        ]
        client = self.client(kc)
        assert client["serviceAccountsEnabled"] is False
        assert translate.NOTIFICATIONS_SCOPE not in client["optionalClientScopes"]

    def test_a_scope_removed_by_hand_is_put_back(self, sender, kc):
        sender.reconcile_once()
        kc.optional_scopes[next(iter(kc.clients))].remove(translate.NOTIFICATIONS_SCOPE)
        sender.reconcile_once()
        assert kc.writes[-1:] == [f"add_scope:{translate.NOTIFICATIONS_SCOPE}"]

    def test_a_service_account_turned_off_by_hand_is_turned_back_on(self, sender, kc):
        sender.reconcile_once()
        kc.clients[next(iter(kc.clients))]["serviceAccountsEnabled"] = False
        sender.reconcile_once()
        assert kc.writes[-1:] == ["update_client:hello"]
        assert self.client(kc)["serviceAccountsEnabled"] is True

    def test_a_realm_without_the_scope_fails_after_the_grants(self, missing_scope, kc):
        """Without the scope the service account's token carries nothing the
        launchpad accepts, so the app can do less, never more."""
        missing_scope.reconcile_once()
        outcome = next(o for o in missing_scope.snapshot.outcomes)
        assert outcome.status == FAILED
        assert translate.NOTIFICATIONS_SCOPE in outcome.detail
        assert kc.edges("scout-user") == {"hello-user"}

    def test_a_realm_without_the_scope_yet_is_retried_soon(self, settings, k8s, kc):
        """The scope arrives with a realm import, which wakes no watch, so the
        failed pass books its own retry, even with no periodic resync."""
        settings.resync_seconds = -1
        k8s.add_fragment(with_fields(SENDS))
        reconciler = Reconciler(settings, k8s, kc)
        reconciler.reconcile_once()
        wait = core.next_wait(reconciler)
        assert wait is not None and wait <= core.TIER_RETRY_SECONDS

        kc.add_scope(translate.NOTIFICATIONS_SCOPE)
        reconciler.reconcile_once()
        assert kc.writes[-1] == f"add_scope:{translate.NOTIFICATIONS_SCOPE}"

    def test_offered_scopes_never_touch_it(self, settings, k8s, kc):
        settings.offered_client_scopes = [SCOPE]
        kc.add_scope(SCOPE)
        kc.add_scope(translate.NOTIFICATIONS_SCOPE)
        k8s.add_fragment(with_fields(SENDS))
        reconciler = Reconciler(settings, k8s, kc)
        reconciler.reconcile_once()
        reconciler.reconcile_once()
        assert not [w for w in kc.writes if w.startswith("remove_scope")]
        assert translate.NOTIFICATIONS_SCOPE in self.client(kc)["optionalClientScopes"]

    def test_dry_run_identifies_it_without_writing(self, sender, kc):
        sender.reconcile_once()
        linked = kc.optional_scopes[next(iter(kc.clients))]
        linked.remove(translate.NOTIFICATIONS_SCOPE)
        sender.settings.dry_run = True
        attempts, writes = sender.write_attempts, list(kc.writes)
        sender.reconcile_once()
        assert sender.write_attempts == attempts + 1
        assert kc.writes == writes
        assert translate.NOTIFICATIONS_SCOPE not in linked


TRINO = translate.TRINO_SCOPE
VIEW = "patient_id_links"


class TestAppPrincipals:
    """An AppPrincipal becomes a client-credentials client with the base
    realm's Trino scope linked last, its views as its grant, and nothing a user
    can be granted."""

    @pytest.fixture
    def k8s_with_principal(self, k8s):
        k8s.remove_fragment()
        k8s.add_fragment(principal_text(), name="broker-keycloak")
        k8s.add_secret("broker-secret", name="broker-keycloak-principal")
        return k8s

    @pytest.fixture
    def missing_scope(self, settings, k8s_with_principal, kc) -> Reconciler:
        settings.offered_app_views = [VIEW]
        return Reconciler(settings, k8s_with_principal, kc)

    @pytest.fixture
    def principal(self, missing_scope, kc) -> Reconciler:
        kc.add_scope(TRINO)
        return missing_scope

    @staticmethod
    def client(kc, client_id: str = "broker") -> dict:
        return kc.find_client(client_id)

    def test_the_first_pass_creates_the_client_and_links_the_scope(self, principal, kc):
        principal.reconcile_once()
        assert kc.writes == ["create_client:broker", f"add_scope:{TRINO}"]
        client = self.client(kc)
        assert client["serviceAccountsEnabled"] is True
        assert client["standardFlowEnabled"] is False
        assert TRINO in client["optionalClientScopes"]
        attributes = client["attributes"]
        assert attributes[translate.APP_VIEWS_ATTRIBUTE] == VIEW
        assert attributes[translate.TOKEN_LIFESPAN_ATTRIBUTE] == "60"
        assert kc.secrets[client["id"]] == "broker-secret"
        assert kc.edges("scout-user") == set() and kc.edges("scout-admin") == set()

    def test_a_steady_pass_writes_nothing_and_reads_no_scopes(self, principal, kc):
        principal.reconcile_once()
        after_first, lookups = list(kc.writes), kc.calls["client_scopes"]
        principal.reconcile_once()
        assert kc.writes == after_first
        assert kc.calls["client_scopes"] == lookups

    def test_a_scope_removed_by_hand_is_put_back(self, principal, kc):
        principal.reconcile_once()
        kc.optional_scopes[self.client(kc)["id"]].remove(TRINO)
        principal.reconcile_once()
        assert kc.writes[-1:] == [f"add_scope:{TRINO}"]

    def test_a_lifespan_changed_by_hand_is_put_back(self, principal, kc):
        principal.reconcile_once()
        uuid = self.client(kc)["id"]
        kc.clients[uuid]["attributes"][translate.TOKEN_LIFESPAN_ATTRIBUTE] = "14400"
        principal.reconcile_once()
        assert kc.writes[-1] == "update_client:broker"
        lifespan = kc.clients[uuid]["attributes"][translate.TOKEN_LIFESPAN_ATTRIBUTE]
        assert lifespan == "60"

    def test_a_site_that_offers_the_scope_to_clients_leaves_it_linked(
        self, settings, principal, kc
    ):
        """The offer is for clients' token exchange. The offered-scope pass must
        not unlink a principal's."""
        settings.offered_client_scopes = [TRINO]
        principal.reconcile_once()
        principal.reconcile_once()
        assert not [w for w in kc.writes if w.startswith("remove_scope")]
        assert TRINO in self.client(kc)["optionalClientScopes"]

    def test_a_client_never_gets_the_scope_unasked(self, settings, k8s, kc):
        """Clients reach Trino as their users, and only through the offer."""
        kc.add_scope(TRINO)
        kc.add_scope(translate.NOTIFICATIONS_SCOPE)
        k8s.add_fragment(with_fields("    sendNotifications: true"))
        Reconciler(settings, k8s, kc).reconcile_once()
        assert TRINO not in kc.find_client("hello")["optionalClientScopes"]

    def test_a_client_has_the_scope_only_while_it_asks(self, settings, k8s, kc):
        settings.offered_client_scopes = [TRINO]
        kc.add_scope(TRINO)
        k8s.add_fragment(with_fields(f"    clientScopes: [{TRINO}]"))
        reconciler = Reconciler(settings, k8s, kc)
        reconciler.reconcile_once()
        uuid = kc.find_client("hello")["id"]
        assert TRINO in kc.optional_scopes[uuid]

        k8s.add_fragment(fragment_text())
        reconciler.reconcile_once()
        assert TRINO not in kc.optional_scopes[uuid]

    def test_a_client_that_asks_links_the_scope_once(self, settings, k8s, kc):
        settings.offered_client_scopes = [TRINO]
        kc.add_scope(TRINO)
        k8s.add_fragment(with_fields(f"    clientScopes: [{TRINO}]"))
        reconciler = Reconciler(settings, k8s, kc)
        reconciler.reconcile_once()
        assert kc.writes.count(f"add_scope:{TRINO}") == 1
        after_first = list(kc.writes)
        reconciler.reconcile_once()
        assert kc.writes == after_first

    def test_a_client_loses_the_scope_linked_by_hand(self, settings, k8s, kc):
        kc.add_scope(TRINO)
        reconciler = Reconciler(settings, k8s, kc)
        reconciler.reconcile_once()
        uuid = kc.find_client("hello")["id"]
        kc.optional_scopes[uuid].append(TRINO)
        reconciler.reconcile_once()
        assert kc.writes[-1] == f"remove_scope:{TRINO}"
        assert TRINO not in kc.optional_scopes[uuid]

    def test_a_realm_without_the_scope_fails_and_is_retried_soon(
        self, settings, missing_scope, kc
    ):
        settings.resync_seconds = -1
        missing_scope.reconcile_once()
        outcome = next(o for o in missing_scope.snapshot.outcomes)
        assert outcome.status == FAILED
        assert "app principal" in outcome.detail and TRINO in outcome.detail
        wait = core.next_wait(missing_scope)
        assert wait is not None and wait <= core.TIER_RETRY_SECONDS

        kc.add_scope(TRINO)
        missing_scope.reconcile_once()
        assert kc.writes[-1] == f"add_scope:{TRINO}"

    def test_a_client_and_a_principal_with_one_clientid_are_contested(
        self, principal, kc, k8s_with_principal
    ):
        k8s_with_principal.add_fragment(fragment_text("broker"), name="rival-keycloak")
        principal.reconcile_once()
        assert kc.writes == []
        assert {o.status for o in principal.snapshot.outcomes} == {REJECTED}

    def test_it_may_share_a_configmap_with_a_fragment(self, principal, kc, k8s):
        k8s.remove_fragment(name="broker-keycloak")
        item = k8s.add_fragment(fragment_text(), name="hello-keycloak")
        item["data"]["principal.yaml"] = principal_text()
        k8s.add_secret("broker-secret", name="broker-keycloak-principal")
        principal.reconcile_once()
        assert {o.status for o in principal.snapshot.outcomes} == {APPLIED}
        assert self.client(kc) is not None and kc.find_client("hello") is not None

    def test_a_rotated_secret_is_written(self, principal, kc, k8s_with_principal):
        principal.reconcile_once()
        k8s_with_principal.add_secret("rotated", name="broker-keycloak-principal")
        principal.reconcile_once()
        assert kc.writes[-1] == "update_client:broker"
        assert kc.secrets[self.client(kc)["id"]] == "rotated"

    def test_removed_it_is_collected_after_grace(
        self, principal, kc, k8s_with_principal
    ):
        principal.reconcile_once()
        k8s_with_principal.remove_fragment(name="broker-keycloak")
        snapshot = principal.take_snapshot()
        principal.collect(snapshot, now=1000.0)
        assert self.client(kc) is not None
        principal.collect(snapshot, now=1000.0 + 301)
        assert self.client(kc) is None

    def test_a_client_that_becomes_a_principal_keeps_nothing_it_granted(
        self, settings, k8s, kc
    ):
        """Roles, their tier edges, the role mapper and the notifications scope
        all go, so the principal's token carries only what a principal's does."""
        settings.offered_app_views = [VIEW]
        kc.add_scope(TRINO)
        kc.add_scope(translate.NOTIFICATIONS_SCOPE)
        k8s.add_fragment(with_fields("    sendNotifications: true"))
        reconciler = Reconciler(settings, k8s, kc)
        reconciler.reconcile_once()
        uuid = kc.find_client("hello")["id"]
        assert kc.edges("scout-user")

        k8s.add_fragment(principal_text("hello"))
        k8s.add_secret("hello-secret", name="hello-keycloak-principal")
        reconciler.reconcile_once()
        assert kc.roles[uuid] == {} and kc.mappers[uuid] == []
        assert kc.edges("scout-user") == set() and kc.edges("scout-admin") == set()
        assert kc.optional_scopes[uuid].count(translate.NOTIFICATIONS_SCOPE) == 0
        attributes = kc.clients[uuid]["attributes"]
        assert "post.logout.redirect.uris" not in attributes
        assert attributes[translate.APP_VIEWS_ATTRIBUTE] == VIEW

    def test_a_principal_that_becomes_a_client_loses_its_grant(
        self, principal, kc, k8s_with_principal
    ):
        principal.reconcile_once()
        uuid = self.client(kc)["id"]
        k8s_with_principal.add_fragment(fragment_text("broker"), name="broker-keycloak")
        k8s_with_principal.add_secret("broker-secret", name="broker-keycloak-client")
        principal.reconcile_once()
        attributes = kc.clients[uuid]["attributes"]
        assert translate.APP_VIEWS_ATTRIBUTE not in attributes
        assert translate.TOKEN_LIFESPAN_ATTRIBUTE not in attributes
        assert TRINO not in kc.optional_scopes[uuid]


class TestAppViewGrants:
    """An app principal's views are its data grant (ADR 0048). The grant holds
    only while a valid document declares it, unlike the rest of an invalid
    document's client, so a withdrawn view comes off every principal that named
    it."""

    @pytest.fixture
    def k8s_with_principal(self, k8s):
        k8s.add_fragment(principal_text(), name="broker-keycloak")
        k8s.add_secret("broker-secret", name="broker-keycloak-principal")
        return k8s

    @pytest.fixture
    def granting(self, settings, k8s_with_principal, kc) -> Reconciler:
        settings.offered_app_views = [VIEW]
        kc.add_scope(TRINO)
        return Reconciler(settings, k8s_with_principal, kc)

    @staticmethod
    def grant(kc) -> str | None:
        attributes = kc.find_client("broker").get("attributes") or {}
        return attributes.get(translate.APP_VIEWS_ATTRIBUTE)

    @staticmethod
    def outcome(reconciler):
        return next(o for o in reconciler.snapshot.outcomes if o.client_id == "broker")

    def test_an_unoffered_view_is_invalid_and_creates_nothing(
        self, settings, k8s_with_principal, kc
    ):
        kc.add_scope(TRINO)
        reconciler = Reconciler(settings, k8s_with_principal, kc)
        reconciler.reconcile_once()
        assert kc.find_client("broker") is None
        outcome = self.outcome(reconciler)
        assert outcome.status == INVALID
        assert outcome.detail == (
            f"appViews names {VIEW!r}, which this site does not offer (offered: none)"
        )
        assert kc.find_client("hello") is not None, "the other fragment still applies"

    def test_a_withdrawn_view_clears_the_grant_and_keeps_the_client(self, granting, kc):
        granting.reconcile_once()
        uuid = kc.find_client("broker")["id"]

        granting.settings.offered_app_views = []
        granting.reconcile_once()
        assert kc.writes[-1] == "update_client:broker"
        assert self.grant(kc) is None
        assert self.outcome(granting).status == INVALID
        assert kc.clients[uuid]["serviceAccountsEnabled"] is True
        assert kc.secrets[uuid] == "broker-secret"

        writes = list(kc.writes)
        granting.reconcile_once()
        assert kc.writes == writes, "a cleared grant is not cleared again"

        granting.collect(granting.take_snapshot(), now=10_000_000.0)
        assert uuid in kc.clients, "an invalid document's client is not collected"

    def test_offered_again_the_grant_returns(self, granting, kc):
        granting.reconcile_once()
        granting.settings.offered_app_views = []
        granting.reconcile_once()
        granting.settings.offered_app_views = [VIEW]
        granting.reconcile_once()
        assert self.grant(kc) == VIEW
        assert self.outcome(granting).status == APPLIED

    def test_a_view_dropped_from_the_document_is_ungranted(
        self, granting, kc, k8s_with_principal
    ):
        granting.settings.offered_app_views = [VIEW, "other_view"]
        k8s_with_principal.add_fragment(
            principal_text(views=(VIEW, "other_view")), name="broker-keycloak"
        )
        granting.reconcile_once()
        assert self.grant(kc) == f"other_view,{VIEW}"
        k8s_with_principal.add_fragment(principal_text(), name="broker-keycloak")
        granting.reconcile_once()
        assert self.grant(kc) == VIEW
        assert self.outcome(granting).status == APPLIED

    def test_an_unparsable_document_loses_its_grant(
        self, granting, kc, k8s_with_principal
    ):
        granting.reconcile_once()
        k8s_with_principal.add_fragment("not: [valid", name="broker-keycloak")
        granting.reconcile_once()
        assert self.grant(kc) is None
        assert kc.find_client("broker") is not None

    def test_an_absent_document_keeps_its_grant_through_the_grace_period(
        self, granting, kc, k8s_with_principal
    ):
        """So an uninstall and quick reinstall does not interrupt the app."""
        granting.reconcile_once()
        k8s_with_principal.remove_fragment(name="broker-keycloak")
        granting.reconcile_once()
        assert self.grant(kc) == VIEW

    def test_a_clear_under_dry_run_writes_nothing(self, granting, kc):
        granting.reconcile_once()
        granting.settings.offered_app_views = []
        granting.settings.dry_run = True
        granting.reconcile_once()
        assert self.grant(kc) == VIEW

    def test_a_client_made_by_hand_is_not_touched(self, granting, kc):
        """Only this reconciler's clients carry a grant it manages."""
        kc.seed_client(
            {"clientId": "other", "attributes": {translate.APP_VIEWS_ATTRIBUTE: VIEW}}
        )
        granting.reconcile_once()
        assert kc.find_client("other")["attributes"] == {
            translate.APP_VIEWS_ATTRIBUTE: VIEW
        }


class TestOneWaySecretFlow:
    """Secret to Keycloak only. Never generated, never written back."""

    def test_the_client_secret_comes_from_the_kubernetes_secret(self, reconciler, kc):
        reconciler.reconcile_once()
        assert kc.secrets[next(iter(kc.clients))] == "hello-secret"

    def test_the_k8s_adapter_cannot_write_a_secret(self):
        from scout_keycloak_fragment_reconciler.k8s import Client

        surface = {n for n in dir(Client) if not n.startswith("_")}
        writers = {n for n in surface if "secret" in n} - {"get_secret"}
        assert not writers, f"a Secret write crept in: {writers}"

    def test_a_rotation_is_pushed_to_keycloak_not_pulled_from_it(
        self, reconciler, kc, k8s
    ):
        reconciler.reconcile_once()
        uuid = next(iter(kc.clients))
        k8s.add_secret("rotated")

        reconciler.reconcile_once()

        assert kc.secrets[uuid] == "rotated"
        assert "update_client:hello" in kc.writes


class TestAnUnreadableSecretNamesItsCause:
    """Only one of the ways a secretRef fails is an RBAC problem.

    The others are in the app's own chart, so an outcome that offers the same
    RBAC advice for all of them sends the author to a grant that is already
    correct.
    """

    def detail(self, reconciler) -> str:
        reconciler.reconcile_once()
        return next(
            o.detail for o in reconciler.snapshot.outcomes if o.status == FAILED
        )

    def test_an_absent_secret(self, reconciler, k8s):
        k8s.secrets.clear()
        detail = self.detail(reconciler)
        assert "no such Secret" in detail
        assert "resourceNames" not in detail

    def test_a_key_the_secret_does_not_have(self, reconciler, k8s):
        k8s.add_secret("hello-secret", key="clientSecret")
        detail = self.detail(reconciler)
        assert "no such key" in detail
        assert "clientSecret" in detail, "the keys it does have go unnamed"
        assert "resourceNames" not in detail

    def test_an_empty_value(self, reconciler, k8s):
        k8s.add_secret("")
        detail = self.detail(reconciler)
        assert "empty" in detail
        assert "resourceNames" not in detail

    def test_a_value_that_is_not_utf_8(self, reconciler, k8s):
        k8s.add_secret(b"\xff\xfe")
        detail = self.detail(reconciler)
        assert "UTF-8" in detail
        assert "resourceNames" not in detail

    def test_a_secret_the_apiserver_refused(self, reconciler, k8s):
        k8s.secret_error = ApiError(403, "forbidden")
        detail = self.detail(reconciler)
        assert "403" in detail
        assert "resourceNames" in detail, "the one case the RBAC hint is for"


class TestGarbageCollection:
    """The GC rail: absence removes, but only from a read that completed."""

    def test_a_failed_list_never_collects(self, reconciler, kc, k8s):
        reconciler.reconcile_once()
        before = dict(kc.clients)

        k8s.list_error = TransportError("connection refused")
        reconciler.reconcile_once()

        assert kc.clients == before
        assert reconciler.first_absent_at == {}

    def test_an_empty_completed_list_does_collect_after_grace(
        self, reconciler, kc, k8s
    ):
        reconciler.reconcile_once()
        k8s.remove_fragment()

        snapshot = reconciler.take_snapshot()
        reconciler.collect(snapshot, now=1000.0)
        assert kc.find_client("hello") is not None, "deleted inside the grace period"

        reconciler.collect(snapshot, now=1000.0 + 301)
        assert kc.find_client("hello") is None

    def test_a_fragment_that_comes_back_clears_the_clock(self, reconciler, kc, k8s):
        reconciler.reconcile_once()
        k8s.remove_fragment()
        reconciler.collect(reconciler.take_snapshot(), now=1000.0)
        assert "hello" in reconciler.first_absent_at

        k8s.add_fragment(fragment_text())
        k8s.add_secret("hello-secret")
        reconciler.reconcile_once()

        assert reconciler.first_absent_at == {}
        assert kc.find_client("hello") is not None

    def test_a_rename_is_an_update_not_a_delete_and_recreate(self, reconciler, kc, k8s):
        """Ownership keys on the stamp alone; GC keys on the clientId being
        unclaimed. So a fragment moving to a new ConfigMap name never opens a
        window in which the client is absent."""
        reconciler.reconcile_once()
        uuid = next(iter(kc.clients))

        k8s.remove_fragment()
        k8s.add_fragment(fragment_text(), name="hello-keycloak-v2")
        reconciler.reconcile_once()

        assert "delete_client:hello" not in kc.writes
        assert uuid in kc.clients
        assert translate.source_of(kc.clients[uuid]) == "demo/hello-keycloak-v2"

    def test_every_claimed_client_was_named_first(self, reconciler, k8s):
        """What lets the orphan check ask one question where it looks like two.

        `_read` records every clientId it parses before the spec can become a
        claim, so the named set contains the claimed set and asking about the
        claims as well would be a restatement. If that ever stops holding, the
        clause that is here stops protecting claimed clients.
        """
        k8s.add_fragment(fragment_text("second"), namespace="other", name="second")
        k8s.add_fragment(fragment_text("hello"), namespace="other", name="rival")
        k8s.add_fragment("{{{ not yaml at all", namespace="other", name="broken")
        k8s.add_fragment(
            fragment_text("third").replace(
                "https://third.scout.example.edu/auth/callback",
                "https://evil.example.com/steal",
            ),
            namespace="other",
            name="invalid",
        )

        snapshot = reconciler.take_snapshot()

        assert snapshot.claims
        assert set(snapshot.claims) <= snapshot.seen_client_ids

    def test_a_witnessed_deletion_schedules_its_own_recheck(self, reconciler):
        assert reconciler.next_deadline() is None
        reconciler.witness_deletion("demo", "hello-keycloak")
        deadline = reconciler.next_deadline()
        assert deadline is not None and 0 < deadline <= 301

    def test_resync_disabled_means_no_timer_at_all(self, settings, k8s, kc):
        """-1 must not degrade to a long timer. A periodic pass concludes a
        fragment is gone with nothing having reported it gone, which is the
        inference -1 exists to refuse, so idle has to mean parked on the
        watch."""
        settings.resync_seconds = -1
        reconciler = Reconciler(settings, k8s, kc)
        reconciler.reconcile_once()
        assert core.next_wait(reconciler) is None

        reconciler.witness_deletion("demo", "hello-keycloak")
        deadline = core.next_wait(reconciler)
        assert deadline is not None and deadline <= 301

    def test_resync_disabled_still_collects_an_edited_away_client(
        self, settings, k8s, kc
    ):
        """Dropping one client from a fragment that stays put is a MODIFIED
        event, so nothing witnesses a deletion and there is no timer behind it.
        The grace period still has to come due, which means the pass that
        started the clock has to book the wake that finishes it.

        Driven through the real scheduler: each iteration is a pass, and the
        grace clock advances by exactly the wait `next_wait` asked for. If it
        ever returns None here, the loop would park forever.
        """
        settings.resync_seconds = -1
        item = k8s.get_configmap("demo", "hello-keycloak")
        item["data"]["second.yaml"] = fragment_text("second")
        k8s.configmaps = [item]
        k8s.add_secret("second-secret", name="second-keycloak-client")
        reconciler = Reconciler(settings, k8s, kc)
        reconciler.reconcile_once()
        assert kc.find_client("second") is not None

        clock = [0.0]
        del item["data"]["second.yaml"]

        waits = []
        for _ in range(8):
            snapshot = reconciler.take_snapshot()
            reconciler.collect(snapshot, now=clock[0])
            if kc.find_client("second") is None:
                break
            wait = core.next_wait(reconciler)
            if wait is None:
                break
            waits.append(wait)
            clock[0] += wait

        assert (
            kc.find_client("second") is None
        ), f"never collected; the loop stopped after waits {waits}"
        assert kc.find_client("hello") is not None

    def test_a_refused_deletion_books_its_own_retry(self, settings, k8s, kc):
        """`next_deadline` has already consumed the wake that brought the pass
        here, so a deletion Keycloak refused has to leave a new one behind:
        with no periodic resync it is the only thing that will retry it."""
        settings.resync_seconds = -1
        settings.orphan_grace_seconds = 0
        reconciler = Reconciler(settings, k8s, kc)
        reconciler.reconcile_once()
        k8s.remove_fragment()
        kc.fail_on["delete_client"] = KeycloakError(503, "keycloak restarting")

        reconciler.collect(reconciler.take_snapshot(), now=1000.0)

        assert kc.find_client("hello") is not None
        assert "hello" in reconciler.first_absent_at
        assert core.next_wait(reconciler) is not None

    def test_a_grace_period_in_progress_books_its_own_wake(self, settings, k8s, kc):
        """The mechanism behind the above, asserted directly: a pass that
        starts an orphan's grace clock must leave a deadline behind it."""
        settings.resync_seconds = -1
        reconciler = Reconciler(settings, k8s, kc)
        reconciler.reconcile_once()
        k8s.remove_fragment()

        snapshot = reconciler.take_snapshot()
        reconciler.collect(snapshot, now=0.0)

        assert "hello" in reconciler.first_absent_at
        assert reconciler.next_deadline() is not None


class TestDriftIsAnAnomaly:
    """If a resync has to re-add a tier edge, say so loudly.

    These edges are only ever written here, so one going missing means the base
    realm's tier roles gained a `composites` key and will keep reaping every
    fragment's grant.
    """

    def test_a_first_grant_is_not_an_anomaly(self, reconciler, kc):
        reconciler.reconcile_once()
        assert reconciler.drift_repairs == 0

    def test_a_newly_declared_role_and_grant_is_not_an_anomaly(
        self, reconciler, kc, k8s
    ):
        """An ordinary fragment upgrade: a new role, granted to a tier. The
        role did not exist a moment ago, so no edge to it can have been reaped,
        and the counter that says the platform is corrupt must not move."""
        reconciler.reconcile_once()
        k8s.add_fragment(
            fragment_text()
            .replace("      - hello-admin", "      - hello-admin\n      - hello-viewer")
            .replace(
                "scout-user: [hello-user]", "scout-user: [hello-user, hello-viewer]"
            )
        )

        reconciler.reconcile_once()

        assert kc.edges("scout-user") == {"hello-user", "hello-viewer"}
        assert reconciler.drift_repairs == 0

    def test_a_reaped_edge_is_repaired_and_counted(self, reconciler, kc):
        reconciler.reconcile_once()
        # What a base-realm apply with a `composites` key would do.
        kc.composites["scout-user"].clear()

        reconciler.reconcile_once()

        assert reconciler.drift_repairs == 1
        assert kc.edges("scout-user") == {"hello-user"}


class TestArbitration:
    """clientId uniqueness across fragments, which one fragment cannot answer."""

    def test_two_unowned_claims_fail_both(self, reconciler, kc, k8s):
        k8s.add_fragment(fragment_text(), namespace="other", name="rival")
        k8s.add_secret("rival-secret", namespace="other", name="hello-keycloak-client")

        reconciler.reconcile_once()

        assert kc.writes == []
        statuses = {o.status for o in reconciler.snapshot.outcomes}
        assert statuses == {REJECTED}
        assert len(reconciler.snapshot.outcomes) == 2

    def test_the_incumbent_stamp_wins(self, reconciler, kc, k8s):
        reconciler.reconcile_once()
        before = list(kc.writes)

        k8s.add_fragment(fragment_text(), namespace="other", name="rival")
        k8s.add_secret("rival-secret", namespace="other", name="hello-keycloak-client")
        reconciler.reconcile_once()

        assert kc.writes == before, "the rival was allowed to write"
        rejected = [o for o in reconciler.snapshot.outcomes if o.status == REJECTED]
        assert len(rejected) == 1
        assert rejected[0].source == "other/rival"
        assert "demo/hello-keycloak" in rejected[0].detail

    def test_one_configmap_claiming_a_clientid_twice_names_both_documents(
        self, reconciler, kc, k8s
    ):
        """A duplicate inside one artifact is the author's to fix, and the
        cross-fragment tie-break cannot resolve it: its tie-breaker is which
        source owns the client, which says nothing about which of that source's
        documents should win. So it must be reported, not silently resolved by
        sort order -- and each rejection needs its own document label, or the
        two outcomes collide as one metric series."""
        item = k8s.get_configmap("demo", "hello-keycloak")
        item["data"]["dupe.yaml"] = fragment_text()
        k8s.configmaps = [item]

        reconciler.reconcile_once()

        assert kc.writes == []
        rejected = [o for o in reconciler.snapshot.outcomes if o.status == REJECTED]
        assert len(rejected) == 2
        assert {o.document for o in rejected} == {"dupe.yaml", "fragment.yaml"}
        for outcome in rejected:
            others = {"dupe.yaml", "fragment.yaml"} - {outcome.document}
            assert others.pop() in outcome.detail

    def test_an_owners_own_duplicate_does_not_hand_its_client_to_a_rival(
        self, reconciler, kc, k8s
    ):
        """Incumbency is settled before any claim is dropped. Otherwise a
        mistake inside the owning artifact -- a chart rendering the fragment
        twice -- leaves a rival as the only claimant standing, and the rival's
        representation is written over the owner's client, credential and all.
        """
        reconciler.reconcile_once()
        k8s.add_fragment(fragment_text(), namespace="other", name="rival")
        k8s.add_secret("rival-secret", namespace="other", name="hello-keycloak-client")
        reconciler.reconcile_once()

        item = k8s.get_configmap("demo", "hello-keycloak")
        item["data"]["dupe.yaml"] = fragment_text()
        reconciler.reconcile_once()

        live = kc.find_client("hello")
        assert translate.source_of(live) == "demo/hello-keycloak"
        assert kc.client_secret(live["id"]) == "hello-secret"
        assert "update_client:hello" not in kc.writes

    def test_a_duplicate_does_not_block_another_fragments_claim(
        self, reconciler, kc, k8s
    ):
        """The disqualified source is out of contention, so a well-formed rival
        is then the only claimant and applies normally."""
        item = k8s.get_configmap("demo", "hello-keycloak")
        item["data"]["dupe.yaml"] = fragment_text()
        k8s.configmaps = [item]
        k8s.add_fragment(fragment_text(), namespace="other", name="rival")
        k8s.add_secret("rival-secret", namespace="other", name="hello-keycloak-client")

        reconciler.reconcile_once()

        applied = [o for o in reconciler.snapshot.outcomes if o.status == APPLIED]
        assert [o.source for o in applied] == ["other/rival"]


class TestDryRun:
    def test_dry_run_performs_no_writes(self, settings, k8s, kc):
        settings.dry_run = True
        reconciler = Reconciler(settings, k8s, kc)
        reconciler.reconcile_once()
        assert kc.writes == []
        assert kc.clients == {}


class TestTheLabelIsTheOptIn:
    """Discovery is a labelled LIST, so an unlabelled ConfigMap is invisible.

    The label is how an app volunteers a fragment. A ConfigMap that merely
    happens to hold fragment YAML has not volunteered one, and reconciling it
    would let anything that can write a ConfigMap in a watched namespace name a
    client and a grant.
    """

    def test_an_unlabelled_configmap_is_not_reconciled(self, settings, k8s, kc):
        k8s.add_fragment(fragment_text("elsewhere"), name="unlabelled", labelled=False)
        k8s.add_secret("elsewhere-secret", name="elsewhere-keycloak-client")
        reconciler = Reconciler(settings, k8s, kc)

        reconciler.reconcile_once()

        assert kc.find_client("elsewhere") is None
        assert kc.find_client("hello") is not None, "the labelled one was skipped too"


class TestNamespaceAllowlist:
    def test_a_fragment_outside_the_allowlist_is_not_read(self, settings, k8s, kc):
        settings.watched_namespaces = ["demo"]
        k8s.add_fragment(fragment_text("elsewhere"), namespace="nope", name="x")
        reconciler = Reconciler(settings, k8s, kc)

        reconciler.reconcile_once()

        assert {c["clientId"] for c in kc.clients.values()} == {"hello"}

    def test_emptying_the_allowlist_orphans_nothing(self, settings, k8s, kc):
        """Empty is the chart's default, so this is the state a values file
        that stops setting `watchedNamespaces` falls into. Reading nothing
        must not read as everything having been deleted -- that would take out
        every fragment client in the realm on a config edit."""
        reconciler = Reconciler(settings, k8s, kc)
        reconciler.reconcile_once()
        settings.watched_namespaces = []

        for _ in range(3):
            snapshot = reconciler.take_snapshot()
            reconciler.collect(snapshot, now=1_000_000.0)

        assert kc.find_client("hello") is not None
        assert not [w for w in kc.writes if w.startswith("delete_client")]

    def test_an_unwatched_namespace_does_not_orphan_its_client(self, settings, k8s, kc):
        """Narrowing the allowlist must not read as the fragments it stops
        covering having been deleted. Once non-empty the allowlist is
        documented as a read filter, so an operator trimming it to reduce API
        reads would otherwise delete the Keycloak clients of every app outside
        the new scope."""
        reconciler = Reconciler(settings, k8s, kc)
        reconciler.reconcile_once()
        settings.watched_namespaces = ["somewhere-else"]

        # Well past any grace period: the client is not a candidate at all, so
        # no amount of waiting turns it into one.
        for _ in range(3):
            snapshot = reconciler.take_snapshot()
            reconciler.collect(snapshot, now=1_000_000.0)

        assert kc.find_client("hello") is not None
        assert "hello" not in reconciler.first_absent_at
        assert not [w for w in kc.writes if w.startswith("delete_client")]

    def test_narrowing_the_allowlist_still_collects_what_it_covers(
        self, settings, k8s, kc
    ):
        """The scope check must not disable GC for the namespaces still in it,
        or the fix for the above would trade one silent failure for another."""
        reconciler = Reconciler(settings, k8s, kc)
        reconciler.reconcile_once()
        settings.watched_namespaces = ["demo"]
        k8s.remove_fragment()

        snapshot = reconciler.take_snapshot()
        reconciler.collect(snapshot, now=0.0)
        reconciler.collect(snapshot, now=settings.orphan_grace_seconds + 1)

        assert kc.find_client("hello") is None


@pytest.mark.parametrize(
    "op",
    [
        "find_client",
        "list_clients",
        "client_roles",
        "protocol_mappers",
        "tier_edges_for_client",
    ],
)
def test_a_keycloak_read_failure_never_ends_the_pass(settings, k8s, kc, op):
    from scout_keycloak_fragment_reconciler.keycloak import KeycloakError

    kc.fail_on[op] = KeycloakError(500, "boom")
    reconciler = Reconciler(settings, k8s, kc)
    # No exception escapes: a bad pass must not end the loop, because the
    # clients already in the realm keep working and the next pass is a fresh
    # read.
    reconciler.reconcile_once()


def test_a_kubernetes_list_failure_is_not_an_empty_realm(settings, kc):
    from conftest import FakeK8s

    k8s = FakeK8s()
    k8s.list_error = ApiError(403, "forbidden")
    reconciler = Reconciler(settings, k8s, kc)
    snapshot = reconciler.take_snapshot()
    assert snapshot.complete is False
    reconciler.collect(snapshot, now=1e9)
    assert kc.writes == []


class TestThePublishedSnapshotKeepsOnlyWhatItNeeds:
    """The snapshot outlives its pass, so it holds no fragment bodies.

    `self.snapshot` is pinned until the next completed pass, and under
    `resync_seconds: -1` that pass may never come. Everything the surviving
    copy is for -- naming an Event's involved object, and knowing which sources
    were present -- is metadata.
    """

    def test_the_fragment_body_is_not_retained(self, reconciler, k8s):
        item = k8s.get_configmap("demo", "hello-keycloak")
        item["metadata"]["annotations"] = {
            "kubectl.kubernetes.io/last-applied-configuration": "{...the whole thing}"
        }
        k8s.configmaps = [item]

        reconciler.reconcile_once()

        pinned = reconciler.snapshot.objects["demo/hello-keycloak"]
        assert "data" not in pinned
        assert "annotations" not in pinned["metadata"]

    def test_an_event_still_names_the_object_it_reports_on(self, reconciler, k8s):
        """What the trimmed copy has to be enough for."""
        reconciler.reconcile_once()

        meta = k8s.events[0]["involved"]["metadata"]
        assert meta["name"] == "hello-keycloak"
        assert meta["namespace"] == "demo"
        assert meta["uid"] == "uid-demo-hello-keycloak"
        assert meta["resourceVersion"] == "1"


class TestEventsMarkTransitions:
    """A change is a new Event. A persisting error folds into its Event every
    pass, so it outlives one Event TTL; "applied" is reported once."""

    def test_a_steady_state_reports_once(self, reconciler, k8s):
        reconciler.reconcile_once()
        assert k8s.reasons() == ["FragmentApplied"]
        reconciler.reconcile_once()
        reconciler.reconcile_once()
        assert k8s.reasons() == ["FragmentApplied"], "reported a heartbeat"
        assert k8s.events[0]["count"] == 1, "reported a heartbeat"

    def test_breaking_reports_again(self, reconciler, k8s):
        reconciler.reconcile_once()
        k8s.add_fragment("this: is not a fragment")
        reconciler.reconcile_once()
        assert k8s.reasons() == ["FragmentApplied", "FragmentInvalid"]

    def test_staying_broken_repeats_into_the_same_event(self, reconciler, k8s):
        k8s.add_fragment("this: is not a fragment")
        reconciler.reconcile_once()
        reconciler.reconcile_once()
        reconciler.reconcile_once()
        assert k8s.reasons() == ["FragmentInvalid"]
        assert k8s.events[0]["count"] == 3

    def test_an_expired_error_event_is_started_again(self, reconciler, k8s):
        k8s.add_fragment("this: is not a fragment")
        reconciler.reconcile_once()
        k8s.expire_events()
        reconciler.reconcile_once()
        reconciler.reconcile_once()
        assert k8s.reasons() == ["FragmentInvalid", "FragmentInvalid"]
        assert k8s.events[1]["count"] == 2

    def test_a_lost_repeat_keeps_its_event(self, reconciler, k8s):
        """Both the repeat and its fallback fail: the next pass must still
        count into the original Event rather than forget it."""
        k8s.add_fragment("this: is not a fragment")
        reconciler.reconcile_once()
        k8s.emit_failures = 2
        reconciler.reconcile_once()
        reconciler.reconcile_once()
        assert k8s.reasons() == ["FragmentInvalid"]
        assert k8s.events[0]["count"] == 2

    def test_recovering_reports_again(self, reconciler, k8s):
        reconciler.reconcile_once()
        k8s.add_fragment("this: is not a fragment")
        reconciler.reconcile_once()
        k8s.add_fragment(fragment_text())
        reconciler.reconcile_once()
        assert k8s.reasons() == [
            "FragmentApplied",
            "FragmentInvalid",
            "FragmentApplied",
        ]

    def test_a_report_that_never_landed_is_made_again(self, reconciler, k8s):
        """An Event is the only reporting channel, and emitting one swallows
        its own failure, so a report that did not land must not be remembered
        as reported: the change-only gate would then suppress it for as long as
        the outcome stays the same, which for a broken fragment is forever."""
        reconciler.reconcile_once()
        k8s.secrets.clear()
        k8s.emit_failures = 1

        reconciler.reconcile_once()
        assert "FragmentFailed" not in k8s.reasons()
        attempts = k8s.emit_attempts

        reconciler.reconcile_once()

        assert k8s.emit_attempts > attempts, "the lost report was never retried"
        assert "FragmentFailed" in k8s.reasons()

    def test_an_incomplete_read_publishes_nothing(self, reconciler, k8s):
        """One failed LIST must not become "every fragment is gone" to the
        metrics, nor clear the report state and re-emit the lot on recovery."""
        reconciler.reconcile_once()
        applied = 'clients{state="applied"} 1.0'
        assert applied in metrics.render(reconciler)
        reported = dict(reconciler._reported)

        k8s.list_error = TransportError("connection refused")
        reconciler.reconcile_once()

        assert applied in metrics.render(reconciler)
        assert reconciler._reported == reported

        k8s.list_error = None
        reconciler.reconcile_once()

        assert k8s.reasons() == ["FragmentApplied"]

    def test_a_changed_message_reports_again(self, reconciler, k8s):
        """Same status, different reason -- an author fixing one problem and
        hitting the next should see the new one."""
        k8s.add_fragment("apiVersion: nope/v1\nkind: KeycloakFragment")
        reconciler.reconcile_once()
        k8s.add_fragment("also: not a fragment")
        reconciler.reconcile_once()
        assert k8s.reasons() == ["FragmentInvalid", "FragmentInvalid"]
        assert len({e["message"] for e in k8s.events}) == 2
