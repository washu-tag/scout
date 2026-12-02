# ADR 0045: Trino Identities for Service Accounts

**Date:** 2026-12
**Status:** Proposed
**Decision Owner:** TAG Team

## Context

Trino authenticates a Keycloak JWT and takes the query's identity from
`preferred_username` (ADR 0022). For a person that claim is their username, which comes
from their identity provider. For a service account Keycloak sets it to
`service-account-<clientId>`.

OPA authorizes on that identity, and trusts some identities by name: the view owner
`trino` skips row filters and column masks (ADR 0023), and the Superset and report-viewer
service accounts may impersonate users (ADR 0022). Pluggable Apps bring service accounts
of their own, whose clientIds their authors choose: a fragment client's notification
sender (ADR 0043) and an app principal (ADR 0048).

If a service account's Trino identity could equal a person's username or a trusted name,
whoever chose the clientId would choose whose access the service account gets, and the
same holds for a person whose username equals a service account's identity.

## Decision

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
an impersonator, which OPA names, or as an app principal through its app views
(ADR 0048). No identity may impersonate a service account or a view owner, whose
identities carry exemptions an end user must not inherit.

## Consequences

- Trino's query log and OPA's decision log show every service account with its prefix.
- A new impersonating service account is named in OPA's `trino_service_principals` as
  `service-account-<clientId>`.
- A Superset connection with no user behind it, such as the dashboard import, queries as
  `service-account-superset_svc`.
- An existing account that holds a reserved username keeps it until an administrator
  renames it.

## Alternatives Considered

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

## Related

- **ADR 0022**: superseded in part. Its user-mapping pattern stripped the prefix from
  every service account.
- **ADRs 0020 and 0023**: the OPA identities a service account must not be able to take.
- **ADRs 0043 and 0048**: the app service accounts this keeps apart from people and from
  each other.
