"""The fragment contract. Public, versioned, and deliberately narrow.

Apps write against this file. It is the whole vocabulary available for
describing a Keycloak client: a fragment says what the app is and what its users
need, and Scout decides which Keycloak objects that becomes. There is no syntax
for protocol mappers, `fullScopeAllowed`, service accounts, PKCE, or the login
flow -- those live in `translate`. A fragment declares two kinds of client: a
`client`, which users log in to with the browser code flow and PKCE `S256`, and
a `principal`, which is the app acting as itself and never has a login.
`clientScopes` is the one scope list, and it may only name scopes the site
offers. `sendNotifications` and `queryTrino` name capabilities rather than
service accounts or scopes, and Scout decides what they become. A field a
fragment cannot vary is a field it does not have.

Unknown fields are rejected rather than ignored, unlike launchpad chips (ADR
0034): a chip that drops a key renders a slightly wrong tile, but a fragment
that drops `publicClient: true` leaves the author believing they shipped a
public client. `apiVersion` carries forward compatibility instead.
"""

from __future__ import annotations

import urllib.parse
from collections.abc import Collection
from types import MappingProxyType
from typing import Annotated, ClassVar

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    StrictBool,
    ValidationError,
    model_validator,
)

from . import yamlio

API_VERSION = "keycloak.scout.xnat.org/v1alpha1"
KIND = "KeycloakFragment"

# Conservative on purpose: these reach admin-API URL paths and token claims.
NAME_PATTERN = r"^[a-zA-Z0-9][a-zA-Z0-9._-]{0,62}$"

Name = Annotated[str, Field(pattern=NAME_PATTERN)]

# Lowercase, because Keycloak lowercases the service-account username Trino
# reads, and the principal must be the same string everywhere it is named.
PRINCIPAL_NAME_PATTERN = r"^[a-z0-9][a-z0-9._-]{0,62}$"

PrincipalName = Annotated[str, Field(pattern=PRINCIPAL_NAME_PATTERN)]

# Capabilities a principal may declare, each usable only where the site offers
# it, the way a client's `clientScopes` are bounded by the site's offer.
OFFERABLE_CAPABILITIES = ("queryTrino",)

# Joins a principal's name and namespace into its clientId. Outside both
# patterns and a namespace's, so no client a fragment names, and no principal
# from another namespace, can produce the same clientId. Not `:`, which HTTP
# Basic client authentication splits on.
PRINCIPAL_SEPARATOR = "@"

# Claim names a fragment may not write into: either the token's own structure
# or something Scout's authorization reads. `groups` is the default.
RESERVED_CLAIMS = frozenset(
    {
        "acr",
        "aud",
        "azp",
        "client_id",
        "email",
        "email_verified",
        "exp",
        "iat",
        "iss",
        "jti",
        "name",
        "nbf",
        "nonce",
        "preferred_username",
        "realm_access",
        "resource_access",
        "scope",
        "session_state",
        "sid",
        "sub",
        "typ",
    }
)


class FragmentError(ValueError):
    """A fragment that will not be applied, with a message an author can act on."""


class SecretRef(BaseModel):
    """A pointer to a Secret in the fragment's own namespace, never a secret.

    Read by name under a `resourceNames`-scoped grant the app's own chart must
    supply; without it the fragment is rejected for an unreadable secretRef.
    """

    model_config = ConfigDict(extra="forbid")

    name: Name
    # A detail of the app's own chart rather than of the contract.
    key: str = "client-secret"


