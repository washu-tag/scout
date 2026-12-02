"""Fragment to Keycloak representation. Pure, no I/O.

Everything Scout decides rather than the app is here: the flow set,
`fullScopeAllowed: false`, the role-claim mapper, PKCE, the client-scope sets,
and the ownership stamp. The scope sets match the base realm's own clients, so a
fragment-produced client and a hand-written one differ only in provenance and in
PKCE, which a fragment's client always enforces and most base-realm clients
predate. An app principal is a client-credentials client with nothing else.
"""

from __future__ import annotations

from .fragment import ClientSpec
from .principal import AppPrincipal

Spec = ClientSpec | AppPrincipal

# A client without this attribute is not ours and is never touched.
STAMP_ATTRIBUTE = "scout.fragment.reconciler"
# Which ConfigMap produced the client. Provenance only -- not part of the
# ownership test, so a fragment moving to a new ConfigMap is an update rather
# than a delete-and-recreate with a window where the client is absent.
SOURCE_ATTRIBUTE = "scout.fragment.source"
# On only for a client that asks for scopes, which it takes by token exchange.
TOKEN_EXCHANGE_ATTRIBUTE = "standard.token.exchange.enabled"

PROTOCOL = "openid-connect"

# A fragment has no syntax for changing these.
DEFAULT_CLIENT_SCOPES = ["web-origins", "acr", "profile", "roles", "basic", "email"]
OPTIONAL_CLIENT_SCOPES = ["address", "phone", "organization", "offline_access"]

ROLE_MAPPER_NAME = "client-roles"

# The base realm's scope that carries the launchpad's notifications-send role
# and audience (ADR 0043). Linked as optional, so only a token that asks for it
# can send: the app's client-credentials token, not its users' login tokens.
NOTIFICATIONS_SCOPE = "launchpad-notifications"

# The base realm's scope that addresses a token to Trino (ADR 0022). Linked as
# optional to an app principal, which asks for it when it fetches a token.
TRINO_SCOPE = "trino-audience"

TOKEN_LIFESPAN_ATTRIBUTE = "access.token.lifespan"
# An app principal fetches a token per query, so one that leaks is short-lived.
PRINCIPAL_TOKEN_LIFESPAN_SECONDS = 60

# An app principal's views, comma-separated, which the users bundle carries to
# OPA as its grant (ADR 0048).
APP_VIEWS_ATTRIBUTE = "scout.app-views"


def stamp(source: str) -> dict[str, str]:
    return {STAMP_ATTRIBUTE: "true", SOURCE_ATTRIBUTE: source}


def is_ours(client: dict) -> bool:
    """The only question that gates a write to an existing client."""
    return (client.get("attributes") or {}).get(STAMP_ATTRIBUTE) == "true"


def source_of(client: dict) -> str:
    return (client.get("attributes") or {}).get(SOURCE_ATTRIBUTE, "")


def client_representation(spec: ClientSpec, *, secret: str, source: str) -> dict:
    """The ClientRepresentation to POST, or to compare a live client against.

    `fullScopeAllowed: false` is set at create time and never patched in
    afterwards: the other order leaves a window where the client carries every
    realm role in its token.
    """
    attributes = dict(stamp(source))
    attributes["post.logout.redirect.uris"] = spec.app_url
    attributes["pkce.code.challenge.method"] = "S256"
    attributes[TOKEN_EXCHANGE_ATTRIBUTE] = str(bool(spec.client_scopes)).lower()

    return {
        "clientId": spec.client_id,
        "name": spec.display_name,
        "description": spec.description,
        "enabled": True,
        "protocol": PROTOCOL,
        "publicClient": False,
        "bearerOnly": False,
        "clientAuthenticatorType": "client-secret",
        "secret": secret,
        # A fragment has no syntax for consent, and an app's own login prompt is
        # not where Scout asks for it.
        "consentRequired": False,
        "fullScopeAllowed": False,
        # The browser code flow, on for every fragment. Set explicitly rather
        # than left to Keycloak's default so that a flow turned off in the admin
        # console reads as drift.
        "standardFlowEnabled": True,
        # Not expressible in a fragment, and all off. Each is a capability an
        # app would otherwise be granting itself.
        "implicitFlowEnabled": False,
        "directAccessGrantsEnabled": False,
        # Only for the client-credentials grant a notice sender needs. The
        # service account holds no roles; sending comes from NOTIFICATIONS_SCOPE.
        "serviceAccountsEnabled": spec.send_notifications,
        "redirectUris": list(spec.redirect_uris),
        # The origin, not the URL: see `ClientSpec.app_origin`.
        "webOrigins": [spec.app_origin],
        "attributes": attributes,
        "defaultClientScopes": list(DEFAULT_CLIENT_SCOPES),
        "optionalClientScopes": list(OPTIONAL_CLIENT_SCOPES),
    }


