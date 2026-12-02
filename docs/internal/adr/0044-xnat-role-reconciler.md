# ADR 0044: XNAT Site Roles Follow Keycloak Groups Through a Scout Reconciler

**Date:** 2026-12
**Status:** Proposed
**Decision Owner:** TAG Team

## Context

An *XNAT site role* is a role that XNAT applies across the whole XNAT server, not to one
project. XNAT core defines some XNAT site roles (`Administrator`), and XNAT plugins
define others (the IQ plugin's `XnatIQ`; the IQ plugin lets users retrieve images from
the hospital's PACS (image archive) into XNAT). XNAT site roles are granted by hand in
XNAT today, so they drift from Keycloak and nothing removes a stale one. Members of the
Keycloak group `/scout-admin` should hold the XNAT site role `Administrator` and lose it
when they leave the Keycloak group; other XNAT site roles should follow other groups.

Terms used below:

- The *reconciler* is the new Scout service `xnat-role-reconciler` that this ADR adds.
  The reconciler's *in-memory copy* records which XNAT accounts hold each mapped XNAT
  site role and every Keycloak auth link (section How the reconciler works).
- An *auth link* is a row in XNAT's table `xhbm_xdat_user_auth` that ties an XNAT
  account to a sign-in method. A *Keycloak auth link* is one with `auth_method` `openid`
  and `auth_method_id` `keycloak`; its field `auth_user` holds a Keycloak username.
  XNAT's openid plugin (`openid-auth-plugin`, the XNAT plugin that signs users in
  through Keycloak) writes a Keycloak auth link at a user's first sign-in.
- A *login* is an XNAT account's username.
- The *access check* is the openid plugin's refusal of a sign-in without the Keycloak
  client role `xnat-access`, which Scout grants through the Keycloak group `/scout-user`
  and, with this ADR, through `/scout-admin`.
- An *approved Scout user* is a direct member of `/scout-user` or `/scout-admin`.
  *Offboarding* is the action in the launchpad (Scout's landing-page service) that
  removes a user from both Keycloak groups (ADR 0025).
- A *mapping* pairs one top-level Keycloak group with one XNAT site role.
- A *counted member* of a mapping is a Keycloak user who is enabled, is a direct member
  of the mapping's Keycloak group (a member of a subgroup does not count), and is an
  approved Scout user.
- A *managed account* is an XNAT account with a Keycloak auth link, other than the
  protected accounts listed in requirement 4. A managed account *belongs to counted
  members* of a mapping when every Keycloak auth link of the account names a counted
  member of that mapping. A *local account* has no Keycloak auth link.
- A *pending user* is a counted member whom no Keycloak auth link in the reconciler's
  in-memory copy of XNAT names, usually because the user has no XNAT account yet.
- A *site* is one Scout installation.

Requirements:

1. Map a Keycloak group to any XNAT site role that XNAT core or an installed XNAT plugin
   defines, and grant that XNAT site role to the managed accounts that belong to
   counted members.
2. Remove that XNAT site role from every other managed account (for example an account
   with a Keycloak auth link naming a user who left the Keycloak group or was disabled,
   deleted or offboarded), without waiting for the user
   to sign in: about one minute after the Keycloak change in normal operation. A
   delayed removal raises an alert. Requirement 11 covers a grant made by hand in XNAT.
3. Skip a mapping whose Keycloak group does not exist or cannot be read, instead of
   treating the Keycloak group as empty, and resume the mapping automatically once the
   problem is gone; removals that do not depend on that Keycloak group continue (section
   Skipped mappings). Show in Scout's monitoring, per mapping, whether XNAT matches
   Keycloak and the reason when XNAT does not.
4. Never change an XNAT account without a Keycloak auth link, or one of the *protected
   accounts*: `admin`, the accounts named by the XNAT site settings
   `primaryAdminUsername` and `receivedFileUser`, and the reconciler's own account.
5. Add no work to XNAT's handling of each incoming request, in XNAT core or in the
   openid plugin.
6. Log every change with the XNAT account, the XNAT site role and the reason.
7. Work on-prem, air-gapped and on AWS, in the Ansible lane (`make install-<component>`
   in `ansible/`) and later in the Flux lane (`deploy/`, ADR 0031).
8. Create nothing when the Ansible variable `enable_xnat` is false.
9. A problem with one mapping (its Keycloak group, its XNAT site role, or one XNAT
   account) stops only that mapping or account; every other mapping keeps working.
   Only an outage of Keycloak or XNAT, rejected reconciler credentials, an unreadable
   XNAT site setting that names a protected account, an invalid mapping list, or a
   problem with `/scout-user` or `/scout-admin` (section Skipped mappings) stops more
   than one mapping.
10. Keep the reconciler's requests to XNAT few: a request only for a Keycloak change, a
    pending user, a failed read or change, the start-up fill and the daily refresh (both
    defined in section How the reconciler works).
11. Correct a mapped XNAT site role changed by hand on a managed account within a day.

## Decision

The openid plugin keeps signing users in and keeps the access check. A new Scout
service, the reconciler, grants each mapped XNAT site role to
the managed accounts that belong to counted members and removes the XNAT site role from
every other managed account. The reconciler reads Keycloak every 60 seconds (the
*Keycloak check*) and reads XNAT only in the cases listed in requirement 10. The
reconciler compares the counted members read at each Keycloak check with the in-memory
copy of XNAT, so an unfinished change is tried again at every Keycloak check.

### What runs

The reconciler is a Python service modelled on Scout's fragment reconciler (the Scout
service that applies realm fragments to Keycloak, ADR 0037): one pod in the namespace
`xnat`, deployed from its own Helm chart. One worker thread does all
the work, so no two changes ever run at once. The reconciler sends XNAT one request at a
time, with a fixed delay between requests and a timeout on each. The reconciler keeps no
state on disk; the in-memory copy is rebuilt from XNAT after a restart.