class ClientSpec(BaseModel):
    model_config = ConfigDict(extra="forbid")

    client_id: Name = Field(alias="clientId")
    display_name: str = Field(alias="displayName", max_length=255)
    description: str = Field("", max_length=512)
    app_url: str = Field(alias="appUrl")
    redirect_uris: list[str] = Field(alias="redirectUris", min_length=1)
    # Patterned for the same reason as clientId: a role name is interpolated
    # into an admin-API path, where `../` would walk out of the client.
    roles: list[Name] = Field(default_factory=list)
    role_claim: Name = Field("groups", alias="roleClaim")
    secret_ref: SecretRef = Field(alias="secretRef")
    # tier role -> the fragment's own roles to compose into it.
    grants: dict[str, list[str]] = Field(default_factory=dict)
    # Optional client scopes, each one the site offers.
    client_scopes: list[Name] = Field(default_factory=list, alias="clientScopes")
    # The app sends launchpad notices as its own client (ADR 0043).
    send_notifications: StrictBool = Field(False, alias="sendNotifications")

    # A principal's capability. A client reaches Trino only as its users.
    query_trino: ClassVar[bool] = False

    @property
    def app_origin(self) -> str:
        """`appUrl` reduced to a web origin: scheme://host[:port].

        `webOrigins` is compared against a browser's `Origin` header, which is
        an origin and never carries a path, so a path-bearing or even just
        slash-terminated `appUrl` used verbatim could only ever fail to match --
        and Keycloak validates redirect URIs but not web origins, so it would
        accept the value and silently never match it. The base realm's own
        clients carry the bare site origin for the same reason, including the
        ones served under a path.

        Falls back to the raw value when there is no origin to build from,
        which `check_site_rules` rejects moments later; deciding that here
        would mean raising from a property.
        """
        return _origin(self.app_url) or self.app_url

    @model_validator(mode="after")
    def _check_role_claim(self) -> ClientSpec:
        root = self.role_claim.split(".", 1)[0]
        if root in RESERVED_CLAIMS:
            raise ValueError(
                f"roleClaim {self.role_claim!r} writes into {root!r}, a reserved "
                "claim; a fragment may not overwrite it "
                "(omit roleClaim for 'groups')"
            )
        return self

    @model_validator(mode="after")
    def _check_lists_unique(self) -> ClientSpec:
        """Keycloak stores redirect URIs in a Set, so a duplicate reads back
        deduplicated and the client is rewritten as drifted every pass."""
        for field, values in (
            ("roles", self.roles),
            ("redirectUris", self.redirect_uris),
            ("clientScopes", self.client_scopes),
        ):
            if len(set(values)) != len(values):
                raise ValueError(f"{field} contains duplicates")
        return self

    @model_validator(mode="after")
    def _check_grant_sources(self) -> ClientSpec:
        """A fragment may only grant roles it declares itself.

        Otherwise one app writes `grants: {scout-user: [other-app-admin]}` and
        hands another app's role to every Scout user.
        """
        declared = set(self.roles)
        for tier, names in self.grants.items():
            unknown = [name for name in names if name not in declared]
            if unknown:
                raise ValueError(
                    f"grants.{tier} names {', '.join(sorted(unknown))}, which "
                    "this fragment does not declare under roles"
                )
        return self


class PrincipalSpec(BaseModel):
    """The app acting as itself: a client-credentials principal with no login.

    Its clientId is Scout's, not the author's: `principal_client_id` builds it
    from `name` and the fragment's namespace, so only a writer in that
    namespace can hold it.
    """

    model_config = ConfigDict(extra="forbid")

    name: PrincipalName
    description: str = Field("", max_length=512)
    secret_ref: SecretRef = Field(alias="secretRef")
    # Query Trino as this principal. What it may read is OPA's to decide.
    query_trino: StrictBool = Field(False, alias="queryTrino")

    # What a principal never has, fixed so both kinds reconcile alike.
    roles: ClassVar[tuple[str, ...]] = ()
    grants: ClassVar[MappingProxyType] = MappingProxyType({})
    client_scopes: ClassVar[tuple[str, ...]] = ()
    send_notifications: ClassVar[bool] = False

    @property
    def capabilities(self) -> list[str]:
        return ["queryTrino"] if self.query_trino else []

    @model_validator(mode="after")
    def _check_capability(self) -> PrincipalSpec:
        if not self.capabilities:
            raise ValueError(
                "a principal must ask for a capability; queryTrino is the only "
                "one, so set queryTrino: true"
            )
        return self


def principal_client_id(namespace: str, name: str) -> str:
    return f"{name}{PRINCIPAL_SEPARATOR}{namespace}"


def is_principal_client_id(client_id: str) -> bool:
    """No client's clientId can contain the separator, so this is exact."""
    return PRINCIPAL_SEPARATOR in client_id


def check_principal_site_rules(
    principal: PrincipalSpec, *, offered_capabilities: Collection[str] = ()
) -> None:
    for capability in principal.capabilities:
        if capability not in offered_capabilities:
            offered = ", ".join(sorted(offered_capabilities)) or "none"
            raise FragmentError(
                f"{capability} is a capability this site does not offer "
                f"(offered: {offered})"
            )


class Fragment(BaseModel):
    model_config = ConfigDict(extra="forbid")

    api_version: str = Field(alias="apiVersion")
    kind: str
    clients: list[ClientSpec] = Field(default_factory=list)
    principals: list[PrincipalSpec] = Field(default_factory=list)

    @model_validator(mode="after")
    def _check_not_empty(self) -> Fragment:
        if not self.clients and not self.principals:
            raise ValueError("a fragment must declare at least one client or principal")
        return self

    @model_validator(mode="after")
    def _check_client_ids_unique(self) -> Fragment:
        ids = [client.client_id for client in self.clients]
        if len(set(ids)) != len(ids):
            raise ValueError("two clients in this fragment share a clientId")
        names = [principal.name for principal in self.principals]
        if len(set(names)) != len(names):
            raise ValueError("two principals in this fragment share a name")
        return self


