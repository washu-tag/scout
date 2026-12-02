"""The app principal contract: a Pluggable App acting as itself (ADR 0048).

An AppPrincipal document asks for a client-credentials client with no login,
which reads through Trino the app views it names and nothing else. Scout decides
the rest: the flows, the token's audience and lifespan, and that the client has
no roles or mappers. Each view must be one the site offers.
"""

from __future__ import annotations

from collections.abc import Collection
from typing import Annotated

from pydantic import BaseModel, ConfigDict, Field, model_validator

from . import contract
from .contract import FragmentError, SecretRef

KIND = "AppPrincipal"

# Lowercase, because Keycloak lowercases the service-account username that
# becomes the principal's Trino identity.
CLIENT_ID_PATTERN = r"^[a-z0-9][a-z0-9._-]{0,62}$"

# An app view's name, as the transformer publishes it in Trino.
APP_VIEW_NAME_PATTERN = r"^[a-z][a-z0-9_]{0,62}$"

# Offers every app view. View names are lowercase, so none can be this.
OFFER_ALL = "ALL"

ClientId = Annotated[str, Field(pattern=CLIENT_ID_PATTERN)]
AppViewName = Annotated[str, Field(pattern=APP_VIEW_NAME_PATTERN)]


class AppPrincipal(BaseModel):
    model_config = ConfigDict(extra="forbid")

    api_version: str = Field(alias="apiVersion")
    kind: str
    client_id: ClientId = Field(alias="clientId")
    description: str = Field("", max_length=512)
    secret_ref: SecretRef = Field(alias="secretRef")
    app_views: list[AppViewName] = Field(alias="appViews", min_length=1)

    @model_validator(mode="after")
    def _check_app_views_unique(self) -> AppPrincipal:
        if len(set(self.app_views)) != len(self.app_views):
            raise ValueError("appViews contains duplicates")
        return self


def check_site_rules(
    principal: AppPrincipal, *, offered_app_views: Collection[str] = ()
) -> None:
    if OFFER_ALL in offered_app_views:
        return
    for view in principal.app_views:
        if view not in offered_app_views:
            offered = ", ".join(sorted(offered_app_views)) or "none"
            raise FragmentError(
                f"appViews names {view!r}, which this site does not offer "
                f"(offered: {offered})"
            )


def parse(text: str) -> AppPrincipal:
    return from_mapping(contract.load(text))


def from_mapping(raw: dict) -> AppPrincipal:
    return contract.validate(AppPrincipal, raw, KIND)
