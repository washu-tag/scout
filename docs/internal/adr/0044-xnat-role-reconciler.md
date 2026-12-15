# ADR 0044: XNAT Site Roles Follow Keycloak Groups Through a Scout Reconciler

**Date:** 2026-12 **Status:** Accepted **Decision Owner:** TAG Team

> **Amended by ADR 0049:** the reconciler also creates, disables and enables XNAT accounts
> so that a managed account is enabled while its user is an enabled approved Scout user
> (*account sync*), switched off by default. Requirement 10 and the load figures gain the
> reads and XNAT requests of account sync. While account sync is live, a pending user
> usually gets an account at a following Keycloak check instead of at a first sign-in, ADR
> 0049's blocked-user alert replaces the pending-user alert, and the consequences below
> for a grant to a pending user, for script-only users, and for the accounts of deleted or
> renamed users no longer hold, apart from XNAT sessions that are already open, which ADR
> 0049 leaves out of its scope.

## Context

An *XNAT site role* is a role that XNAT applies across the whole XNAT server, not to one
project. XNAT core defines some XNAT site roles (`Administrator`), and XNAT plugins
define others. XNAT site roles are granted by hand in XNAT today, so they drift from
Keycloak and nothing removes a stale one. Members of the Keycloak group `/scout-admin`
should hold the XNAT site role `Administrator` and lose it when they leave the Keycloak
group; other XNAT site roles should follow other groups.

Terms used below:

- The *reconciler* is the new Scout service `xnat-role-reconciler` that this ADR adds.
  The reconciler's *in-memory copy* records which XNAT accounts hold each mapped XNAT
  site role and every Keycloak auth link (section How the reconciler works).
- An *auth link* is a row in XNAT's table `xhbm_xdat_user_auth` that ties an XNAT account
  to a sign-in method. A *Keycloak auth link* is one with `auth_method` `openid` and
  `auth_method_id` `keycloak`; its field `auth_user` holds a Keycloak username. XNAT's
  openid plugin (`openid-auth-plugin`, the XNAT plugin that signs users in through
  Keycloak) writes a Keycloak auth link at a user's first sign-in. Keycloak stores
  usernames in lowercase, so the `auth_user` that the openid plugin writes is lowercase.
  The reconciler compares `auth_user` with Keycloak usernames exactly, as XNAT does at
  sign-in: a Keycloak auth link added by hand as `JDoe` names no Keycloak user, so the
  user `jdoe` can neither sign in through it nor get a mapped XNAT site role on that
  account.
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
   defines, and grant that XNAT site role to the managed accounts that belong to counted
   members.
2. Remove that XNAT site role from every other managed account (for example an account
   with a Keycloak auth link naming a user who left the Keycloak group or was disabled,
   deleted or offboarded), without waiting for the user to sign in: about one minute
   after the Keycloak change in normal operation. A delayed removal raises an alert.
   Requirement 11 covers a grant made by hand in XNAT.
3. Skip a mapping whose Keycloak group does not exist or cannot be read, instead of
   treating the Keycloak group as empty, and a mapping whose XNAT site role XNAT does not
   define, and resume the mapping automatically once the problem is gone. A skipped
   mapping keeps making the removals that do not depend on its Keycloak group, unless
   XNAT does not define its XNAT site role (section Skipped mappings). Show in Scout's
   monitoring, per mapping, whether XNAT matches Keycloak and the reason for a mismatch.
4. Never change an XNAT account without a Keycloak auth link, or one of the *protected
   accounts*: `admin`, the accounts named by the XNAT site settings
   `primaryAdminUsername` and `receivedFileUser`, and the reconciler's own account. The
   reconciler also never changes an *unreadable account*: an XNAT account whose login
   is not a letter followed by up to 63 letters, digits, `_`, `-`, `'` or `.`, or whose
   auth-link read XNAT answers with 400, so the reconciler cannot read the account's
   auth links. The reconciler logs each unreadable account and exports the number of
   unreadable accounts as a Prometheus metric. An unreadable account is not a failed
   read and raises no alert; an operator changes its XNAT site roles by hand.
5. Add no work to XNAT's handling of each incoming request, in XNAT core or in the openid
   plugin.
6. Log every change with the XNAT account, the XNAT site role and the reason.
7. Work on-prem, air-gapped and on AWS, in the Ansible lane (`make install-<component>`
   in `ansible/`) and later in the Flux lane (`deploy/`, ADR 0031).