def _origin(raw: str) -> str | None:
    """`raw` reduced to `scheme://host[:port]`, or None when it has no origin.

    The scheme's default port is left out, because a browser's `Origin` header
    omits it and an origin is matched against that header as a string.
    """
    parsed = urllib.parse.urlparse(raw)
    try:
        port = parsed.port
    except ValueError:
        return None
    if not parsed.hostname:
        return None
    if port == {"http": 80, "https": 443}.get(parsed.scheme):
        port = None
    host = f"{parsed.hostname}:{port}" if port else parsed.hostname
    return f"{parsed.scheme}://{host}"


def _https_host(raw: str, field: str) -> str:
    """The host of an https URL, or a FragmentError naming what was wrong."""
    try:
        parsed = urllib.parse.urlparse(raw)
    except ValueError as exc:
        raise FragmentError(f"{field} {raw!r} is not a URL: {exc}") from None
    if parsed.scheme != "https":
        raise FragmentError(f"{field} {raw!r} must use https")
    if "*" in raw:
        raise FragmentError(
            f"{field} {raw!r} must not contain a wildcard; "
            "name each redirect URI in full"
        )
    if parsed.username or parsed.password:
        raise FragmentError(f"{field} {raw!r} must not carry credentials")
    if parsed.fragment:
        raise FragmentError(f"{field} {raw!r} must not carry a URL fragment")
    if not parsed.hostname:
        raise FragmentError(f"{field} {raw!r} has no host")
    if "\\" in parsed.hostname:
        raise FragmentError(
            f"{field} {raw!r} must not contain a backslash; a browser reads one "
            "as a path separator, so the host is not what this reads as"
        )
    if _origin(raw) is None:
        raise FragmentError(f"{field} {raw!r} has an invalid port")
    return parsed.hostname


def check_site_rules(
    client: ClientSpec,
    *,
    hostname: str,
    tiers: list[str],
    offered_scopes: Collection[str] = (),
) -> None:
    """The checks that need site configuration, so cannot live on the model."""
    site = hostname.lower()
    for field, raw in [("appUrl", client.app_url)] + [
        ("redirectUris", uri) for uri in client.redirect_uris
    ]:
        host = _https_host(raw, field).removesuffix(".")
        if not site or (host != site and not host.endswith(f".{site}")):
            raise FragmentError(
                f"{field} {raw!r} points at {host}, which is outside the site's "
                f"own domain ({hostname})"
            )
    # Only appUrl: a redirect URI legitimately carries one, but appUrl is a base
    # URL that becomes a web origin and a post-logout redirect, and a query
    # string is meaningless in both.
    if urllib.parse.urlparse(client.app_url).query:
        raise FragmentError(f"appUrl {client.app_url!r} must not carry a query string")
    for tier in client.grants:
        if tier not in tiers:
            raise FragmentError(
                f"grants names {tier!r}, which is not a Scout tier role "
                f"({', '.join(tiers)})"
            )
    for scope in client.client_scopes:
        if scope not in offered_scopes:
            offered = ", ".join(sorted(offered_scopes)) or "none"
            raise FragmentError(
                f"clientScopes names {scope!r}, which this site does not offer "
                f"(offered: {offered})"
            )


def parse(text: str) -> Fragment:
    """One fragment document, or a FragmentError an author can act on."""
    try:
        raw = yamlio.safe_load(text)
    # Broad on purpose: one author's document must never abort the pass.
    except Exception as exc:
        raise FragmentError(f"not valid YAML: {exc}") from None
    if not isinstance(raw, dict):
        raise FragmentError("a fragment must be a YAML mapping")

    # Before the body: telling an author their `roles` field is wrong is
    # misleading when the real answer is an unrecognised apiVersion.
    api_version = raw.get("apiVersion")
    if api_version != API_VERSION:
        raise FragmentError(
            f"apiVersion {api_version!r} is not supported by this reconciler "
            f"(expected {API_VERSION}); skipping the whole document"
        )
    if raw.get("kind") != KIND:
        raise FragmentError(f"kind {raw.get('kind')!r} is not {KIND}")

    try:
        return Fragment.model_validate(raw)
    except ValidationError as exc:
        raise FragmentError("; ".join(_problems(exc))) from None


def _problems(exc: ValidationError) -> list[str]:
    out = []
    for error in exc.errors():
        where = ".".join(str(part) for part in error["loc"]) or "(document)"
        out.append(f"{where}: {error['msg']}")
    return out
