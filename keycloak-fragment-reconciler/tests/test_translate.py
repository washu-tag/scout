"""What a fragment becomes, pinned to a file.

`translate` is the module a Keycloak upgrade churns, so an exact record of the
representations we send is worth having. No Kubernetes, no Keycloak, no loop.

Regenerate with `PYTEST_GOLDEN_UPDATE=1 pytest tests/test_translate.py`, and
read the diff -- an unexplained change here changes what every app's client
looks like.
"""

from __future__ import annotations

import json
import os
from pathlib import Path

import pytest
from conftest import HOSTNAME, fragment_text, principal_text, with_fields

from scout_keycloak_fragment_reconciler import translate
from scout_keycloak_fragment_reconciler.fragment import parse, principal_client_id

GOLDEN = Path(__file__).parent / "golden"

# Copied from the base realm's own clients. A failure here after a realm edit
# means a fragment's client and a hand-written one have diverged on scopes.
REALM_DEFAULT_SCOPES = ["web-origins", "acr", "profile", "roles", "basic", "email"]
REALM_OPTIONAL_SCOPES = ["address", "phone", "organization", "offline_access"]

# Every field a fragment must carry, and not one more.
MINIMAL = f"""
apiVersion: keycloak.scout.xnat.org/v1alpha1
kind: KeycloakFragment
clients:
  - clientId: minimal
    displayName: Minimal
    appUrl: https://minimal.{HOSTNAME}
    redirectUris: [https://minimal.{HOSTNAME}/cb]
    secretRef: {{name: minimal-secret}}
"""


def rendered(text: str, *, source: str = "demo/hello-keycloak") -> dict:
    spec = parse(text).clients[0]
    return {
        "client": translate.client_representation(
            spec, secret="REDACTED", source=source
        ),
        "roles": translate.role_representations(spec),
        "protocolMappers": translate.protocol_mappers(spec),
        "tierEdges": translate.tier_edges(spec),
    }


def rendered_principal(text: str | None = None, *, namespace: str = "demo") -> dict:
    spec = parse(text or principal_text()).principals[0]
    return {
        "client": translate.representation(
            spec,
            client_id=principal_client_id(namespace, spec.name),
            secret="REDACTED",
            source=f"{namespace}/broker-keycloak",
            token_lifespan=14400,
        ),
        "roles": translate.role_representations(spec),
        "protocolMappers": translate.protocol_mappers(spec),
        "tierEdges": translate.tier_edges(spec),
        "capabilityScopes": translate.capability_scopes(spec),
    }


def assert_golden(name: str, actual: dict) -> None:
    path = GOLDEN / f"{name}.json"
    serialized = json.dumps(actual, indent=2, sort_keys=True) + "\n"
    if os.environ.get("PYTEST_GOLDEN_UPDATE"):
        path.parent.mkdir(exist_ok=True)
        path.write_text(serialized, encoding="utf-8")
        pytest.skip(f"updated {path.name}")
    assert path.exists(), f"missing golden file {path}; run with PYTEST_GOLDEN_UPDATE=1"
    assert json.loads(serialized) == json.loads(path.read_text(encoding="utf-8"))


class TestGolden:
    def test_hello_scout(self):
        assert_golden("hello-scout", rendered(fragment_text()))

    def test_minimal(self):
        assert_golden("minimal", rendered(MINIMAL))

    def test_principal(self):
        assert_golden("principal", rendered_principal())


