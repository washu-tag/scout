# ADR 0048: Site Groups Managed From the User Console

**Date:** 2026-12
**Status:** Accepted
**Decision Owner:** TAG Team

## Context

Some access in Scout follows membership of a Keycloak group that is neither `scout-user`
nor `scout-admin`. The XNAT role reconciler (ADR 0044) is the first case: it grants an
XNAT site role to the members of whatever group a site maps to it, for example
`/xnat-form-manager` to `CustomFormManager`.

Such a group has to be created by hand in the Keycloak admin console, and its members
added there. ADR 0025 keeps that console as the escape hatch and puts day-to-day user
administration in the launchpad user console, which can approve users, edit their
data-access attributes and promote admins, but cannot manage any other group.

## Decision

### A site declares its groups in configuration

A site lists its groups in `keycloak_site_groups` (the realm chart's `siteGroups`):

```yaml
keycloak_site_groups:
  - name: xnat-form-manager
    display_name: Form managers
    description: Can build and publish custom forms in XNAT
```

The realm import creates each one as a top-level group with three attributes:
`scoutManagedBy` set to `site`, `scoutDisplayName` and `scoutDescription`. A site group
grants nothing by itself. Whatever reads the group decides what membership means; for an
XNAT site role that is one line in `xnat_role_reconciler_mappings`.

A name is lowercase letters, digits and hyphens and cannot start with `scout-`, which is
kept for Scout's own groups. The chart refuses a list that breaks either rule or repeats
a name.

### The user console manages their members

A *managed group* is a top-level group that carries `scoutManagedBy` and whose name does
not start with `scout-`. The `scout-users` resource (ADR 0025) gains three endpoints,
gated like its others:

| Endpoint | Does |
| --- | --- |
| `GET /groups` | Lists the managed groups: name, display name, description, `managedBy` |
| `POST /users/{id}/groups/{name}` | Adds an approved user to a managed group |
| `DELETE /users/{id}/groups/{name}` | Removes a user from a managed group |

Both changes refuse a group that is not managed, so the console cannot reach
`scout-user`, `scout-admin` or a group an operator made by hand. Adding requires an
approved Scout user. `POST /approve` also takes an optional `groups` list, so a user can
be approved and placed in managed groups in one request; a name that is not a managed
group fails the whole approval. A user's row lists their managed groups, offboarding
removes them from every managed group, and each change emits the same group-membership
admin event as the console's other actions.

In the console, a user's panel shows each managed group as a checkbox with its display
name and description. They save with the rest of the panel: for a pending user the
ticked groups are sent with the approval, and for an approved user Save sends each
changed membership after the attributes.

## Consequences

- The marker is an attribute on the group, so a realm administrator can make any
  top-level group managed by setting `scoutManagedBy` in the Keycloak admin console.
  Only realm administrators can edit group attributes.
- The realm import never deletes. A group removed from `keycloak_site_groups` stays in
  Keycloak, still managed and with its members, until someone deletes it there.
- Declaring a group that already exists adopts it: the import adds the attributes and
  keeps the members.
- The Keycloak image and the launchpad can deploy in either order. A launchpad whose
  Keycloak lacks the endpoints shows no groups.
- Issue #982 (apps declare groups in realm fragments) can reuse the endpoints and the
  console unchanged, by having the fragment reconciler set `scoutManagedBy` to the
  owning client.

## Alternatives considered

- **Keep using the Keycloak admin console.** It works, and stays the fallback, but it
  needs a realm administrator for a routine membership change.
- **Hard-code each group in the realm.** Which groups exist depends on the site's XNAT
  plugins and policies, so Scout cannot list them.
- **Take the groups from `xnat_role_reconciler_mappings`.** That ties a general
  mechanism to XNAT, and the mapping list has no place for a label or a description.

## Related

- ADR 0025 (the user console and the `scout-users` resource), ADR 0044 (the XNAT role
  reconciler, the first reader of a site group)
- Issue #982