8. Create nothing when the Ansible variable `enable_xnat` is false.
9. A problem with one mapping (its Keycloak group, its XNAT site role, or one XNAT
   account) stops only that mapping or account; every other mapping keeps working. Only
   an outage of Keycloak or XNAT, rejected reconciler credentials, an unreadable XNAT
   site setting that names a protected account, an invalid mapping list, or a problem
   with `/scout-user` or `/scout-admin` (section Skipped mappings) stops more than one
   mapping.
10. Keep the reconciler's requests to XNAT few: one request per mapping at each Keycloak
    check (the holder read), and otherwise a request only for a holder whose auth links
    the reconciler lacks, a holder recorded as local (at most every 15 minutes), a
    change, a pending user, a failed read, the list of defined XNAT site roles while a
    mapping is skipped for an undefined XNAT site role, the two XNAT site settings that
    name protected accounts while a mapping is in dry-run, the start-up fill and the
    daily refresh (all defined in section How the reconciler works).
    (Amended by ADR 0049: account sync adds its reads and its create, enable, disable
    and verified-flag requests.)
11. Correct a mapped XNAT site role granted or removed by hand on a managed account
    within about a minute, and a change to an account's auth links within a day.

## Decision

The openid plugin keeps signing users in and keeps the access check. A new Scout service,
the reconciler, grants each mapped XNAT site role to the managed accounts that belong to
counted members and removes the XNAT site role from every other managed account. The
reconciler reads Keycloak every 60 seconds (the *Keycloak check*) and, at each Keycloak
check, which accounts hold each mapped XNAT site role in XNAT; other XNAT reads happen
only in the cases listed in requirement 10. The reconciler compares the two at every
Keycloak check, so an unfinished change is tried again at the next one.

### What runs

The reconciler is a Python service modelled on Scout's fragment reconciler (the Scout
service that applies realm fragments to Keycloak, ADR 0037): one pod in the namespace
`xnat`, deployed from its own Helm chart. One worker thread does all the work, so no two
changes ever run at once. The reconciler sends XNAT one request at a time, with a short
pause between requests and a timeout on each request. The reconciler keeps no state on
disk; the in-memory copy is rebuilt from XNAT after a restart.

### Source of truth

Keycloak's Admin REST API is the only source of the desired state. The reconciler names a
mapping's Keycloak group by its group path (for example `/scout-admin`) and resolves the
group IDs at every Keycloak check. The source is a Keycloak group, not a Keycloak client
role (section Rejected alternatives).

### XNAT accounts and their auth links