class TestPrincipal:
    """A principal is the shape of the base realm's Trino service principals:
    a service account and nothing a browser or a user can reach."""

    def test_only_the_client_credentials_grant(self):
        client = rendered_principal()["client"]
        assert client["serviceAccountsEnabled"] is True
        assert client["standardFlowEnabled"] is False
        assert client["implicitFlowEnabled"] is False
        assert client["directAccessGrantsEnabled"] is False
        assert client["publicClient"] is False
        assert client["fullScopeAllowed"] is False
        assert client["redirectUris"] == []
        assert client["webOrigins"] == []
        assert client["attributes"][translate.TOKEN_EXCHANGE_ATTRIBUTE] == "false"

    def test_the_client_id_is_built_from_the_namespace(self):
        client = rendered_principal(namespace="subject-broker")["client"]
        assert client["clientId"] == "broker@subject-broker"

    def test_the_token_lifespan_is_the_trino_service_principals(self):
        client = rendered_principal()["client"]
        assert client["attributes"][translate.TOKEN_LIFESPAN_ATTRIBUTE] == "14400"

    def test_no_roles_no_mappers_no_grants(self):
        out = rendered_principal()
        assert out["roles"] == []
        assert out["protocolMappers"] == []
        assert out["tierEdges"] == {}

    def test_trino_comes_as_an_optional_scope(self):
        out = rendered_principal()
        assert out["capabilityScopes"] == [("queryTrino", translate.TRINO_SCOPE, True)]
        assert translate.TRINO_SCOPE not in out["client"]["defaultClientScopes"]

    def test_the_scope_sets_match_the_base_realm(self):
        client = rendered_principal()["client"]
        assert client["defaultClientScopes"] == REALM_DEFAULT_SCOPES
        assert client["optionalClientScopes"] == REALM_OPTIONAL_SCOPES

    def test_a_client_has_no_trino_capability(self):
        """A client reaches Trino as its users, through an offered scope."""
        spec = parse(fragment_text()).clients[0]
        assert translate.capability_scopes(spec) == [
            ("sendNotifications", translate.NOTIFICATIONS_SCOPE, False)
        ]


class TestScoutDecidesNotTheApp:
    """The fields a fragment has no syntax for, asserted rather than assumed."""

    def test_the_closed_capability_set(self):
        client = rendered(fragment_text())["client"]
        assert client["fullScopeAllowed"] is False
        assert client["publicClient"] is False
        assert client["implicitFlowEnabled"] is False
        assert client["directAccessGrantsEnabled"] is False
        assert client["serviceAccountsEnabled"] is False
        assert client["standardFlowEnabled"] is True

    def test_send_notifications_turns_on_only_the_service_account(self):
        plain = rendered(fragment_text())["client"]
        sender = rendered(with_fields("    sendNotifications: true"))["client"]
        assert sender["serviceAccountsEnabled"] is True
        changed = {k for k in plain if plain[k] != sender[k]}
        assert changed == {"serviceAccountsEnabled"}
        assert translate.NOTIFICATIONS_SCOPE not in sender["defaultClientScopes"]

    def test_the_scope_sets_match_the_base_realm(self):
        client = rendered(fragment_text())["client"]
        assert client["defaultClientScopes"] == REALM_DEFAULT_SCOPES
        assert client["optionalClientScopes"] == REALM_OPTIONAL_SCOPES

    def test_the_role_mapper_matches_the_realms_own(self):
        mapper = rendered(fragment_text())["protocolMappers"][0]
        assert mapper["protocolMapper"] == "oidc-usermodel-client-role-mapper"
        assert mapper["config"] == {
            "usermodel.clientRoleMapping.clientId": "hello",
            "claim.name": "groups",
            "multivalued": "true",
            "jsonType.label": "String",
            "id.token.claim": "true",
            "access.token.claim": "true",
            "userinfo.token.claim": "true",
            "introspection.token.claim": "true",
        }

    def test_pkce_s256_is_unconditional(self):
        """No fragment can turn this off, including the minimal one."""
        for text in (fragment_text(), MINIMAL):
            client = rendered(text)["client"]
            assert client["attributes"]["pkce.code.challenge.method"] == "S256"

    def test_no_self_scope_mapping_is_produced(self):
        """A client's own roles reach its own token under `fullScopeAllowed:
        false` without one, so there is one fewer object to own."""
        assert "scopeMappings" not in rendered(fragment_text())
        surface = {n for n in dir(translate) if not n.startswith("_")}
        assert not [n for n in surface if "scope_mapping" in n]