### Source of truth

Keycloak's Admin REST API is the only source of the desired state. The reconciler names
a mapping's Keycloak group by its group path (for example `/scout-admin`) and resolves
the group IDs at every Keycloak check. The source is a Keycloak group, not a Keycloak
client role (section Rejected alternatives).

### XNAT accounts and their auth links

The reconciler reads an XNAT account's auth links with the XNAT REST endpoint
`GET /xapi/users/authDetails/{login}`. The `auth_user` of a Keycloak auth link names the
Keycloak user the XNAT account belongs to, and an XNAT account can have more than one
Keycloak auth link.

The login cannot prove which Keycloak user an account belongs to. The Keycloak usernames
`j@d` and `j_d` both give the login `j_d`, and an account migrated from an older login
pattern or linked by hand has a login unrelated to the Keycloak username. The reconciler
therefore finds a counted member's XNAT account by the auth links in the in-memory copy,
whatever the account's login.

A pending user usually stops being pending at the first sign-in to XNAT. A user stays
pending when another XNAT account already has the login that the openid plugin derives
from the Keycloak username, or when no valid login can be derived; both cases need an
operator, and an alert says so.

### How the reconciler works

1. **Keycloak check:** read the counted members of each mapping every 60 seconds.
2. **Keep an in-memory copy of XNAT:** which XNAT accounts hold each mapped XNAT site
   role, and the `auth_user` of each Keycloak auth link of every XNAT account. The
   reconciler fills the in-memory copy after start-up (the *start-up fill*) and reads
   all of it from XNAT again once a day (the *daily refresh*).
3. **Remove.** A managed account keeps a mapped XNAT site role only when the account
   belongs to counted members of the mapping; otherwise the reconciler removes the XNAT
   site role. When a user stops being a counted member, the reconciler first makes the
   *holder read*: reads again from XNAT the accounts that hold the mapping's XNAT site
   role, so that a grant made in XNAT since the daily refresh is also found, reads the
   auth links of any such account that the in-memory copy lacks, and records both
   results in the in-memory copy. Each mapping has a *saved list* of counted members,
   empty after a start-up. A user in the saved list who is no longer a counted member
   has stopped being one. The reconciler replaces the saved list with the counted
   members just read only after a Keycloak check in which the mapping
   was not skipped and the holder read was either not needed or completed, so a failed
   holder read is repeated at the next Keycloak check.
4. **Grant.** The reconciler grants a mapped XNAT site role to a managed account that
   lacks the XNAT site role and belongs to counted members of the mapping. While pending
   users exist, the reconciler reads XNAT's list of logins (`GET /xapi/users`, one
   request) every 15 minutes to find new accounts (the *pending-user read*). XNAT
   answers that request with an empty list when its query fails, so the reconciler
   treats a list without its own login as a failed read.

