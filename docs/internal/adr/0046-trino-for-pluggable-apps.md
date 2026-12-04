# ADR 0046: Trino for Pluggable Apps

**Date:** 2026-12
**Status:** Proposed
**Decision Owner:** TAG Team

## Context

User-facing Trino listens on two ports. HTTPS (8443) authenticates every request with a
Keycloak JWT (ADR 0022) and authorizes every query through OPA (ADR 0020). HTTP (8080)
carries worker-to-coordinator traffic under a shared secret. Trino's NetworkPolicy keeps
8080 to Trino's own pods and admits 8443 from Trino's namespace, where Superset, Jupyter and
report-viewer run. Notebook pods there run arbitrary user code. A NetworkPolicy can only be
written in the namespace of the pods it protects.

Pluggable Apps run in namespaces of their own, and some of them query Trino, in one of two
ways. An app that shows a person data queries as that person. An app that acts as itself,
with no browser login behind it, needs a credential Trino accepts and data no user's row
filters would let it see: a backend that assigns imaging subject labels from the patient
links the lake records, for example, needs every facility's rows of an internal table that
only SECURITY DEFINER views reach (ADR 0023).

Trino takes a query's identity from the JWT's `preferred_username` (ADR 0022). For a person
that claim is their username, which comes from their identity provider. For a service
account Keycloak sets it to `service-account-<clientId>`, and apps bring service accounts
whose clientIds their authors choose: a fragment client's notification sender (ADR 0043),
and an app acting as itself. OPA trusts some identities by name: the view owner `trino`
skips row filters and column masks (ADR 0023), and the Superset and report-viewer service
accounts may impersonate users (ADR 0022). If a service account's identity could equal a
person's username or a trusted name, whoever chose the clientId would choose whose access
the service account gets, and the same holds for a person whose username equals a service
account's identity.

A realm fragment (ADR 0037) describes a client that users log in to. It can ask for client
scopes the site offers, and exchange a user's token for one addressed to another service.
Its only service account is the one `sendNotifications` brings (ADR 0043), which exists to
send launchpad notices.

App charts install with cluster-admin rights in both deploy lanes, so whoever installs an
app can already do anything an app's access could. Installing the app is the site's
approval of what its chart declares (ADR 0037). What the site decides is which kinds of
access apps may have, not which app has one.

## Decision

### An app's pods reach Trino by a label

An app declares that it queries Trino by labelling its pods
`trino.scout.xnat.org/client: 'true'`. Trino's own NetworkPolicy admits 8443 from labelled
pods in any namespace. The rest of that policy is unchanged: 8443 is open to Trino's own
namespace, 8080 stays internal, and the metrics port is open only to Prometheus.

The label is network reachability, not authorization. A labelled pod can open a connection
to 8443, but what it can read there depends on its token and on OPA, so an admitted app pod
is exposed to no more of Trino than a notebook is.

### An app queries as its user by token exchange

An app reading as its signed-in user lists the base realm's `trino-audience` scope in its
fragment's `clientScopes`, and exchanges the user's access token for one addressed to
Trino, as ADR 0037 describes for offered scopes. Trino sees the user, and OPA applies the
user's row filters and column masks, so the app reads only what the user could read in
Superset or a notebook. The app sets no Trino user of its own; no app may impersonate.

Both deploy lanes offer `trino-audience` by default: installing an app that asks for it is
the approval, and a site withdraws the offer only if it wants to. A client has the scope
only while its fragment asks for it and the site offers it.

### Trino's identity is the Keycloak username

Trino has no JWT user mapping, so a service account's identity is
`service-account-<clientId>`, the impersonators' included: OPA names them
`service-account-superset_svc` and `service-account-report_viewer_svc`. Keycloak
lowercases usernames and keeps them unique in the realm, so no service account can take
another's identity; a client whose service-account username is taken gets none. Scout gives
a service account only to a client with a lowercase clientId, so no two of its clients
contend for one. No clientId can produce a person's username or a view owner's name.

### No person holds a reserved username

The realm's username attribute has a pattern validator that refuses a username starting
with `service-account-`, or one of the view owners' names, `trino` by default. Keycloak
creates service-account users without this validation, so it constrains only people.
Ansible reserves the view owners listed in `scout_common`, the list it also gives OPA. The
GitOps lane reserves the realm chart's default, which CI keeps equal to that list.

### A service account is never an approved user

The users bundle marks each service-account user (ADR 0021). OPA's approval gate is false
for a service account even in an approved group, and the user administration console
(ADR 0025) treats a service account as not found. A service account reaches data only as
an impersonator, which OPA names, or as an app principal through its app views. No identity
may impersonate a service account or a view owner, whose identities carry exemptions an
end user must not inherit.

