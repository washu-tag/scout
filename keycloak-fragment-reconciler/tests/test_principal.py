"""The AppPrincipal contract, and how a document of either kind is read."""

from __future__ import annotations

import pytest
from conftest import fragment_text, principal_text

from scout_keycloak_fragment_reconciler.contract import API_VERSION, FragmentError
from scout_keycloak_fragment_reconciler.core import parse
from scout_keycloak_fragment_reconciler.fragment import Fragment
from scout_keycloak_fragment_reconciler.principal import (
    AppPrincipal,
    check_site_rules,
)
from scout_keycloak_fragment_reconciler.principal import parse as parse_principal


def with_line(old: str, new: str) -> str:
    text = principal_text()
    assert old in text
    return text.replace(old, new)


class TestTheContract:
    def test_the_fixture_parses(self):
        spec = parse_principal(principal_text())
        assert spec.client_id == "broker"
        assert spec.app_views == ["patient_id_links"]
        assert spec.secret_ref.name == "broker-keycloak-principal"
        assert spec.secret_ref.key == "client-secret"

    @pytest.mark.parametrize("client_id", ["Broker", "broker@demo", "-broker", ""])
    def test_a_client_id_is_lowercase_and_plain(self, client_id):
        """Keycloak lowercases the service-account username Trino reads."""
        with pytest.raises(FragmentError, match="clientId"):
            parse_principal(with_line("clientId: broker", f"clientId: '{client_id}'"))

    def test_at_least_one_view(self):
        with pytest.raises(FragmentError, match="appViews"):
            parse_principal(with_line("appViews: [patient_id_links]", "appViews: []"))

    def test_views_are_required(self):
        with pytest.raises(FragmentError, match="appViews"):
            parse_principal(with_line("appViews: [patient_id_links]", ""))

    @pytest.mark.parametrize("view", ["default.reports", "Reports", "1view"])
    def test_a_view_is_a_bare_view_name(self, view):
        with pytest.raises(FragmentError, match="appViews"):
            parse_principal(
                with_line("appViews: [patient_id_links]", f"appViews: ['{view}']")
            )

    def test_views_are_unique(self):
        with pytest.raises(FragmentError, match="duplicates"):
            parse_principal(
                with_line(
                    "appViews: [patient_id_links]",
                    "appViews: [patient_id_links, patient_id_links]",
                )
            )

    @pytest.mark.parametrize(
        "line",
        ["queryTrino: true", "roles: [admin]", "redirectUris: [https://x]"],
    )
    def test_unknown_fields_are_refused(self, line):
        with pytest.raises(FragmentError, match="Extra inputs"):
            parse_principal(principal_text() + line + "\n")


class TestSiteRules:
    def test_an_offered_view_passes(self):
        check_site_rules(
            parse_principal(principal_text()), offered_app_views=["patient_id_links"]
        )

    def test_all_offers_any_view(self):
        check_site_rules(parse_principal(principal_text()), offered_app_views=["ALL"])

    def test_an_unoffered_view_names_the_offer(self):
        with pytest.raises(FragmentError, match=r"\(offered: none\)"):
            check_site_rules(parse_principal(principal_text()), offered_app_views=[])


class TestKinds:
    def test_each_kind_reads_as_its_own_model(self):
        assert isinstance(parse(principal_text()), AppPrincipal)
        assert isinstance(parse(fragment_text()), Fragment)

    @pytest.mark.parametrize("kind", ["Something", "[AppPrincipal]", "{a: b}"])
    def test_an_unknown_kind_names_the_known_ones(self, kind):
        text = f"apiVersion: {API_VERSION}\nkind: {kind}\n"
        with pytest.raises(FragmentError, match="AppPrincipal, KeycloakFragment"):
            parse(text)

    def test_the_api_version_is_checked_before_the_kind(self):
        text = principal_text().replace(API_VERSION, "keycloak.scout.xnat.org/v9")
        with pytest.raises(FragmentError, match="apiVersion"):
            parse(text)

    def test_a_principal_is_not_a_fragment(self):
        """A kind-specific reader refuses the other kind rather than misreading it."""
        with pytest.raises(FragmentError, match="is not AppPrincipal"):
            parse_principal(fragment_text())
