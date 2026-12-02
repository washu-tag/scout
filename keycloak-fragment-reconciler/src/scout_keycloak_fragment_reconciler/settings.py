"""Process configuration, read from the environment as Settings is built."""

import re
from typing import Annotated

from pydantic import Field, ValidationError, field_validator
from pydantic_settings import BaseSettings, NoDecode, SettingsConfigDict

from .principal import APP_VIEW_NAME_PATTERN, OFFER_ALL
from .translate import (
    DEFAULT_CLIENT_SCOPES,
    NOTIFICATIONS_SCOPE,
    OPTIONAL_CLIENT_SCOPES,
)

ENV_PREFIX = "KEYCLOAK_FRAGMENT_RECONCILER_"

FRAGMENT_LABEL = "keycloak.scout.xnat.org/fragment"

# Kubernetes namespace names are lowercase, so this cannot collide with one.
WATCH_ALL = "ALL"

# pydantic-settings JSON-decodes list-typed fields out of the environment;
# these take the comma-separated form a Helm template renders instead.
CommaList = Annotated[list[str], NoDecode]


class Settings(BaseSettings):
    # Ignored, not forbidden: the chart also sets _LOG_LEVEL, which main reads
    # before settings exist.
    model_config = SettingsConfigDict(env_prefix=ENV_PREFIX, extra="ignore")

    # --- Keycloak -------------------------------------------------------
    keycloak_url: str = "http://keycloak-service:8080"
    realm: str = "scout"
    client_id: str = "fragment_reconciler_svc"
    # A path, not the value. The credential arrives as a mounted Secret, which
    # kubelet rewrites in place when it rotates; an env var would hold whatever
    # the pod started with until something rolled it.
    client_secret_file: str = ""

    # --- What a fragment may ask for ------------------------------------
    # An allowlist, not any realm role: a fragment naming `default-roles-scout`
    # would otherwise hand its role to every user in the realm.
    tier_roles: CommaList = ["scout-user", "scout-admin"]
    # Redirect URIs and app URLs must sit under this host, or a fragment's
    # client becomes a token-exfiltration redirect.
    server_hostname: str = ""
    # Realm client scopes a fragment's `clientScopes` may name. An allowlist,
    # not any realm scope: a scope can carry another service's audience and
    # roles, and the base realm may gain new ones at any time.
    offered_client_scopes: CommaList = []
    # App views an app principal may name, offered to every app the same way
    # (ADR 0048): view names, or the lone `OFFER_ALL`. Empty means none.
    offered_app_views: CommaList = []

    # --- Discovery ------------------------------------------------------
    fragment_label: str = FRAGMENT_LABEL
    # Namespace names, or the lone `WATCH_ALL`. Empty means none, so an
    # unconfigured install reconciles nothing rather than everything.
    watched_namespaces: CommaList = []

    # --- Timing ---------------------------------------------------------
    # Drift repair for what nothing reports: a rotated credential, an
    # admin-console edit, a reaped tier edge. Non-positive parks on the watch.
    resync_seconds: int = Field(default=300, ge=-1)
    # Absence tolerated before a fragment's client is deleted. Held in memory,
    # so a restart restarts the clock -- a floor, not a guarantee.
    orphan_grace_seconds: int = Field(default=300, ge=0)
    # A watch fires once per object written, so a burst lands together.
    debounce_seconds: float = Field(default=2.0, ge=0)

    # --- Process --------------------------------------------------------
    # The probes hit a fixed containerPort, and the pod runs as uid 65532.
    port: int = Field(default=8080, ge=1024, le=65535)
    dry_run: bool = False

    @field_validator(
        "tier_roles",
        "watched_namespaces",
        "offered_client_scopes",
        "offered_app_views",
        mode="before",
    )
    @classmethod
    def _split_list(cls, value: object) -> object:
        """Accept a comma-separated string, which is what a chart renders.

        An empty string is the empty list, not `['']` -- an entry no namespace
        or role can ever match. A JSON-looking value is refused rather than
        split, because splitting it yields plausible-looking junk that surfaces
        much later as a role that never matches.
        """
        if isinstance(value, str):
            if value.strip().startswith("["):
                raise ValueError(
                    "expected a comma-separated list, not JSON "
                    f"(got {value.strip()[:40]!r})"
                )
            return [part.strip() for part in value.split(",") if part.strip()]
        return value

    @field_validator("watched_namespaces")
    @classmethod
    def _all_stands_alone(cls, value: list[str]) -> list[str]:
        """`ALL,foo` is a contradiction, and reading it as either half is a
        guess at which one the operator meant."""
        if WATCH_ALL in value and len(value) > 1:
            raise ValueError(
                f"{WATCH_ALL} means every namespace, so it cannot be combined "
                f"with namespace names (got {','.join(value)!r})"
            )
        return value

    @field_validator("offered_client_scopes")
    @classmethod
    def _offers_no_base_scope(cls, value: list[str]) -> list[str]:
        """An offered scope is unlinked from every client that does not ask for
        it, so offering one that every client carries would strip it from all."""
        base = sorted(set(value) & {*DEFAULT_CLIENT_SCOPES, *OPTIONAL_CLIENT_SCOPES})
        if base:
            raise ValueError(
                f"{', '.join(base)} is given to every fragment client, so it "
                "cannot be offered"
            )
        if NOTIFICATIONS_SCOPE in value:
            raise ValueError(
                f"{NOTIFICATIONS_SCOPE} comes with a fragment's sendNotifications, "
                "so it cannot be offered"
            )
        return value

    @field_validator("offered_app_views")
    @classmethod
    def _offers_app_view_names(cls, value: list[str]) -> list[str]:
        if value == [OFFER_ALL]:
            return value
        if OFFER_ALL in value:
            raise ValueError(
                f"{OFFER_ALL} means every app view, so it cannot be combined "
                f"with view names (got {','.join(value)!r})"
            )
        bad = sorted(v for v in value if not re.match(APP_VIEW_NAME_PATTERN, v))
        if bad:
            raise ValueError(f"{', '.join(bad)} is not an app view name")
        return value

    @property
    def label_selector(self) -> str:
        return f"{self.fragment_label}=true"

    @property
    def watches_all(self) -> bool:
        return WATCH_ALL in self.watched_namespaces

    def watches(self, namespace: str) -> bool:
        return self.watches_all or namespace in self.watched_namespaces

    def __init__(self, **values: object) -> None:
        # A misconfigured pod should name the wrong variable, not print a
        # pydantic traceback.
        try:
            super().__init__(**values)
        except ValidationError as exc:
            raise SystemExit("; ".join(_problems(exc))) from None


class RequiredSettings(Settings):
    """Settings plus the two fields that have no safe default.

    Split so tests and golden-file checks can build a `Settings` without
    inventing a credential. `main` uses this one.
    """

    client_secret_file: str = Field(min_length=1)
    server_hostname: str = Field(min_length=1)


def _problems(exc: ValidationError) -> list[str]:
    """Name the environment variable an operator set, not the field behind it."""
    out = []
    for error in exc.errors():
        field = str(error["loc"][0]) if error["loc"] else "(unknown)"
        name = field if field.startswith(ENV_PREFIX) else ENV_PREFIX + field.upper()
        out.append(f"{name}: {error['msg']}")
    return out