### An app acting as itself declares an app principal

An app declares an `AppPrincipal` document, beside or instead of a `KeycloakFragment`,
under the same label and in the same ConfigMaps. It names a `clientId`, a `secretRef`, an
optional description, and the app views it reads under `appViews`, at least one. The two
kinds share what makes a document safe to install, in one module both use: the API
version, the secret reference, and the error an author sees. Each kind has its own model,
so neither carries fields the other needs.

The reconciler turns a principal into a confidential client with the client-credentials
grant and no other flow, no redirect URIs, roles or protocol mappers, and
`fullScopeAllowed: false`. It links `trino-audience` as an optional scope, which the app
asks for when it fetches a token. Tokens last one minute: an app fetches one when it needs
one, so a token that leaks is good for little. Principals share the reconciler's ownership
stamp, credential flow, drift repair and garbage collection with clients, and a clientId is
arbitrated across both kinds, so a principal cannot take a client's name or the reverse. A
clientId that changes kind keeps nothing of the other: roles, mappers and scopes a client
had come off a principal, and a principal's grant and `trino-audience` link come off a
client.

A principal's clientId is lowercase, because Keycloak lowercases the service-account
username that becomes its Trino identity.

### Apps read app views, never internal tables

Scout publishes app views: SECURITY DEFINER views, in the `app_views` schema of the
`delta` catalog, made for apps to read. The transformer creates them alongside the
`_epic_view` family, but only when it ingests the site's own report table, so a view's
name and columns do not follow `report_delta_table_name` and an ingest into another
table cannot repoint one. Each view's name and columns are a contract with apps, which
the transformer's tests pin. The first is `patient_id_links`, the patient mapping table's
`scout_patient_id`, `consistent`, `mpi` and `epic_mrn`.

A grant can name only an app view. No grant reaches an internal table, and no grant
crosses the hidden-table rule itself: the view's owner does, as for `_epic_view`.

### The app declares, the site offers

The reconciler's `offeredAppViews` lists the views the site offers to every app, or is
`ALL`, which both deploy lanes offer by default: installing an app that declares a view is
the approval, and a site narrows or withdraws the offer only if it wants to. A principal
that names a view the site does not offer is invalid, and its reported reason names what
the site does offer. The offer is site configuration in both lanes: an inventory variable
under Ansible, a `cluster-vars` value under GitOps.

### The grant lives on the principal's client

The reconciler writes the principal's views to an attribute on its client. It already
owns that client and holds `manage-clients`, so it needs no new Keycloak right. The grant
holds only while a valid document declares it: when a principal's document becomes
invalid, including by naming a view the site has stopped offering, the reconciler clears
the attribute. ADR 0037 leaves the rest of an invalid document's client as it is, so a
mistake in a document does not break a working app; a data grant is the exception,
because a withdrawn offer is the site revoking access, not an author's mistake. An absent
document keeps its grant through the orphan grace period, until its client is deleted.

### The users bundle carries the grant to OPA

The listener that publishes the users bundle (ADR 0021) marks each service-account user
and copies its client's grant, after the user's own attributes, so no attribute can
supply either. A client admin event re-snapshots the client's service account, and a
removed user leaves the bundle even when Keycloak deletes it with its client. Both deploy
lanes reach OPA this way, so grants need no OPA data input.

OPA honors a grant only for an identity the bundle marks as an enabled service account,
which binds it to the user Keycloak created for that client rather than to a name.
Disabling that user stops new tokens and, at the next bundle pull, live ones.

### What a grant opens

An app principal may run queries, reach the `delta` catalog, and select from its granted
views, unfiltered and unmasked. Row filters and column masks still apply to it everywhere
outside `app_views`. It may not list schemas or tables, read anything else, or
impersonate. Users cannot see the `app_views` schema.

## Consequences

- An app that queries Trino needs Trino's Service name, the label on its pods, the internal
  CA's certificate (ADR 0045) and a token. It writes nothing outside its namespace and
  depends on nothing about how Trino is deployed.
- The label name is a contract with app authors. Changing it means changing Trino's policy
  and every app's chart together.
- Any workload that can create pods can set the label, so Trino's HTTPS port, including the
  endpoints it serves without a token, is reachable from every namespace by a pod that asks.
- Every installed app that asks for `trino-audience` can query as each user signed in to
  it, and every installed app that declares an offered view gets it. A site that wants a
  data steward, rather than whoever installs apps, to decide per app needs a runtime
  approval, such as a grant that waits for an admin in the launchpad console.
- A new kind of data access for apps acting as themselves is a new app view: a transformer
  change, a release, and a site offering it.
- An app view is reachable only through Trino and only once the transformer has ingested
  the site's report table.