def principal_representation(spec: AppPrincipal, *, secret: str, source: str) -> dict:
    """A client-credentials client: a service account and no flow besides."""
    attributes = dict(stamp(source))
    attributes[TOKEN_EXCHANGE_ATTRIBUTE] = "false"
    attributes[TOKEN_LIFESPAN_ATTRIBUTE] = str(PRINCIPAL_TOKEN_LIFESPAN_SECONDS)
    attributes[APP_VIEWS_ATTRIBUTE] = ",".join(sorted(spec.app_views))

    return {
        "clientId": spec.client_id,
        "name": spec.client_id,
        "description": spec.description,
        "enabled": True,
        "protocol": PROTOCOL,
        "publicClient": False,
        "bearerOnly": False,
        "clientAuthenticatorType": "client-secret",
        "secret": secret,
        "consentRequired": False,
        "fullScopeAllowed": False,
        "standardFlowEnabled": False,
        "implicitFlowEnabled": False,
        "directAccessGrantsEnabled": False,
        "serviceAccountsEnabled": True,
        "redirectUris": [],
        "webOrigins": [],
        "attributes": attributes,
        "defaultClientScopes": list(DEFAULT_CLIENT_SCOPES),
        "optionalClientScopes": list(OPTIONAL_CLIENT_SCOPES),
    }


def representation(spec: Spec, *, secret: str, source: str) -> dict:
    if isinstance(spec, AppPrincipal):
        return principal_representation(spec, secret=secret, source=source)
    return client_representation(spec, secret=secret, source=source)


def role_representations(spec: Spec) -> list[dict]:
    if isinstance(spec, AppPrincipal):
        return []
    return [{"name": name} for name in spec.roles]


def role_mapper(spec: ClientSpec) -> dict:
    """The mapper that puts this client's own roles in its own token.

    All four claim destinations are on because libraries differ in which they
    read -- Grafana, for one, reads roles from the ID token and userinfo rather
    than the access token.
    """
    return {
        "name": ROLE_MAPPER_NAME,
        "protocol": PROTOCOL,
        "protocolMapper": "oidc-usermodel-client-role-mapper",
        "consentRequired": False,
        "config": {
            "usermodel.clientRoleMapping.clientId": spec.client_id,
            "claim.name": spec.role_claim,
            "multivalued": "true",
            "jsonType.label": "String",
            "id.token.claim": "true",
            "access.token.claim": "true",
            "userinfo.token.claim": "true",
            "introspection.token.claim": "true",
        },
    }


def protocol_mappers(spec: Spec) -> list[dict]:
    """Every mapper Scout puts on a fragment's client: the role mapper, or none
    for a principal, which has no roles."""
    if isinstance(spec, AppPrincipal):
        return []
    return [role_mapper(spec)]


def tier_edges(spec: Spec) -> dict[str, list[str]]:
    """Which of this client's roles compose into which tier role.

    No self scope-mapping is needed alongside these: a client's own roles reach
    its own token under `fullScopeAllowed: false` without one, including when
    the role arrives by composite expansion.
    """
    if isinstance(spec, AppPrincipal):
        return {}
    return {tier: list(names) for tier, names in spec.grants.items() if names}


def offered_scopes_wanted(spec: Spec) -> list[str]:
    """The offered client scopes this client asks for."""
    if isinstance(spec, AppPrincipal):
        return []
    return list(spec.client_scopes)


