# ADR 0045: Pluggable App Principals and Trino Identities

**Date:** 2026-12
**Status:** Proposed
**Decision Owner:** TAG Team

## Context

Some Pluggable Apps act as themselves rather than as a signed-in user: a backend that
answers another system's requests from what the lake holds, for example. Such an app
needs a credential of its own that Trino accepts, with no browser login behind it.

A Keycloak realm fragment (ADR 0037) describes a client that users log in to. Its only
service account is the one `sendNotifications` brings (ADR 0043), which exists to send
launchpad notices.

Trino authenticates a Keycloak JWT and takes the query's identity from
`preferred_username` (ADR 0022). For a service account Keycloak sets that claim to
`service-account-<clientId>`. OPA authorizes on that identity, and trusts some
identities by name: the view owner `trino` skips row filters and column masks, and
`superset_svc` and `report_viewer_svc` may impersonate users. If a service account's
identity can equal one of those names, or a person's username, whoever chooses the
clientId chooses whose access the service account gets. A fragment author chooses its
clientId, and a person's username comes from their identity provider.

## Decision

### Principals in fragments

A fragment may declare `principals` alongside `clients`. A principal has a name, an
optional description, a `secretRef`, and capabilities. `queryTrino` is the one
capability, and a principal must ask for it. As with `sendNotifications`, the fragment
names a capability, and Scout decides what it becomes in Keycloak.

The reconciler turns a principal into a confidential client with the client-credentials
grant and no other flow, no redirect URIs, no roles and no protocol mappers, and
`fullScopeAllowed: false`. Its access-token lifespan is the one the base realm gives its
Trino service principals. `queryTrino` links the base realm's `trino-audience` scope to
that client as an optional scope, the way `sendNotifications` links
`launchpad-notifications`. Principals share the reconciler's ownership stamp, credential
rotation, drift repair and garbage collection with clients.

### The site offers each capability to every app

Installing an app is the site's approval of what its fragment declares, so the site
decides which capabilities apps may have, not which app has one. The reconciler's
`offeredCapabilities`, beside `offeredClientScopes`, lists the principal capabilities the
site offers, and is empty by default. A fragment that declares a capability the site does
not offer is invalid, and its reported reason names what the site does offer. Under the
GitOps lane the offer is a `cluster-vars` value, which only the site writes; an optional
ConfigMap would be one an app's chart could create.

`queryTrino` is a separate offer from `trino-audience` in `offeredClientScopes`. Offering
the scope lets an app exchange a signed-in user's token for one addressed to Trino and act
as that user; offering `queryTrino` lets an app query as itself. The reconciler's
offered-scope pass leaves a principal's capability scope alone.

Withdrawing an offer takes the capability back from every app. A fragment that declares
it becomes invalid, and an invalid fragment's client is left as it is (ADR 0037), so that a
mistake in a fragment does not break a working app. The capability's scope is the
exception: while a capability is unoffered, the reconciler unlinks its scope from every
principal that holds it, and offering it again relinks it. A withdrawal is a deliberate
revocation, not an author's mistake, so the reconciler carries it out instead of leaving
it to an operator, as ADR 0037 does for a withdrawn client scope. Tokens already issued
stay valid until they expire.

### A principal's clientId is `<name>@<namespace>`

Scout builds the clientId from the principal's name and its fragment's namespace. `@` is
outside the characters a fragment clientId, a principal name, or a namespace name may
contain, so a principal's clientId is unique within its namespace, and neither a client
nor a principal in another namespace can produce it. Only someone who can write to the
namespace can hold the name, which is what lets a site grant data access to a principal
by name. Principal names are lowercase because Keycloak lowercases the service-account
username that becomes the Trino identity.

The separator is not `:`, which HTTP Basic client authentication splits on.

### Trino's identity is the username, except for the impersonators

Trino's user mapping strips `service-account-` only from `superset_svc` and
`report_viewer_svc`, the principals OPA allows to impersonate. Every other service
account keeps the prefix in its Trino identity: a principal is
`service-account-<name>@<namespace>`, and a client's notification service account is
`service-account-<clientId>`. No service account can therefore take a person's username
or a principal name OPA trusts.

OPA grants nothing to an identity it does not know, so a new principal can authenticate
to Trino and read nothing. How a site grants a principal access is decided separately.

### No person holds a reserved username

The realm's username attribute has a pattern validator that refuses a username starting
with `service-account-`, or one of the principal names OPA trusts: the view owners and
the impersonators, `trino`, `superset_svc` and `report_viewer_svc` by default. Keycloak
creates service-account users without this validation, so it constrains only people.

### One list of trusted principal names

The view owners and the impersonators are each listed once, in Ansible's `scout_common`
defaults. Ansible builds the OPA data document, the Trino user mapping and the realm's
reserved usernames from them. The copies that cannot be built from them, OPA's own
`trino_service_principals` and the GitOps lane's literals, are checked against them in
CI.

## Consequences

- An app's Trino identity is long, and it changes if the app moves namespace or renames
  its principal. A site's grants follow the new name.
- A new impersonating principal is named in the Ansible list, in OPA's
  `trino_service_principals`, and in the GitOps lane's literals, and CI fails until
  they agree.
- An existing account that holds a reserved username keeps it until an administrator
  renames it.
- A withdrawn capability and a withdrawn client scope end differently: the reconciler
  unlinks the first from every principal, while an operator unlinks the second.

## Alternatives Considered

**Keep stripping `service-account-` from every service account, and reserve the trusted
names as clientIds.** A list of reserved clientIds still lets a service account take any
person's username, and a person's username is not Scout's to predict.

**Let the fragment author choose the principal's clientId under a reserved prefix.**
ClientIds go to the first fragment that claims them, across namespaces, so a grant made
to a name could go to whichever app claimed it first.

**Set the principal's `preferred_username` with a protocol mapper.** The profile scope's
username mapper writes the same claim, and which one wins depends on mapper order.

**Map service accounts into a separate Trino namespace with a user-mapping file**, such as
`app:<clientId>`. It isolates service accounts as keeping the prefix does, at the cost
of a second mapping file in both lanes.

**Offer a capability per app in site configuration.** App charts install with
cluster-admin rights, so reviewing the install is the site's real control, and a second
approval per app adds none. A site offers each capability to every app, as it offers
client scopes.

## Related

- **ADR 0022**: superseded in part. Its user-mapping pattern stripped the prefix from
  every service account.
- **ADR 0037**: fragments, the reconciler and its ownership rules, which principals share.
- **ADR 0043**: `sendNotifications`, the capability model principals follow.
- **ADRs 0020 and 0023**: the OPA identities a service account must not be able to take.