- An app still depends on the transformer keeping the data behind its view fast to read,
  which the view's contract does not cover.
- Trino's query log and OPA's decision log show every service account with its prefix, and
  a new impersonating service account is named in OPA's `trino_service_principals` as
  `service-account-<clientId>`.
- A Superset connection with no user behind it, such as the dashboard import, queries as
  `service-account-superset_svc`.
- An existing account that holds a reserved username keeps it until an administrator
  renames it.

## Alternatives Considered

### Reaching Trino

**Each app's chart writes its own NetworkPolicy into Trino's namespace.** The app depends
on Trino's namespace and pod labels, neither of which Scout publishes, and writes into a
namespace Scout owns.

**The site labels each app's namespace.** Per-app site configuration, a second approval of
something the site approves by installing the app.

**Admit 8443 from every namespace, with no label.** An app no longer states that it
queries Trino, and every pod in the cluster can reach Trino whether or not it uses it.

### What the site approves

**Opt-ins, off by default**: a switch for whether Trino admits labelled pods, and neither
`trino-audience` nor any app view offered until the site offers it. Installing the app is
already the site's approval, so each opt-in is a second one that every site installing a
querying app has to give. A network switch would also bind only apps that label their
pods, since an app chart can write its own policy into Trino's namespace; what it keeps out
is unauthenticated reachability of a port whose data the JWT and OPA gate, which doesn't
justify a second policy variant in each deploy lane.

**The site offers capabilities as well as views**, such as querying Trino at all. A
principal that reads no view can read nothing, so offering Trino separately decides
nothing the view offer does not.

**Per-app grants in site configuration**, in OPA's data document from inventory or a site
input under GitOps. The site writes each grant, so an app cannot add one, but reviewing
the install is already the site's real control, a second approval per app adds none, and
the GitOps lane has no OPA data input.

### Service-account identities

**Strip `service-account-` from every service account, and reserve the trusted names as
clientIds.** A list of reserved clientIds still lets a service account take any person's
username, and a person's username is not Scout's to predict.

**Strip the prefix from the impersonators alone**, so OPA keeps their short names. The
user-mapping pattern would name them, a second list in each deploy lane would have to agree
with OPA's, and CI would have to check that it does, for names only the policy and its
tests read.

**Map service accounts into a separate Trino namespace with a user-mapping file**, such as
`app:<clientId>`. It isolates service accounts as keeping the prefix does, at the cost of a
mapping file in both lanes.

**A clientId Scout builds as `<name>@<namespace>`**, so that only a writer in the
namespace can hold it and a site could grant data to a principal by name. Grants come from
the principal's own document and the site's offer, never from a name, so nothing needs
the name to be namespace-bound. Arbitration already keeps one clientId to one document.

### App principals and grants

**Principals inside a `KeycloakFragment`**, as a `principals` list beside `clients`. One
model would have to describe both kinds, so every client-only field needs a fixed empty
value on a principal and every reader has to ask which kind it holds. A separate kind
keeps each contract to the fields it has.

**A `queryTrino` capability that a principal sets alongside its views.** Every principal
exists to read app views through Trino, so the flag could only ever be true; the views
alone say what the principal is for.

**An admin-set attribute on the service-account user.** Applies and revokes in seconds,
but is runtime admin state rather than a declaration, and is lost whenever the reconciler
drops the service account. It is the basis of a runtime approval, if a site needs one.

**A separate OPA bundle written by the reconciler**, or **kube-mgmt loading labelled
ConfigMaps.** The first needs a bundle writer for each storage mode, for data the users
bundle already carries. With the second, any app chart can ship a grant, and OPA's data
API would need authentication.

**Grants on internal tables.** Ties apps to tables whose names and columns the transformer
owns and changes freely.

**Keycloak roles or scopes in the token.** Trino maps no claim to groups, so a claim
never reaches OPA.

**Tokens as long-lived as the impersonators' (ADR 0022).** Those clients hold one token
across many users' queries and re-mint it rarely. An app principal's token reads the same
unfiltered data whoever holds it, so a short lifetime limits what a leaked one is worth.

## Related

- **ADRs 0020 and 0023**: the policy that authorizes every query and the identities it
  trusts, and the view security model app views use.
- **ADR 0021**: amended. The users bundle carries a service account's mark and grant.
- **ADRs 0022 and 0029**: superseded in part. 0022's user-mapping pattern stripped the
  prefix from every service account, and 0029 names report-viewer's identity without it.
- **ADR 0037**: fragments, offered client scopes, and the reconciler whose ownership rules
  principals share; grants depart from its invalid-document rule.
- **ADR 0043**: `sendNotifications`, the other service account a document can bring.
- **ADR 0045**: the internal CA an app trusts Trino's certificate from.
