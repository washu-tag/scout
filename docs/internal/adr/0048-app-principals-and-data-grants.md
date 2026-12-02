# ADR 0048: App Principals and Data Grants

**Date:** 2026-12
**Status:** Proposed
**Decision Owner:** TAG Team

## Context

Some Pluggable Apps act as themselves rather than as a signed-in user: a backend that
answers another system's requests from what the lake holds, for example one that assigns
imaging subject labels from the patient links the lake records. Such an app needs a
credential Trino accepts, with no browser login behind it, and data no user's row filters
would let it see: every facility's rows of an internal table that only SECURITY DEFINER
views reach (ADR 0023).

A realm fragment (ADR 0037) describes a client that users log in to. Its only service
account is the one `sendNotifications` brings (ADR 0043), which exists to send launchpad
notices. Trino's identity for any service account is `service-account-<clientId>` (ADR
0045), and OPA (ADR 0020) decides what that identity may read.

App charts install with cluster-admin rights in both deploy lanes, so whoever installs an
app can already do anything an app's grant could. Installing the app is the site's
approval of what it declares, as it is for a fragment. What the site decides is which
kinds of access apps may have, not which app has one.

## Decision

### An app principal is its own kind of document

An app declares an `AppPrincipal` document, beside or instead of a `KeycloakFragment`,
under the same label and in the same ConfigMaps. It names a `clientId`, a `secretRef`, an
optional description, and the app views it reads under `appViews`, at least one. The two
kinds share what makes a document safe to install, in one module both use: the API
version, the secret reference, and the error an author sees. Each kind has its own model,
so neither carries fields the other needs.

The reconciler turns a principal into a confidential client with the client-credentials
grant and no other flow, no redirect URIs, roles or protocol mappers, and
`fullScopeAllowed: false`. It links the base realm's `trino-audience` scope as an optional
scope, which the app asks for when it fetches a token. Tokens last one minute: an app
fetches one when it needs one, so a token that leaks is good for little. Principals share
the reconciler's ownership stamp, credential flow, drift repair and garbage collection
with clients, and a clientId is arbitrated across both kinds, so a principal cannot take a
client's name or the reverse. A clientId that changes kind keeps nothing of the other:
roles, mappers and scopes a client had come off a principal, and a principal's grant and
`trino-audience` link come off a client. A client has that scope only while it asks for it
through the site's offer.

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
that names a view the site does not offer is invalid, and
its reported reason names what the site does offer. The offer is site configuration in
both lanes: an inventory variable under Ansible, a `cluster-vars` value under GitOps.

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
impersonate, and no one may impersonate a service account (ADR 0045). Users cannot see
the `app_views` schema.

## Consequences

- Every installed app that declares an offered view gets it. A site that wants a data
  steward, rather than whoever installs apps, to decide per app needs a runtime approval,
  such as a grant that waits for an admin in the launchpad console.
- A new kind of data access for apps is a new app view: a transformer change, a release,
  and a site offering it.
- An app view is reachable only through Trino and only once the transformer has ingested
  the site's report table.
- An app still depends on the transformer keeping the data behind its view fast to read,
  which the view's contract does not cover.
- An app that queries Trino also labels its pods as a Trino client (ADR 0047) and trusts
  the internal CA (ADR 0046).

## Alternatives Considered

**Principals inside a `KeycloakFragment`**, as a `principals` list beside `clients`. One
model would have to describe both kinds, so every client-only field needs a fixed empty
value on a principal and every reader has to ask which kind it holds. A separate kind
keeps each contract to the fields it has.

**A `queryTrino` capability that a principal sets alongside its views.** Every principal
exists to read app views through Trino, so the flag could only ever be true; the views
alone say what the principal is for.

**A clientId Scout builds as `<name>@<namespace>`**, so that only a writer in the
namespace can hold it and a site could grant data to a principal by name. Grants come from
the principal's own document and the site's offer, never from a name, so nothing needs
the name to be namespace-bound. Arbitration already keeps one clientId to one document.

**The site offers capabilities as well as views**, such as querying Trino at all. A
principal that reads no view can read nothing, so offering Trino separately decides
nothing the view offer does not.

**Per-app grants in site configuration**, in OPA's data document from inventory or a site
input under GitOps. The site writes each grant, so an app cannot add one, but reviewing
the install is already the site's real control, a second approval per app adds none, and
the GitOps lane has no OPA data input.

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

- **ADR 0037**: fragments, the reconciler and its ownership rules, which principals share,
  and the invalid-document rule grants depart from.
- **ADR 0043**: `sendNotifications`, the other service account a document can bring.
- **ADR 0045**: the Trino identity of a service account, and why none is an approved user.
- **ADR 0021**: the users bundle that carries the grant.
- **ADRs 0020 and 0023**: the policy that honors it, and the view security model app views
  use.
- **ADRs 0046 and 0047**: how an app's pods trust and reach Trino.