Before each grant or removal, the reconciler makes the *live read*: the account's auth
links and XNAT site roles from XNAT, and the Keycloak users that those auth links name
from Keycloak; the reconciler makes the change only when the reason for the change still
holds. Removals go before grants, and before requests of the daily refresh and the
start-up fill. After each removal the reconciler reads the account's XNAT site roles again
and repeats the removal while the XNAT site role remains, because XNAT keeps XNAT site
roles in two tables and XNAT 1.10.2.1 removes from only one of the two tables per request.
Before the first change after a Keycloak check, the reconciler reads the two XNAT site
settings that name protected accounts, and changes nothing while either XNAT site setting
cannot be read. After a start-up, the reconciler reads first the accounts that hold a
mapped XNAT site role and their auth links, so that removals can start before the
in-memory copy is complete. The design review
`docs/internal/xnat-role-sync-reconciler-review.md` (the *review*) describes the details.

### Skipped mappings

A *skipped* mapping gets no grant for its XNAT site role in a Keycloak check that finds
one of the problems below; every other mapping keeps working. A skipped mapping still
makes every removal whose reason the reconciler can read: from a managed account with a
Keycloak auth link naming a Keycloak user who is disabled or deleted, who is not an
approved Scout user (while `/scout-user` and `/scout-admin` can be read), or who left
the mapped Keycloak group (while that Keycloak group can be read). The reconciler tries
the mapping again at every Keycloak check, with no operator action. A *retiring
mapping* (an entry with `retire: true`, section Configuration) reads no Keycloak group
and is never skipped. Any other mapping is skipped when one of the following holds:

- the mapping's Keycloak group does not exist; a missing Keycloak group never reads as
  "no members". A Keycloak group deleted and created again under the same path is found
  by its path at the next Keycloak check;
- `/scout-user` or `/scout-admin` does not exist or cannot be read, because the
  reconciler cannot tell who is an approved Scout user: a problem with `/scout-admin`
  skips every mapping that is not retiring, and a problem with `/scout-user` skips
  every such mapping whose Keycloak group is not `/scout-admin`;
- the read of the mapping's Keycloak group failed.

When the holder read fails while XNAT answers other requests, only grants wait: the
reconciler makes every removal of step 3, using the accounts that the in-memory copy
records as holding the XNAT site role, and makes the live read of each account before the
removal.

When every request to XNAT, or every request to Keycloak, fails with a connection error,
a timeout or an answer 502, 503 or 504, XNAT or Keycloak is unavailable: the reconciler
makes no change for any mapping and tries again after a delay that grows after each
failure. When XNAT answers 401 to a request with the reconciler's XNAT session, the
reconciler signs in again at once; only a rejected sign-in makes the reconciler wait, so
that a wrong password cannot lock the reconciler's XNAT account.

### Sessions

The reconciler does not end XNAT sessions. After the reconciler removes an
XNAT site role, XNAT applies the removal at the user's next request in almost every page
and API call. In the remaining cases XNAT applies the removal only when the user's XNAT
session ends. The XNAT session ends after 8 hours without a request by default (the
Ansible variable `keycloak_token_lifespan`) and has no maximum age while requests
continue. That delay is an accepted risk until XNAT changes the behavior.

### Credentials

The reconciler holds two credentials, each mounted from a Kubernetes Secret in the
namespace `xnat`:

- **Keycloak:** the confidential Keycloak client `xnat_role_reconciler_svc` (Scout's
  `<service>_svc` pattern for a service principal), defined in Scout's realm file
  (`helm/keycloak-config-cli/files/scout-realm.json`, which keycloak-config-cli, the
  tool that applies Scout's realm file to Keycloak, loads) only
  when `enable_xnat` is true, with the Keycloak client setting `fullScopeAllowed: false`,
  Keycloak's built-in client scope `kc-admin-api`, and the Keycloak client role
  `view-users` of Keycloak's built-in client `realm-management` (read users and Keycloak
  groups, no writes), granted to the client's service-account user and placed in the
  client's scope mappings, both as for `fragment_reconciler_svc`. A realm fragment (a
  Keycloak client definition that an app ships as a ConfigMap, ADR 0037) cannot grant
  `realm-management` client roles.