def capability_scopes(spec: Spec) -> list[tuple[str, str, bool]]:
    """(what needs it, scope, wanted) for each base-realm scope Scout links.

    The offered-scope pass never manages these. A client has `trino-audience`,
    which a site may also offer, only while it asks for it, so neither one that
    was a principal nor a scope linked by hand gives a client Trino tokens.
    """
    if isinstance(spec, AppPrincipal):
        return [
            ("An app principal", TRINO_SCOPE, True),
            ("sendNotifications", NOTIFICATIONS_SCOPE, False),
        ]
    return [
        ("sendNotifications", NOTIFICATIONS_SCOPE, spec.send_notifications),
        ("clientScopes", TRINO_SCOPE, TRINO_SCOPE in spec.client_scopes),
    ]


# Fields `client_representation` is authoritative for. Anything else Keycloak
# returns is left alone; comparing it would make every pass a write.
#
# The client-scope lists are deliberately absent. Keycloak applies them on
# create and ignores them on update -- `ClientResource.updateClient` never
# calls `updateClientScopes` -- so managing them would detect drift it could
# never repair and rewrite the client on every pass forever. They are set at
# creation; offered scopes are linked afterwards through their own endpoints.
MANAGED_FIELDS = (
    "name",
    "description",
    "enabled",
    "protocol",
    "publicClient",
    "bearerOnly",
    "clientAuthenticatorType",
    "consentRequired",
    "fullScopeAllowed",
    "standardFlowEnabled",
    "implicitFlowEnabled",
    "directAccessGrantsEnabled",
    "serviceAccountsEnabled",
    "redirectUris",
    "webOrigins",
)

# Mapper fields `protocol_mappers` is authoritative for. `name` identifies a
# mapper rather than describing it, and `id` is Keycloak's.
MANAGED_MAPPER_FIELDS = ("protocol", "protocolMapper", "consentRequired", "config")

# Attributes either kind of client may carry. One a representation does not set
# is cleared, so a clientId that changes kind keeps nothing of the other, a data
# grant least of all. A live client may carry others, which are left alone.
MANAGED_ATTRIBUTES = (
    STAMP_ATTRIBUTE,
    SOURCE_ATTRIBUTE,
    "post.logout.redirect.uris",
    "pkce.code.challenge.method",
    TOKEN_EXCHANGE_ATTRIBUTE,
    TOKEN_LIFESPAN_ATTRIBUTE,
    APP_VIEWS_ATTRIBUTE,
)


def client_drift(live: dict, desired: dict) -> list[str]:
    """Which managed fields differ. Empty means no write.

    Order-insensitive on lists: Keycloak does not promise to return
    `redirectUris` in the order it was given. An empty attribute and an absent
    one are the same.
    """
    out = []
    for field in MANAGED_FIELDS:
        want, have = desired.get(field), live.get(field)
        if isinstance(want, list):
            if sorted(want) != sorted(have or []):
                out.append(field)
        elif want != have:
            out.append(field)
    live_attrs = live.get("attributes") or {}
    want_attrs = desired.get("attributes") or {}
    for key in MANAGED_ATTRIBUTES:
        if (want_attrs.get(key) or None) != (live_attrs.get(key) or None):
            out.append(f"attributes.{key}")
    return out


def merged_attributes(live: dict, desired: dict) -> dict:
    """Desired attributes over whatever else the live client carries.

    A blind PUT would drop keys Keycloak or an operator added. A managed one
    `desired` does not set is sent empty, which clears it.
    """
    merged = dict(live.get("attributes") or {})
    want = desired.get("attributes") or {}
    merged.update({key: want.get(key, "") for key in MANAGED_ATTRIBUTES})
    merged.update(want)
    return merged


def mapper_drift(live: list[dict], desired: list[dict]) -> tuple[list[dict], list[str]]:
    """(mappers to write, mapper names to delete).

    Compared on the managed fields only: a mapper's type decides what it puts in
    the token, so `config` is not the whole of what it does. An undeclared
    mapper on our client is ours to remove -- the client exists only because of
    this fragment.
    """
    by_name = {m.get("name"): m for m in live}
    write, keep = [], set()
    for want in desired:
        name = want["name"]
        keep.add(name)
        have = by_name.get(name)
        if have is None:
            write.append(want)
        elif any(have.get(f) != want.get(f) for f in MANAGED_MAPPER_FIELDS):
            write.append({**want, "id": have.get("id")})
    delete = [name for name in by_name if name and name not in keep]
    return write, delete