class TestStamp:
    def test_the_stamp_and_the_source_are_both_set(self):
        client = rendered(fragment_text(), source="ns/cm")["client"]
        assert client["attributes"][translate.STAMP_ATTRIBUTE] == "true"
        assert client["attributes"][translate.SOURCE_ATTRIBUTE] == "ns/cm"

    def test_ownership_reads_the_stamp_alone(self):
        """Not the source, which is what makes a rename an update."""
        moved = {"attributes": {translate.STAMP_ATTRIBUTE: "true"}}
        assert translate.is_ours(moved)
        assert translate.source_of(moved) == ""

    def test_an_unstamped_client_is_never_ours(self):
        assert not translate.is_ours({})
        assert not translate.is_ours({"attributes": {}})
        assert not translate.is_ours({"attributes": {"owner": "the base realm"}})
        # Not a boolean coercion: only the exact string counts.
        assert not translate.is_ours(
            {"attributes": {translate.STAMP_ATTRIBUTE: "false"}}
        )


class TestDrift:
    def test_identical_is_no_drift(self):
        client = rendered(fragment_text())["client"]
        assert translate.client_drift(client, client) == []

    def test_unmanaged_keycloak_fields_are_not_drift(self):
        """Keycloak returns ids, timestamps, and defaults it filled in.
        Comparing those would make every pass a write."""
        desired = rendered(fragment_text())["client"]
        live = {
            **desired,
            "id": "some-uuid",
            "nodeReRegistrationTimeout": -1,
            "surrogateAuthRequired": False,
            "authenticationFlowBindingOverrides": {},
        }
        assert translate.client_drift(live, desired) == []

    def test_a_changed_redirect_uri_is_drift(self):
        desired = rendered(fragment_text())["client"]
        live = {**desired, "redirectUris": ["https://elsewhere.example.edu/cb"]}
        assert "redirectUris" in translate.client_drift(live, desired)

    def test_full_scope_turned_on_out_of_band_is_drift(self):
        desired = rendered(fragment_text())["client"]
        live = {**desired, "fullScopeAllowed": True}
        assert "fullScopeAllowed" in translate.client_drift(live, desired)

    @pytest.mark.parametrize(
        "field, tampered",
        [
            ("clientAuthenticatorType", "client-jwt"),
            ("bearerOnly", True),
            ("consentRequired", True),
        ],
    )
    def test_how_the_client_authenticates_and_consents_is_drift(self, field, tampered):
        """Each of these breaks login or the app's `client_secret` auth while
        leaving the secret itself intact, so nothing else would notice."""
        desired = rendered(fragment_text())["client"]
        assert field in desired
        live = {**desired, field: tampered}
        assert field in translate.client_drift(live, desired)

    def test_a_lost_stamp_is_drift(self):
        desired = rendered(fragment_text())["client"]
        live = {**desired, "attributes": {}}
        drift = translate.client_drift(live, desired)
        assert f"attributes.{translate.STAMP_ATTRIBUTE}" in drift

    def test_merging_attributes_keeps_what_we_do_not_manage(self):
        desired = rendered(fragment_text())["client"]
        live = {"attributes": {"some.operator.note": "keep me"}}
        merged = translate.merged_attributes(live, desired)
        assert merged["some.operator.note"] == "keep me"
        assert merged[translate.STAMP_ATTRIBUTE] == "true"

    def test_an_attribute_the_representation_does_not_set_is_not_drift(self):
        """An operator's lifespan on a client is theirs: comparing it would
        rewrite the client every pass and never converge."""
        desired = rendered(fragment_text())["client"]
        live = {
            **desired,
            "attributes": {
                **desired["attributes"],
                translate.TOKEN_LIFESPAN_ATTRIBUTE: "60",
            },
        }
        assert translate.client_drift(live, desired) == []

    def test_a_principals_lifespan_is_drift(self):
        desired = rendered_principal()["client"]
        live = {
            **desired,
            "attributes": {
                **desired["attributes"],
                translate.TOKEN_LIFESPAN_ATTRIBUTE: "60",
            },
        }
        assert translate.client_drift(live, desired) == [
            f"attributes.{translate.TOKEN_LIFESPAN_ATTRIBUTE}"
        ]

    @pytest.mark.parametrize("field", ["defaultClientScopes", "optionalClientScopes"])
    def test_client_scopes_are_not_drift(self, field):
        """Keycloak applies the scope lists on create and ignores them on
        update, so managing them would detect drift it could never repair and
        rewrite the client on every pass forever."""
        desired = rendered(fragment_text())["client"]
        live = {**desired, field: ["profile"]}
        assert translate.client_drift(live, desired) == []
        assert field not in translate.MANAGED_FIELDS