- **XNAT:** a dedicated local account `xnat-role-reconciler` with the XNAT site
  roles `Administrator` (no narrower permission may change XNAT site roles) and
  `non_expiring`. XNAT's audit trail names the account as the actor of every change.
  The reconciler signs in with HTTP Basic authentication and reuses one XNAT session.
  The reconciler's pod never receives the password of the XNAT account `admin`.

### Configuration

The operator declares every mapping in one list, the Ansible variable
`xnat_role_reconciler_mappings` in `inventory.yaml`. Each entry has the fields
`keycloak_group` (a top-level group path), `xnat_role` (the XNAT site role exactly as
XNAT names it) and the optional booleans `dry_run` and `retire`. The Keycloak group can
be `/scout-admin`, `/scout-user` or a Keycloak group that an operator creates in the
Keycloak admin console, for example `/xnat-iq-reviewer`; keycloak-config-cli never
creates or changes an operator-created Keycloak group. The
default list is `/scout-admin` → `Administrator`; a site that sets the variable replaces
the whole default list and repeats the `Administrator` line when the site wants that
mapping:

```yaml
# inventory.yaml
xnat_role_reconciler_dry_run: false                # default true

xnat_role_reconciler_mappings:
  - { keycloak_group: /scout-admin, xnat_role: Administrator }
  - { keycloak_group: /xnat-iq-reviewer, xnat_role: XnatIQ }

# Ansible Vault, required when enable_xnat is true
keycloak_xnat_role_reconciler_svc_client_secret: "..."
xnat_role_reconciler_xnat_password: "..."
```

The operator chooses XNAT site roles and Keycloak groups; the reconciler adds no rule of
its own about which pairs are allowed. Some pairs are unwise: `XnatIQ` for `/scout-user`
would let every user approve retrievals from the PACS into any XNAT project. The Ansible
deploy checks the list, and the reconciler checks it again at start-up and changes nothing
for any mapping while the list is invalid (the Flux lane has no Ansible step): each XNAT
site role appears in one mapping only, each group path is top-level, each name is
non-empty, and `dry_run` and `retire` are booleans. XNAT has no REST endpoint that lists
the XNAT site roles XNAT defines (`GET /xapi/users/roles` returns the names found in the
two XNAT tables that hold XNAT site roles, including a mistyped name once granted), so
after XNAT is up the Ansible deploy reads the files
`config/roles/*-role-definition.properties` on XNAT's classpath (the directory
`WEB-INF/classes` of XNAT core and the jar file of each installed XNAT plugin), and fails
on a mapping to any other name, such as a typo or the XNAT site role of a plugin that is
not installed; in the Flux lane a bootstrap Job in the reconciler's Helm chart (section
Deployment and switching off) runs the same check. An entry with `retire: true` is exempt,
so that a mapping to a removed plugin's XNAT site role can still be retired. Tuning
values, including the 60-second interval of the Keycloak check, are fixed in the
reconciler's code; the review lists them.

- **Dry-run** (the Ansible variable `xnat_role_reconciler_dry_run`) is the default and
  stays the default: the reconciler plans and logs and applies nothing, and sends XNAT no
  request for a planned change (the plan comes from Keycloak and the in-memory copy; the
  holder read and the live read are not sent; the start-up fill, the daily refresh and
  the pending-user read still run). An entry with `dry_run: true` stays in dry-run while
  the others run live, so that an operator sees which grants made by hand a new mapping
  would remove. A mapping applies changes only when both `xnat_role_reconciler_dry_run`
  and the entry's `dry_run` are false; an entry's `dry_run: false` never overrides the
  global dry-run.
- **Retiring a mapping:** `retire: true` removes the mapping's XNAT site role from every
  managed account. A retiring mapping does not read its Keycloak group, so a retiring
  mapping also works after the Keycloak group is deleted. The operator previews with
  `dry_run: true` first and deletes the entry afterwards.
- **Sites that map `XnatIQ`** must first empty the Helm value `iqConfig.iqAdministrators`
  of the data-requests app (a separately installed app with its own Helm chart,
  `embarklabs-ai/scout-data-requests-app`), whose Job grants `XnatIQ` to the listed XNAT
  logins on every install and upgrade; such a grant to a managed account lasts until the
  next daily refresh, and a grant to a local account stays.

### Deployment and switching off

- `make install-auth` creates the Keycloak client and, new with this ADR, grants the
  Keycloak client role `xnat-access` to `/scout-admin` in Scout's realm file (so that a
  member of `/scout-admin` who is not in `/scout-user` passes the access check), both
  through keycloak-config-cli.