The reconciler reads an XNAT account's auth links with the XNAT REST endpoint `GET
/xapi/users/authDetails/{login}`. The `auth_user` of a Keycloak auth link names the
Keycloak user the XNAT account belongs to, and an XNAT account can have more than one
Keycloak auth link.

The login cannot prove which Keycloak user an account belongs to. The Keycloak usernames
`j@d` and `j_d` both give the login `j_d`, and an account migrated from an older login
pattern or linked by hand has a login unrelated to the Keycloak username. XNAT compares
logins case-sensitively while Keycloak stores usernames in lowercase, so a local account
`JDoe` does not hold the derived login `jdoe`, and the openid plugin creates a second
account `jdoe` at the user's first sign-in. The reconciler
therefore finds a counted member's XNAT account by the auth links in the in-memory copy,
whatever the account's login.

A pending user usually stops being pending at the first sign-in to XNAT. A user stays
pending when another XNAT account already has the login that the openid plugin derives
from the Keycloak username, or when no valid login can be derived; both cases need an
operator, and an alert says so. (Amended by ADR 0049: while account sync is
live, the reconciler creates the account at a following Keycloak check, unless the user
is one of ADR 0049's blocked users.)

### How the reconciler works

1. **Keycloak check:** read the counted members of each mapping every 60 seconds.
2. **Holder read:** at each Keycloak check, read from XNAT the accounts that hold each
   mapped XNAT site role (`GET /xapi/users/roles/{role}`, one request per mapping), so
   that a grant or removal made by hand in XNAT is found within a minute. The
   reconciler skips the holder read of a Keycloak check while a holder read, removal or
   auth-link read of an earlier Keycloak check still waits, and skips at most one holder
   read while only grants of an earlier Keycloak check wait, so that a long run of
   grants delays finding a grant or removal made by hand by at most one Keycloak check.
3. **Keep an in-memory copy of XNAT's auth links:** the `auth_user` of each Keycloak auth
   link of every XNAT account. The reconciler fills it after start-up (the *start-up
   fill*), reads all of it from XNAT again once a day (the *daily refresh*), and at each
   Keycloak check reads the auth links of a holder that the copy lacks. The auth links of
   a holder recorded as local, other than a protected account (which the reconciler never
   changes), are read again 15 minutes after their last read, taking
   turns with the requests of the start-up fill and the daily refresh, so that an account
   linked to Keycloak by hand is found within about 15 minutes.
4. **Remove.** A managed account keeps a mapped XNAT site role only when the account
   belongs to counted members of the mapping; otherwise the reconciler removes the XNAT
   site role.
5. **Grant.** The reconciler grants a mapped XNAT site role to a managed account that
   lacks the XNAT site role and belongs to counted members of the mapping. While pending
   users exist, the reconciler reads XNAT's list of logins (`GET /xapi/users`, one
   request) every 15 minutes to find new accounts (the *pending-user read*). XNAT answers
   that request with an empty list when its query fails, so the reconciler treats a list
   without its own login as a failed read. (Amended by ADR 0049: while account sync is
   live, the reconciler grants no XNAT site role to a disabled account or to an account
   with an ADR 0049 fixed-path login (whose enabled flag the live read cannot return), and
   ADR 0049's 15-minute read of XNAT's user list replaces the pending-user read.)

Before each grant or removal, the reconciler makes the *live read*: the account's auth
links and XNAT site roles from XNAT, and the Keycloak users that those auth links name
from Keycloak; the reconciler makes the change only when the reason for the change still
holds. The reconciler writes the auth links and XNAT site roles that the live read found
into the in-memory copy, whether it makes the change or not, so a change that the live
read stopped is not planned again from a stale in-memory copy. Removals go before grants.
The reads, removals and grants of a Keycloak check go before the requests of the start-up
fill, the daily refresh, the pending-user read and the repeated auth-link reads, except
that those other requests take up to a quarter of XNAT's time while both kinds wait, so a
slow XNAT delays those other requests instead of stopping them for good. After three XNAT
requests in a row fail, the reconciler sends no XNAT request for 60 seconds (the *XNAT
back-off*); an XNAT request of a Keycloak check that XNAT did not answer earns the other
requests no XNAT time. Each removal is one request, followed by a read of the account's
XNAT site roles. XNAT keeps XNAT site roles in two tables and XNAT 1.10.2.1 removes from
only one of the two tables per request, so
an older account can still hold the XNAT site role
after a successful removal; the removal then stays due, the next Keycloak check sends the
next request, and a removal that stays due raises the delayed-removal alert. Before the
first change after a Keycloak check, the reconciler reads the two XNAT site settings that
name protected accounts, and changes nothing while either XNAT site setting cannot be
read (an XNAT answer 403 stops all XNAT requests, section Skipped mappings). After a
start-up, the reconciler reads first the accounts that hold a mapped XNAT
site role and their auth links, so that removals can start before the in-memory copy is
complete.

### Skipped mappings

A *skipped* mapping gets no grant for its XNAT site role in a Keycloak check that finds
one of the problems below; every other mapping keeps working. A skipped mapping still
makes every removal whose reason the reconciler can read: from a managed account with a
Keycloak auth link naming a Keycloak user who is disabled or deleted, who is not an
approved Scout user (while `/scout-user` and `/scout-admin` can be read), or who left the
mapped Keycloak group (while that Keycloak group can be read). A mapping skipped because
XNAT does not define its XNAT site role makes no removal either. The reconciler tries a
skipped mapping again at every Keycloak check, with no operator action. A *retiring
mapping* (an entry with `retire: true`, section Configuration) reads no Keycloak group
and is never skipped. Any other mapping is skipped when one of the following holds:

- the mapping's Keycloak group does not exist (a missing Keycloak group never reads as
  "no members"; a Keycloak group created again under the same path is found by path);
- `/scout-user` or `/scout-admin` does not exist or cannot be read, because the
  reconciler cannot tell who is an approved Scout user. A mapping whose Keycloak group is
  `/scout-user` or `/scout-admin` needs only its own Keycloak group, because every direct
  member of either group is an approved Scout user: a problem with `/scout-admin` skips
  every mapping whose Keycloak group is not `/scout-user`, and a problem with
  `/scout-user` skips every mapping whose Keycloak group is not `/scout-admin`;
- the read of the mapping's Keycloak group failed;
- XNAT does not define the mapping's XNAT site role.

When a holder read fails, other than with an XNAT answer 403, while XNAT answers other
requests, the reconciler uses the last
holder list it read for that mapping; every change still waits for its live read, so a
stale list can delay a change but never cause a wrong one. Until a mapping's first holder
read succeeds, the reconciler changes nothing for that mapping. A failed read of an
account's auth links is repeated 60 seconds later when the account holds a mapped XNAT
site role, and 15 minutes later otherwise. (Amended by ADR 0049: while account sync is
live and an enabled approved Scout user who is not a blocked user has no account, the read
is repeated 60 seconds later.)

When every request to XNAT, or every request to Keycloak, fails with a connection error,
a timeout or an answer 502, 503 or 504, XNAT or Keycloak is unavailable: the reconciler
makes no change for any mapping and tries again every 60 seconds, the Keycloak-check
interval, until the service answers: a try sends no more than a Keycloak check does, so a
longer delay would not spare XNAT or Keycloak and would only delay removals after the
outage. When XNAT answers 401 to a request with the reconciler's XNAT session, the
reconciler signs in again at once.

When XNAT refuses the reconciler's credentials, the reconciler can change nothing, and
each further sign-in counts toward XNAT locking the account. After one refusal the
reconciler stops sending XNAT requests until its password changes, it restarts (`make
install-xnat` restarts it after repairing the account), or 6 hours pass (then one
sign-in), and a critical alert fires. A refused Keycloak credential raises the same
alert. The reconciler also treats an XNAT answer 403 as a refusal of its credentials,
for example after the reconciler's XNAT account lost `Administrator`, unless the request
is a read of one account's auth links, flags or XNAT site roles, a grant or a removal
(Amended by ADR 0049: the read of one account's flags is ADR 0049's, and a 403 to ADR
0049's other requests is a refusal); granting `Administrator` back by hand does not make
the reconciler resume.

### Sessions

The reconciler does not end XNAT sessions. After the reconciler removes an XNAT site
role, XNAT applies the removal at the user's next request in almost every page and API
call. In the remaining cases XNAT applies the removal only when the user's XNAT session
ends. The XNAT session ends after 8 hours without a request by default (the Ansible
variable `keycloak_token_lifespan`) and has no maximum age while requests continue. That
delay is an accepted risk until XNAT changes the behavior.

### Credentials

The reconciler holds two credentials, each mounted from a Kubernetes Secret in the
namespace `xnat`:

- **Keycloak:** the confidential Keycloak client `xnat_role_reconciler_svc` (Scout's
  `<service>_svc` pattern for a service principal), defined in Scout's realm file
  (`helm/keycloak-config-cli/files/scout-realm.json`, which keycloak-config-cli, the tool
  that applies Scout's realm file to Keycloak, loads) only when `enable_xnat` is true,
  with the Keycloak client setting `fullScopeAllowed: false`, Keycloak's built-in client
  scope `kc-admin-api`, and the Keycloak client role `view-users` of Keycloak's built-in
  client `realm-management` (read users and Keycloak groups, no writes), granted to the
  client's service-account user and placed in the client's scope mappings, both as for
  `fragment_reconciler_svc`. A realm fragment (a Keycloak client definition that an app
  ships as a ConfigMap, ADR 0037) cannot grant `realm-management` client roles.
- **XNAT:** a dedicated local account `xnat-role-reconciler` with the XNAT site roles
  `Administrator` (no narrower permission may change XNAT site roles) and `non_expiring`.
  XNAT's audit trail names the account as the actor of every change. The reconciler signs
  in with HTTP Basic authentication and reuses one XNAT session. The reconciler's pod
  never receives the password of the XNAT account `admin`.

### Configuration

The operator declares every mapping in one list, the Ansible variable
`xnat_role_reconciler_mappings` in `inventory.yaml`. Each entry has the fields
`keycloak_group` (a top-level group path), `xnat_role` (the XNAT site role exactly as
XNAT names it) and the optional booleans `dry_run` and `retire`. The Keycloak group can
be `/scout-admin`, `/scout-user` or a Keycloak group that an operator creates in the
Keycloak admin console, for example `/xnat-form-manager`; keycloak-config-cli never
creates or changes an operator-created Keycloak group. The default list is `/scout-admin`
→ `Administrator`; a site that sets the variable replaces the whole default list and
repeats the `Administrator` line when the site wants that mapping:

```yaml
# inventory.yaml
xnat_role_reconciler_dry_run: true    # default false; set before upgrading an XNAT