class TestWebOrigins:
    """`webOrigins` is matched against a browser's `Origin` header, which is an
    origin and never carries a path. Keycloak validates redirect URIs but not
    web origins, so a URL here is accepted and then silently never matches."""

    @pytest.mark.parametrize(
        "app_url, expected",
        [
            (f"https://app.{HOSTNAME}", f"https://app.{HOSTNAME}"),
            (f"https://app.{HOSTNAME}/", f"https://app.{HOSTNAME}"),
            (f"https://app.{HOSTNAME}/deep/path", f"https://app.{HOSTNAME}"),
            (f"https://app.{HOSTNAME}:8443/x", f"https://app.{HOSTNAME}:8443"),
        ],
    )
    def test_the_origin_is_derived_from_the_app_url(self, app_url, expected):
        text = MINIMAL.replace(f"https://minimal.{HOSTNAME}\n", f"{app_url}\n")
        client = rendered(text)["client"]
        assert client["webOrigins"] == [expected]

    def test_the_post_logout_redirect_keeps_the_full_url(self):
        """Unlike an origin, a post-logout redirect is matched as a URI and the
        app controls both sides, so the path belongs there."""
        app_url = f"https://app.{HOSTNAME}/deep/path"
        text = MINIMAL.replace(f"https://minimal.{HOSTNAME}\n", f"{app_url}\n")
        client = rendered(text)["client"]
        assert client["attributes"]["post.logout.redirect.uris"] == app_url


class TestMapperDrift:
    def test_absent_is_written(self):
        desired = rendered(fragment_text())["protocolMappers"]
        write, delete = translate.mapper_drift([], desired)
        assert [m["name"] for m in write] == ["client-roles"]
        assert delete == []

    def test_identical_is_left_alone(self):
        desired = rendered(fragment_text())["protocolMappers"]
        live = [{**desired[0], "id": "m1"}]
        assert translate.mapper_drift(live, desired) == ([], [])

    def test_a_changed_config_is_updated_in_place(self):
        desired = rendered(fragment_text())["protocolMappers"]
        live = [
            {
                **desired[0],
                "id": "m1",
                "config": {**desired[0]["config"], "claim.name": "tampered"},
            }
        ]
        write, delete = translate.mapper_drift(live, desired)
        assert write[0]["id"] == "m1"
        assert delete == []

    @pytest.mark.parametrize(
        "field, tampered",
        [
            ("protocolMapper", "oidc-hardcoded-claim-mapper"),
            ("protocol", "saml"),
            ("consentRequired", True),
        ],
    )
    def test_a_changed_mapper_field_is_updated_in_place(self, field, tampered):
        """A mapper whose type changed keeps its name and its config while
        putting nothing in the token, so `config` alone is not the comparison."""
        desired = rendered(fragment_text())["protocolMappers"]
        live = [{**desired[0], "id": "m1", field: tampered}]
        write, delete = translate.mapper_drift(live, desired)
        assert [m["id"] for m in write] == ["m1"]
        assert delete == []

    def test_an_undeclared_mapper_on_our_client_is_removed(self):
        """Safe because the client exists only because of this fragment."""
        desired = rendered(fragment_text())["protocolMappers"]
        live = [{**desired[0], "id": "m1"}, {"name": "sneaky-audience", "id": "m2"}]
        write, delete = translate.mapper_drift(live, desired)
        assert write == []
        assert delete == ["sneaky-audience"]