- `make install-xnat` deploys XNAT, then, signed in as `admin`, creates or repairs the
  XNAT account `xnat-role-reconciler` (password, enabled and verified state, the two XNAT
  site roles; because that account is an enabled, verified `Administrator`, XNAT's refusal
  to remove the last such `Administrator` never blocks a removal), writes the two Secrets
  and the NetworkPolicies, and deploys the reconciler. The reconciler's Helm chart ships
  the Grafana dashboard as a ConfigMap for Grafana's dashboard sidecar (ADR 0038).
- `make install-monitor` renders the reconciler's Grafana alert rules while
  `enable_xnat` is true and deletes them when `enable_xnat` is false.
- In the Flux lane, a bootstrap Job in the reconciler's chart creates the XNAT account.
- With `enable_xnat: false`, `make install-xnat` no longer ends at once: a new task
  deletes the reconciler and its Secrets and leaves XNAT itself untouched. When XNAT
  still runs (ADR 0026 leaves a deployed XNAT running), the task
  also disables the reconciler's XNAT account; when XNAT was never installed, the task
  does nothing; when an installed XNAT cannot be reached, the task skips that step and
  prints a warning. XNAT accounts keep their XNAT site roles. The
  Keycloak client `xnat_role_reconciler_svc` stays in Keycloak, with its secret and
  `view-users`, because Scout runs keycloak-config-cli in no-delete mode; an operator
  deletes the Keycloak client by hand. To stop changes while XNAT stays, an operator
  sets `xnat_role_reconciler_dry_run: true`.

### Operations

The reconciler logs every change with the XNAT login, the Keycloak username, the XNAT
site role and the reason, and exports Prometheus metrics. A Grafana dashboard shows,
per mapping, whether XNAT matches Keycloak and the reason when XNAT does not, and lists
the local accounts, other than the protected accounts, that hold a mapped XNAT site
role; the reconciler already reads those accounts, so the list costs no XNAT
request. Grafana alerts, each with a runbook entry, fire when:

- the reconciler stops checking, or XNAT or Keycloak cannot be reached;
- a removal is delayed, or a change keeps failing;
- a mapping is skipped, or a pending user needs an operator;
- the daily refresh has not completed;
- dry-run has had planned changes for longer than the threshold.

The review lists the alerts and their thresholds. The runbook asks for a reconciler
restart after a restore of XNAT's database.

## Security

- One pod holds an XNAT `Administrator` credential and a Keycloak `view-users`
  credential. Only that pod mounts the two Secrets (in the Flux lane, the bootstrap Job
  also mounts the reconciler's XNAT Secret and the password of `admin`);
  NetworkPolicies limit the pod's outbound connections to Keycloak and XNAT.
- Whoever can change a mapped Keycloak group can grant that mapping's XNAT site role.
  Members of `/scout-admin` hold the `realm-management` client role `realm-admin` and
  can join any Keycloak group, so a dedicated Keycloak group cannot stop them; narrowing
  `realm-admin` belongs to a Scout-wide decision on separating administrator duties.
- The live read means the in-memory copy can delay a change but never cause a wrong one.
- Disabling or deleting a Keycloak user removes the user's mapped XNAT site roles also
  while a mapping is skipped. Offboarding does the same, except that a mapping skipped
  for a problem with `/scout-user` or `/scout-admin` waits until both can be read.
- The reconciler grants only to a managed account, which has at least one Keycloak auth
  link, and only when every Keycloak auth link of the account names a counted member;
  a local account whose login equals a Keycloak username gets nothing.
- Identity is the Keycloak username, not the Keycloak user ID: a new Keycloak user who
  reuses a deleted user's username signs in to the old XNAT account (openid plugin
  behavior), and the reconciler grants the old XNAT account each mapped XNAT site role
  of a mapping in which the new user is a counted member.
- The reconciler never changes a local account that holds a mapped XNAT site role, for
  example one an administrator created before being demoted (section Operations).
- From outside the cluster, a request with the reconciler's XNAT password reaches XNAT
  only together with a session of oauth2-proxy (the proxy that signs users in to Scout
  at the ingress, ADR 0003) of an approved Scout user, because XNAT's
  Ingress requires that session and passes the HTTP Basic header through. Inside the
  cluster no NetworkPolicy limits who can reach XNAT's Service; a NetworkPolicy for the
  namespace `xnat` is a separate hardening item.