xnat_role_reconciler_mappings:
  - { keycloak_group: /scout-admin, xnat_role: Administrator }
  - { keycloak_group: /xnat-form-manager, xnat_role: CustomFormManager }

# Ansible Vault, required when enable_xnat is true
keycloak_xnat_role_reconciler_svc_client_secret: "..."
xnat_role_reconciler_xnat_password: "..."
```

The operator chooses XNAT site roles and Keycloak groups; the reconciler adds no rule of
its own about which pairs are allowed. Some pairs are unwise: an XNAT plugin's XNAT site
role mapped to `/scout-user` gives every user that plugin's site-wide permissions. The
Ansible deploy checks the list, and the reconciler checks it again at start-up and
changes nothing for any mapping while the list is invalid (the Flux lane has no Ansible
step): each XNAT site role appears in one mapping only, each group path is top-level,
each name is non-empty, and `dry_run` and `retire` are booleans. The reconciler also
skips a mapping whose XNAT site role XNAT does not define, such as a typo or the XNAT
site role of a plugin that is not installed, and changes nothing for it; XNAT lists the
XNAT site roles that XNAT core and the installed XNAT plugins define (`GET
/data/services/features?type=admin`), which the reconciler reads at start-up, at each
daily refresh, and at each Keycloak check while a mapping is skipped for an undefined XNAT
site role; until the first read, no mapping grants. XNAT loads the XNAT site roles of a
newly installed plugin at its own restart, so a mapping skipped for that plugin's XNAT
site role resumes within about two minutes of that restart. After a plugin is removed,
the reconciler sees the plugin's XNAT site role as undefined at the next daily refresh at
the latest; until then the mapping keeps granting and removing an XNAT site role that no
installed XNAT plugin defines. An entry with `retire: true` is exempt, so that a mapping
to a removed plugin's XNAT site role can still be retired. The
intervals in this ADR are fixed in the reconciler; neither the inventory nor the chart
sets them.

- **Dry-run** (the Ansible variable `xnat_role_reconciler_dry_run`, default false) is a
  step for a site that upgrades an existing XNAT with grants made by hand: the operator
  sets it before upgrading, reviews the planned removals, then switches it off. A new
  install has no grants made by hand to protect and runs live. In dry-run the reconciler
  plans and logs and applies nothing, and sends XNAT no request for a planned change (the
  live read is not sent; the holder read, the start-up fill, the daily refresh and the
  pending-user read still run). So that the plan leaves out the accounts that live mode
  would leave out, the reconciler reads the two XNAT site settings that name protected
  accounts at every Keycloak check while a mapping is in dry-run, before the holder reads,
  and logs no planned change while either XNAT site setting cannot be read. An entry
  with `dry_run: true` stays in dry-run while the others run live, so that an operator
  sees which grants made by hand a new mapping would remove. A mapping applies changes
  only when both `xnat_role_reconciler_dry_run` and the entry's `dry_run` are false; an
  entry's `dry_run: false` never overrides the global dry-run.
- **Retiring a mapping:** `retire: true` removes the mapping's XNAT site role from every
  managed account. A retiring mapping does not read its Keycloak group, so a retiring
  mapping also works after the Keycloak group is deleted. The operator previews with
  `dry_run: true` first and deletes the entry afterwards.
- **Sites that map an XNAT site role that a Pluggable App also grants** must first turn
  that grant off. A Pluggable App's install can grant an XNAT plugin's XNAT site role to
  listed XNAT logins at every install and upgrade; the reconciler removes such a grant
  from a managed account within a minute, and a grant to a local account stays.

### Deployment and switching off

- `make install-auth` creates the Keycloak client and, new with this ADR, grants the
  Keycloak client role `xnat-access` to `/scout-admin` in Scout's realm file (so that a
  member of `/scout-admin` who is not in `/scout-user` passes the access check), both
  through keycloak-config-cli.
- `make install-xnat` deploys XNAT, then, signed in as `admin`, creates or repairs the
  XNAT account `xnat-role-reconciler` (password, enabled and verified state, the two XNAT
  site roles; because that account is an enabled, verified `Administrator`, XNAT's
  refusal to remove the last such `Administrator` never blocks a removal), writes the two
  Secrets and the NetworkPolicies, and deploys the reconciler, restarting a reconciler
  that was already running when the repair changed the XNAT account. An empty login
  list from XNAT stops the deploy before any change, because XNAT answers its login list
  with an empty list when the query fails. The reconciler's Helm chart ships the Grafana
  dashboard as a ConfigMap for Grafana's dashboard sidecar (ADR 0038).
- `make install-monitor` renders the reconciler's Grafana alert rules while `enable_xnat`
  is true and deletes them when `enable_xnat` is false.
- With `enable_xnat: false`, `make install-xnat` no longer ends at once: a new task
  deletes the reconciler and its Secrets and leaves XNAT itself untouched. When XNAT
  still runs (ADR 0026 leaves a deployed XNAT running), the task also disables the
  reconciler's XNAT account; when XNAT was never installed, the task does nothing; when
  an installed XNAT cannot be reached, the task skips that step and prints a warning.
  XNAT accounts keep their XNAT site roles. The Keycloak client
  `xnat_role_reconciler_svc` stays in Keycloak, with its secret and `view-users`, because
  Scout runs keycloak-config-cli in no-delete mode; an operator deletes the Keycloak
  client by hand. To stop changes while XNAT stays, an operator sets
  `xnat_role_reconciler_dry_run: true`.

### Operations

The reconciler logs every change with the XNAT login, the Keycloak username, the XNAT
site role and the reason, and exports Prometheus metrics. A Grafana dashboard shows, per
mapping, whether XNAT matches Keycloak and the reason when XNAT does not, and lists the
local accounts, other than the protected accounts, that hold a mapped XNAT site role; the
reconciler already reads those accounts, so the list costs no XNAT request. Grafana
alerts, each with a runbook entry, fire when:

- XNAT or Keycloak refuses the reconciler's credentials (critical, within a minute);
- no Keycloak check has completed for 10 minutes, or XNAT or Keycloak has been
  unreachable for 10 minutes;
- a removal has been due for 15 minutes, 3 changes to one mapped XNAT site role failed
  within 30 minutes, or 4 XNAT reads failed within an hour;
- a mapping has been skipped for 5 minutes, or a pending user has needed an operator for
  an hour (Amended by ADR 0049: while account sync is live, ADR 0049's blocked-user
  alert replaces the pending-user alert);
- no start-up fill or daily refresh has completed for 26 hours;
- dry-run has had planned changes for 90% of the last 24 hours;
- the pod restarted 3 times within 30 minutes, or the reconciler hit an unexpected error.

## Security

- One pod holds an XNAT `Administrator` credential and a Keycloak `view-users`
  credential. Only that pod mounts the two Secrets; NetworkPolicies limit the pod's
  outbound connections to Keycloak and XNAT.
- Whoever can change a mapped Keycloak group can grant that mapping's XNAT site role.
  Members of `/scout-admin` hold the `realm-management` client role `realm-admin` and can
  join any Keycloak group, so a dedicated Keycloak group cannot stop them; narrowing
  `realm-admin` belongs to a Scout-wide decision on separating administrator duties.
- The live read means the in-memory copy can delay a change but never cause a wrong one.
- Disabling or deleting a Keycloak user removes the user's mapped XNAT site roles also
  while a mapping is skipped. Offboarding does the same, except that a mapping skipped
  for a problem with `/scout-user` or `/scout-admin` waits until both can be read.
- The reconciler grants only to a managed account, which has at least one Keycloak auth
  link, and only when every Keycloak auth link of the account names a counted member; a
  local account whose login equals a Keycloak username gets nothing.
- Identity is the Keycloak username, not the Keycloak user ID: a new Keycloak user who
  reuses a deleted user's username signs in to the old XNAT account (openid plugin
  behavior), and the reconciler grants the old XNAT account each mapped XNAT site role of
  a mapping in which the new user is a counted member. (Amended by ADR 0049: while account
  sync is live, the old account is disabled about a minute after the deletion, and enabled
  again, with the mapped XNAT site roles, once the new user is an enabled approved Scout
  user.)
- The reconciler never changes a local account that holds a mapped XNAT site role, for
  example one an administrator created before being demoted (section Operations).
- From outside the cluster, a request with the reconciler's XNAT password reaches XNAT
  only together with a session of oauth2-proxy (the proxy that signs users in to Scout at
  the ingress, ADR 0003) of a user who holds the Keycloak client role
  `oauth2-proxy-user`, which is granted to `/scout-user` and `/scout-admin`, because
  XNAT's Ingress requires that session and passes the HTTP Basic header through. Inside
  the cluster no NetworkPolicy limits who can reach XNAT's Service; a NetworkPolicy for
  the namespace `xnat` is a separate hardening item.
- The reconciler requests Keycloak's brief user representations and never logs profile
  data, although `view-users` allows reading every profile.

## Consequences

- A Keycloak change (promote, demote, offboard, disable, delete) for one user reaches
  XNAT within about one minute: the next Keycloak check finds the change, and the
  reconciler then sends XNAT the two site-setting reads, the holder read, and the live
  read and change for each affected account. A change to many users at once takes a few
  XNAT requests per affected account, one at a time. A grant to a pending user (including
  a user whose first XNAT sign-in came after the last daily refresh) takes effect up to
  15 minutes after the later of the user becoming a counted member and that sign-in.
  (Amended by ADR 0049: while account sync is live, the grant comes a Keycloak
  check after account sync creates the account.)
- A mapped XNAT site role granted or removed in XNAT through its pages or REST API, by
  hand or by another tool, is corrected within about a minute, at the next holder read. A
  change to an account's auth links is picked up at the daily refresh, except on an
  account that holds a mapped XNAT site role while recorded as local, which is re-read
  every 15 minutes (later with many such accounts or while XNAT is slow); so
  a grant to a pending user whose Keycloak auth link was added by hand to an existing
  account waits for the daily refresh.
- Right after a start-up (every upgrade restarts the pod), and while XNAT or Keycloak is
  slow or unavailable, a removal can be delayed.
- XNAT load (Amended by ADR 0049: plus account sync's reads and its create, enable,
  disable and verified-flag requests):
  1,440 requests a day per mapping for the holder read, about one per XNAT
  account a day for the daily refresh, up to 96 a day for the pending-user read, and a
  few per change. Three more reads normally send nothing: up to 96 a day for each holder
  recorded as local other than a protected account, up to 1,440 a day while a mapping is
  skipped for an undefined XNAT site role, and up to 2,880 a day while a mapping is in
  dry-run. In all: about 2,000 to 5,000 a day at a typical site (1 to 3 mappings) and
  about 25,000 in a worst case of 10,000 Keycloak users, 10 mappings (more than the XNAT
  site roles XNAT core and common plugins define) and about 10,000 XNAT accounts, one at
  a time. Keycloak load: a few thousand requests a day at a typical site, about 46,000 in
  that worst case (about 32 per Keycloak check: the top-level groups, 100 per request;
  the members of each mapped Keycloak group and of `/scout-user` and `/scout-admin`, 500
  per request; and 2 per live read).
- For operators: a new install runs live, so members of `/scout-admin` get
  `Administrator` at the first Keycloak check. A site that upgrades an existing XNAT
  without setting dry-run first goes live at once (the upgrade note says so). Going live
  removes `Administrator` from every managed account with a Keycloak auth link that names
  a user who is not a counted member of the `/scout-admin` mapping. A site that sets the
  mapping list without the `Administrator` line drops that mapping, and an entry deleted
  without `retire` leaves its XNAT site role in place; nothing alerts on either.
- Every member of `/scout-admin` becomes an XNAT `Administrator` with access to all
  imaging data, as every member of `/scout-admin` already administers Superset, Grafana,
  JupyterHub, MinIO and Keycloak. Least privilege for administrators is left to a
  Scout-wide decision; the default mapping then changes to a dedicated Keycloak group,
  with no code change.
- A counted member who has used XNAT only with a Keycloak token from a script (the openid
  plugin's bearer-token sign-in, which Scout configures not to create accounts) has no
  XNAT account and gets the XNAT site role after the first browser sign-in.
  (Amended by ADR 0049: while account sync is live, such a user gets an
  account unless ADR 0049 makes the user a blocked user.)
- Disabling XNAT accounts whose Keycloak user was deleted or renamed is out of scope; the
  reconciler removes their mapped XNAT site roles, and nobody can sign in to such an
  account through Keycloak until a Keycloak user takes the username in its Keycloak auth
  link. An XNAT alias token or open XNAT session of the account keeps working until the
  alias token expires or the XNAT session ends. (Amended by ADR 0049: while account sync
  is live, the reconciler disables such accounts, and XNAT then refuses their alias
  tokens.)
- Direct edits and restores of XNAT's database are corrected within a minute for mapped
  XNAT site roles, and at the daily refresh, or at once after a reconciler restart (the
  runbook asks for one after a restore), for auth links. More than one XNAT replica is
  out of scope.

## Rejected alternatives

### Changes in XNAT's openid plugin

- **Token-based XNAT site role sync at sign-in** (openid plugin pull request #35), the
  pattern of Scout's other services. A removal would wait for the user's next sign-in,
  and open XNAT sessions would keep the XNAT site role; and a token that carries the
  claim without the role, such as one issued to a client whose scope leaves the role out,
  would remove an XNAT site role, a still-valid old token would restore one, and a token
  that leaves the claim out (as Keycloak does for a user with no roles left) would keep
  one.
- **A scheduled task inside the openid plugin.** XNAT would hold a Keycloak administrator
  credential and use XNAT's own threads and database connections, and every fix would
  follow the release schedule of NRG (the maintainers of XNAT).

### Other designs for the reconciler

- **A webhook from Keycloak for each change, plus a full re-read every few hours.**
  Scout's Keycloak extension (the Java code in `keycloak/event-listener/` that Scout
  loads into Keycloak) would send the reconciler each changed user's ID, and a full
  re-read every few hours would catch what the webhook misses. The gain is a removal in
  seconds instead of about one minute and fewer Keycloak reads; no XNAT request is saved.
  The cost is an inbound endpoint with its own authentication in the pod that holds the
  XNAT `Administrator` credential, and two procedures that decide changes (per user and
  for everything) that must agree and never overlap. A call lost in a burst or a restart,
  or a change that fires no per-user event (a Keycloak group deleted or renamed), waits
  for the next full re-read.
- **The OPA user bundle (ADR 0021) as the source, or its S3 ETag (the file's content
  hash) as a wake-up.** Scout's Keycloak extension (Java class
  `OpaUserBundlePublisherProviderFactory`) writes the bundle to MinIO from a copy of
  every user. The copy is filled at Keycloak start-up and then changed only on Keycloak
  admin events about a user or a group membership, so a Keycloak group deleted or renamed
  leaves it stale with no error until Keycloak restarts: a missed removal. The bundle
  lists groups by name, not path (Java method `GroupModel::getName`), so `/scout-admin`
  cannot be told apart from a subgroup with the same name. The bundle saves only Keycloak
  reads and no XNAT request; the reconciler would need a MinIO credential and would
  receive every user's data access attributes. As a wake-up only, the ETag adds a second
  trigger and the Keycloak check is still needed.
- **Reading the accounts that hold a mapped XNAT site role only after a Keycloak change**
  (a saved list of counted members detects a user who left, and triggers the read): saves
  one XNAT request per mapping a minute, but a grant made by hand in XNAT,
  `Administrator` included, would stay until the daily refresh, and the trigger needs its
  own state and rules.
- **XNAT's REST endpoint `GET /xapi/users/rolemap`:** one long request that queries every
  XNAT site role in XNAT.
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
- **Mappings declared on entries of the Ansible variable `xnat_plugins` or by separately
  installed apps:** XNAT core's site roles have no plugin entry, and any app could map
  its own Keycloak client role.
- **A dedicated `/xnat-admins` Keycloak group for `Administrator` now:** no enforcement
  while members of `/scout-admin` hold `realm-admin`.
- **Several Keycloak groups for one XNAT site role:** Scout has no use case today.
- **A Kubernetes CronJob:** a new pod and an XNAT sign-in at every Keycloak check.
- **The XNAT account `admin` as the credential:** an outdated password would lock
  `admin`.

## Dependencies and follow-ups

- Request from NRG an XNAT endpoint that returns every Keycloak auth link (login and
  `auth_user`) in one response. XNAT returns auth links only per account today (per
  request, an administrator check, then one query), so the start-up fill and the daily
  refresh cost about 10,000 XNAT requests in the worst case; the bulk endpoint would cost
  one query over the table `xhbm_xdat_user_auth` and about 1 MB (estimate).
- Deploy the reconciler in the Flux lane after XNAT itself moves there
  (washu-tag/scout#1071): creating and disabling the reconciler's XNAT account, and the
  alert rules (ADR 0038), are Ansible-only today.