- The reconciler requests Keycloak's brief user representations and never logs profile
  data, although `view-users` allows reading every profile.

## Consequences

- A Keycloak change (promote, demote, offboard, disable, delete) for one user reaches XNAT
  within about one minute: the next Keycloak check finds the change, and the reconciler
  then sends XNAT the two site-setting reads, the holder read, and the live read and
  change for each affected account. A change to many users at once takes a few XNAT
  requests per affected account, one at a time. A grant to a pending user (including a
  user whose first XNAT sign-in came after the last daily refresh) takes effect up to 15
  minutes after the later of the user becoming a counted member and that sign-in.
- A change made in XNAT through its pages or REST API (a grant or removal made by hand,
  a new auth link) is corrected within one day, at the daily refresh; an XNAT site role
  granted again by another tool lasts until then.
- Right after a start-up (every upgrade restarts the pod), and while XNAT or Keycloak is
  slow or unavailable, a removal can be delayed.
- XNAT load: about one request per XNAT account a day for the daily refresh, up to 96
  a day for the pending-user read, and a few per change: a few hundred a day at a
  typical site and about 11,000 in an extreme case of 10,000 Keycloak users, 100
  mappings and about 10,000 XNAT accounts, one at a time. Keycloak load: a few thousand
  requests a day at a typical site, about 176,000 in that extreme case (about 122
  requests per Keycloak check; the review gives the formula).
- For operators: a new install runs in dry-run, so no member of `/scout-admin` gets
  `Administrator` from the reconciler, and the dry-run alert fires, until an operator
  reviews the planned changes and switches dry-run off. Going live removes
  `Administrator` from every managed account with a Keycloak auth link that names a
  user who is not a counted member of the `/scout-admin` mapping. A site that sets the
  mapping list without the `Administrator` line drops that mapping, and an entry deleted
  without `retire` leaves its XNAT site role in place; nothing alerts on either.
- Every member of `/scout-admin` becomes an XNAT `Administrator` with access to all
  imaging data, as every member of `/scout-admin` already administers Superset, Grafana,
  JupyterHub, MinIO and Keycloak. Least privilege for administrators is left to a
  Scout-wide decision; the default mapping then changes to a dedicated Keycloak group,
  with no code change.
- A counted member who has used XNAT only with a Keycloak token from a script (the
  openid plugin's bearer-token sign-in, which Scout configures not to create accounts)
  has no XNAT account and gets the XNAT site role after the first browser sign-in.
- Disabling XNAT accounts whose Keycloak user was deleted or renamed is out of scope;
  the reconciler removes their mapped XNAT site roles, and nobody can sign in to such an
  account through Keycloak until a Keycloak user takes the username in its Keycloak
  auth link. An XNAT alias token or open XNAT session of the account keeps working until
  the alias token expires or the XNAT session ends.
- Direct edits and restores of XNAT's database are corrected at the daily refresh, or
  at once after a reconciler restart (the runbook asks for one after a restore). More
  than one XNAT replica is out of scope.

## Rejected alternatives

### Changes in XNAT's openid plugin

- **Token-based XNAT site role sync at sign-in** (openid plugin pull request #35), the
  pattern of Scout's other services. A removal would wait for the user's next sign-in,
  and open XNAT sessions would keep the XNAT site role; every bearer-token request would
  gain database work (bounded by the 10-second cache of plugin pull request #37); and a
  missing token claim or a still-valid old token could remove or restore an XNAT site
  role wrongly.
- **A scheduled task inside the openid plugin.** XNAT would hold a Keycloak
  administrator credential and use XNAT's own threads and database connections, and
  every fix would follow the release schedule of NRG (the maintainers of XNAT).

### Other designs for the reconciler

- **A webhook from Keycloak for each change, plus a full re-read every few hours.**
  Scout's Keycloak extension (the Java code in `keycloak/event-listener/` that Scout
  loads into Keycloak) would send the reconciler the ID of each user whose
  Keycloak groups or status change, and the reconciler would update that one user's
  XNAT accounts at once. A full re-read of Keycloak and XNAT every few hours (for
  example every 4 hours) would catch what the webhook misses. Rejected because the
  gain is small for the added logic:
  - Gain: a removal in seconds instead of about one minute, and fewer Keycloak reads.
    No XNAT request is saved: the chosen design already sends XNAT nothing for a
    Keycloak check that finds no difference, and the full re-read adds XNAT requests.
  - Added logic: Scout's Keycloak extension already receives the admin events and can
    gain an outbound caller, but the reconciler would need an inbound endpoint with its
    own authentication (in the same pod, with the same XNAT `Administrator` credential,
    as the chosen design), and two procedures that decide changes, one per user and one
    for everything, which must agree and must not run over each other.
  - A call lost in a burst, during a reconciler restart, or for a change that fires no
    per-user event (a Keycloak group deleted or renamed) waits for the next full
    re-read, so a removal can be hours late unless the full re-read runs every minute,
    which is the chosen design.
- **The OPA user bundle (ADR 0021) as the source, or the bundle's S3 ETag (the file's
  content hash) as a wake-up.** The OPA user bundle is a file in MinIO that Scout's
  Keycloak extension (Java class `OpaUserBundlePublisherProviderFactory`) writes from a
  copy of every user held in Keycloak's memory. Rejected because:
  - The copy can go stale with no error. The Keycloak extension fills the copy once at
    Keycloak start-up and then changes the copy only on Keycloak admin events about a
    user or a group membership. A Keycloak group that is deleted or renamed fires
    neither event, and nothing re-reads Keycloak until Keycloak restarts. A stale copy
    means a missed removal.
  - The bundle lists each user's Keycloak groups by name, not path (Java method
    `GroupModel::getName`), so `/scout-admin` cannot be told apart from a subgroup that
    has the same name.
  - The bundle replaces only Keycloak reads, which cost Keycloak little, and saves no
    XNAT request, which is the load that matters.
  - The reconciler would need a MinIO credential and would receive every user's data
    access attributes, which the reconciler does not need.
  - As a wake-up only, the ETag adds a second trigger, and the Keycloak check is still
    needed to cover what the bundle misses.
- **Reading the accounts of every mapped XNAT site role from XNAT at every Keycloak
  check:** about 144,000 XNAT requests a day in the extreme case, nearly all of which
  find nothing. A site with one or two mappings would send only 1,440 to 2,880 a day,
  but the design must hold for the extreme case, and two modes would double the logic.
- **XNAT's REST endpoint `GET /xapi/users/rolemap`:** one long request that queries
  every XNAT site role in XNAT.
- **XNAT's workflow history as a change feed:** no REST endpoint returns XNAT site role
  changes since a time, and restores and direct database edits write no workflow rows.
- **Inferring an account's Keycloak user from its login:** wrong for migrated,
  hand-linked and colliding accounts, which is a missed removal.
- **Keycloak's admin-events feed:** needs the `realm-management` client role
  `view-events`, which exposes every admin event and every user's sign-in history.
- **A Keycloak extension (SPI) that writes to XNAT:** Keycloak would hold an XNAT
  `Administrator` credential, and nothing would repair a change made in XNAT.
- **Keycloak client roles instead of Keycloak groups:** the reconciler would have to
  resolve direct grants, Keycloak composite roles and subgroups, a Keycloak client role
  granted to a user directly survives offboarding, and Scout's no-delete mode leaves
  removed Keycloak client roles in Keycloak.
- **Mappings declared on entries of the Ansible variable `xnat_plugins` or by
  separately installed apps:** XNAT core's site roles have no plugin entry, and any app
  could map its own Keycloak client role.
- **A dedicated `/xnat-admins` Keycloak group for `Administrator` now:** no enforcement
  while members of `/scout-admin` hold `realm-admin`.
- **Several Keycloak groups for one XNAT site role:** Scout has no use case today.
- **A Kubernetes CronJob:** a new pod and an XNAT sign-in at every Keycloak check.
- **The XNAT account `admin` as the credential:** an outdated password would lock `admin`.

## Dependencies and follow-ups

- Request from NRG an XNAT endpoint that returns every Keycloak auth link (login and
  `auth_user`) in one response. XNAT returns auth links only per account today (one SQL
  query per request), so the start-up fill and the daily refresh cost about 10,000 XNAT
  requests in the extreme case. The bulk endpoint would cost XNAT one query over the
  table `xhbm_xdat_user_auth`, like the all-accounts query of XNAT's existing
  `GET /xapi/users/profiles`, and about 1 MB of response for 10,000 accounts (estimate).
