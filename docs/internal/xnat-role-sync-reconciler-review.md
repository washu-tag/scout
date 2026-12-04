# XNAT role reconciler: design review

The design review behind ADR 0044 (`docs/internal/adr/0044-xnat-role-reconciler.md`, "the
ADR"). The ADR records the decision; this review gives the details that the ADR leaves
out: the evidence from the source code and from a test stack, the exact behaviour of the
reconciler, the tuning values, the load figures with their formulas, the metrics, alerts
and runbook, and the edge cases with their handling.

Status: companion to ADR 0044 (Proposed). Date: 2026-12-02.

Naming convention: every name in code font is introduced with its kind (a database table,
a Java method, a Java class, a REST endpoint, an Ansible variable, a Kubernetes Secret, a
metric, a log line). A name that ends in `.java`, `.py`, `.yaml`, `.j2`, `.json`, `.ini`
or `.md`, with or without line numbers, is a source file.

## Open items

None for the design. This review describes the design after the PR #1069 review; the
code catches up through the implementation's change items, which also update the values
in section 5.1 and the alert thresholds in section 6.2 where they differ from
`xnat-role-reconciler/src/scout_xnat_role_reconciler/tuning.py` and the alert files. The
team can change the values after production experience. The Flux
lane does not deploy the reconciler yet (ADR 0044, section Dependencies and follow-ups).

## Contents

1. [Summary](#1-summary)
2. [Terms](#2-terms)
3. [Building blocks, checked against the code](#3-building-blocks-checked-against-the-code)
4. [How the reconciler works, in detail](#4-how-the-reconciler-works-in-detail)
5. [Tuning values and load](#5-tuning-values-and-load)
6. [Operations](#6-operations)
7. [Deployment, rollout and switching off](#7-deployment-rollout-and-switching-off)
8. [Edge cases](#8-edge-cases)
9. [Security review](#9-security-review)
10. [Rejected alternatives, with evidence](#10-rejected-alternatives-with-evidence)
11. [What was verified, and how](#11-what-was-verified-and-how)

---

## 1. Summary

- XNAT site roles (first of all `Administrator`) follow Keycloak groups. A Scout service,
  the reconciler, reads Keycloak every 60 seconds and changes XNAT only where Keycloak
  differs from the reconciler's in-memory copy of XNAT.
- An XNAT account belongs to a Keycloak user through the account's Keycloak auth link,
  never through the login. An account keeps a mapped XNAT site role only while every
  Keycloak auth link of the account names a counted member of the mapping.
- Before each grant or removal the reconciler reads the account from XNAT and Keycloak
  again (the live read), so the in-memory copy can delay a change but never cause a wrong
  one.
- A removal after a Keycloak change takes about one minute. A grant or removal made by
  hand in XNAT on a managed account is corrected within about a minute, at the next
  holder read; a change to an account's auth links at the daily refresh.
- XNAT load: about 2,000 to 5,000 requests a day at a typical site (1 to 3 mappings),
  about 25,000 in the worst case (10,000 Keycloak users, 10 mappings, about 10,000 XNAT
  accounts). Keycloak load: a few thousand requests a day at a typical site, about 46,000
  in the worst case.
- The reconciler ends no XNAT session. Live is the default; dry-run is an upgrade step for an existing XNAT.

---

## 2. Terms

The terms of the ADR, repeated so that this review stands alone:

| Term | Meaning |
|---|---|
| *XNAT site role* | A role that XNAT applies across the whole XNAT server, not to one project. XNAT core defines some (`Administrator`, `non_expiring`), XNAT plugins define others. |
| *reconciler* | The Scout service `xnat-role-reconciler` that ADR 0044 adds. |
| *auth link* | A row in XNAT's table `xhbm_xdat_user_auth` that ties an XNAT account to a sign-in method. |
| *Keycloak auth link* | An auth link with `auth_method` `openid` and `auth_method_id` `keycloak`; its field `auth_user` holds a Keycloak username. XNAT's openid plugin writes one at a user's first sign-in. |
| *openid plugin* | `openid-auth-plugin`, the XNAT plugin that signs users in through Keycloak. Scout pins version 1.6.0 (`ansible/group_vars/all/versions.yaml:207`). |
| *login* | An XNAT account's username. |
| *access check* | The openid plugin's refusal of a sign-in without the Keycloak client role `xnat-access`. |
| *approved Scout user* | A direct member of the Keycloak group `/scout-user` or the Keycloak group `/scout-admin`. |
| *offboarding* | The action in the launchpad (Scout's landing-page service) that removes a user from both Keycloak groups (ADR 0025). |
| *mapping* | A pair of one top-level Keycloak group and one XNAT site role. |
| *counted member* | A Keycloak user who is enabled, is a direct member of the mapping's Keycloak group, and is an approved Scout user. |
| *managed account* | An XNAT account with a Keycloak auth link, other than a protected account. |
| *belongs to counted members* | Said of a managed account when every Keycloak auth link of the account names a counted member of the mapping. |
| *local account* | An XNAT account without a Keycloak auth link. |
| *protected account* | `admin`, the accounts named by the XNAT site settings `primaryAdminUsername` and `receivedFileUser`, and the reconciler's own XNAT account. |
| *pending user* | A counted member whom no Keycloak auth link in the in-memory copy names. |
| *Keycloak check* | The reconciler's read of every mapping's counted members, every 60 seconds. |
| *in-memory copy* | The reconciler's record of which XNAT accounts hold each mapped XNAT site role and of every Keycloak auth link. |
| *start-up fill* | The first complete read of the in-memory copy after the reconciler starts. |
| *daily refresh* | The complete re-read of the in-memory copy once a day. |
| *holder read* | The read, at every Keycloak check and for every mapping, of the accounts that hold the mapping's XNAT site role (`GET /xapi/users/roles/{role}`), plus the auth links of every unread holder. |
| *retry list* | The logins whose last auth-link read failed with an error, a timeout or an answer 502, 503 or 504 (section 4.3). |
| *unread holder* | A holder whose auth links the in-memory copy has never recorded, other than a login marked unreadable or on the retry list for failed auth-link reads (section 4.3). |
| *local holder* | A holder whose auth links the in-memory copy records as none, other than a protected account. |
| *local-holder re-read* | The read of the auth links of a local holder, 15 minutes after its auth links were last read (section 4.3). |
| *background read* | An auth-link read that only refreshes what the in-memory copy already knows: a local-holder re-read, or a read again of a login on the retry list. Background reads never wait in the queue and run only when no queued item is due (section 4.1). |
| *live read* | The reads right before one grant or removal: the account's auth links and XNAT site roles from XNAT, and the Keycloak users that those auth links name. |
| *pending-user read* | The read of XNAT's list of logins every 15 minutes while pending users exist. |
| *skipped mapping* | A mapping for which a Keycloak check found a problem; a skipped mapping grants nothing but still makes every removal whose reason the reconciler can read, except a mapping skipped because XNAT does not define its XNAT site role, which changes nothing. |
| *retiring mapping* | A mapping entry with `retire: true`. |
| *holder* | An XNAT account that holds a given mapped XNAT site role. |
| *site* | One Scout installation. |
| *Ansible lane*, *Flux lane* | The two ways Scout deploys: `make install-<component>` in `ansible/`, and later Flux from `deploy/` (ADR 0031). |

Other terms:

- **XNAT's old role table and new role table.** XNAT keeps XNAT site roles in two
  database tables (section 3.2): the old role table `xdat_r_xdat_role_type_assign_xdat_user`
  and the new role table `xhbm_user_role`.
- **NRG.** The maintainers of XNAT.
- **The mapping list.** The operator declares every mapping in the Ansible variable
  `xnat_role_reconciler_mappings` in `inventory.yaml`. Each entry has the fields
  `keycloak_group` (a top-level group path), `xnat_role` (the XNAT site role exactly as
  XNAT names it) and the optional booleans `dry_run` and `retire`. The default list has
  one entry, `/scout-admin` → `Administrator`; a site that sets the variable replaces the
  whole list.
- **Pluggable App grant.** A Pluggable App's install can grant an XNAT plugin's XNAT site
  role to listed XNAT logins at every install and upgrade.
- **fragment reconciler.** Scout's service that applies realm fragments to Keycloak (ADR
  0037); `fragment_reconciler_svc` is the fragment reconciler's Keycloak client.
- **XNAT terms.** *XAPI* is XNAT's REST API under `/xapi`. The *older `/data` REST API* is
  XNAT's REST API under `/data`. An *alias token* is an XNAT-issued token that stands in
  for an account's password.
- **realm file.** `helm/keycloak-config-cli/files/scout-realm.json`, the Keycloak realm
  definition that keycloak-config-cli (the tool that applies the realm file to Keycloak)
  loads on every `make install-auth`, in no-delete mode: keycloak-config-cli never deletes
  a Keycloak object that the realm file no longer lists
  (`ansible/roles/keycloak/templates/keycloak-config-cli-values.yaml.j2:65`).
- **oauth2-proxy.** The proxy that signs users in to Scout at the ingress (ADR 0003),
  through the Traefik middleware `oauth2-proxy-auth`.

---

## 3. Building blocks, checked against the code

Sources:

- **XNAT**: the source at tag `1.10.2.1` (commit `c59a272f98`), the version Scout deploys
  (`ansible/group_vars/all/versions.yaml:204`).
- **openid plugin**: the source at tag `1.6.0`.
- **Keycloak**: the source at tag `26.8.2`, the version Scout deploys.
- **The test stack**: XNAT 1.10.2.1, Keycloak 26.8.2 and PostgreSQL in containers on one
  laptop, with made-up users only. "Tested" means a test on that stack on 2026-11-30.

### 3.1 XNAT's REST endpoints

The XAPI endpoints are in `xnat-web/src/main/java/org/nrg/xapi/rest/users/UsersApi.java`.

| REST endpoint | Allowed caller | Use in the reconciler | Behaviour the reconciler depends on |
|---|---|---|---|
| `GET /xapi/users/roles/{role}` (line 661) | Site administrator | Holder read, start-up fill, daily refresh. | Lists every login that holds the XNAT site role named `{role}`, from both role tables (section 3.2). The list includes disabled accounts and can contain `null`, which the reconciler drops (`RoleServiceImpl.java:74, 142-149`). |
| `GET /xapi/users/{login}/roles` (675) | The account's own user, or a site administrator | Live read, and the read after a removal. | Answers 200 with an empty body for an unknown login (tested). |
| `PUT /xapi/users/{login}/roles/{role}` (743) | Site administrator | Grant. | Answers 200 even when nothing changed. Accepts any XNAT site role name, defined or not (`HibernateUserRoleService.java:67-78`). Answers 404 for an unknown login (tested). |
| `DELETE /xapi/users/{login}/roles/{role}` (761) | Site administrator | Removal. | Answers 200 even when nothing changed. Answers 409 or 500 when the last-administrator check refuses (section 3.3). |
| `GET /xapi/users/authDetails/{login}` (173) | The account's own user, or a site administrator | Live read, holder read, start-up fill, daily refresh. | One SQL query, no user object (`UserAuth.java:39`). Answers 200 with an empty list for an unknown login (tested), and 400 for a badly formed login. Without a trailing slash, XNAT drops a `.json` or `.xml` ending from the login and answers for the account without that ending (tested on 1.10.2.1 and 1.10.1: `authDetails/a.json` returns the rows of `a`); with `authDetails/{login}/` the answer is the requested account's. The reconciler sends the trailing slash and treats an answer with a row whose `xdatUsername` is not the requested login as a failed read. |
| `GET /xapi/users` (116-121) | Authorizer (a site administrator passes) | Pending-user read, start-up fill, daily refresh. | Returns every login without paging from one query (`ElementSecurity.java:855-857`). Returns 200 with an empty list when the query fails (`Users.java:652-659`); the reconciler treats a list without the reconciler's own login as a failed read. |
| `GET /xapi/siteConfig/{property}` (`SiteConfigApi.java:216-217`) | Authorizer (a site administrator passes) | Reads `primaryAdminUsername` and `receivedFileUser` before the first change after a Keycloak check. | Both settings default to `admin` (`SiteConfigPreferences.java:158, 802`). |
| `GET /xapi/users/roles` (647) | Site administrator | Not used. | Runs `SELECT role FROM xhbm_user_role UNION SELECT role_name FROM xdat_role_type` (`RoleHolder.java:129-131, 197-211`): the names that some account holds plus the rows of XNAT's older table `xdat_role_type`, including a mistyped name that was once granted. A fresh XNAT's `xdat_role_type` holds only `Administrator`, `DataManager` and `SiteUser` (`init_security_000.sql:182, 187, 198`). |
| `GET /xapi/users/rolemap` (633-636) | Site administrator | Not used. | One request that runs one query for the XNAT site role names and two queries per XNAT site role, one after another (`RoleHolder.java:155-158`). |
| `GET /xapi/users/{login}` (281-289) | The account's own user, or a site administrator | Not used. | Answers 500 for an unknown login and logs a stack trace (`InitializationException.java:15`, `XapiRestControllerAdvice.java:203-204`). |

Because `PUT` and `DELETE` answer 200 whether or not anything changed, the reconciler
judges a change by reading the account's XNAT site roles afterwards, never by the status
code.

**`GET /data/services/features?type=admin` lists the XNAT site roles that XNAT defines**
(tested on XNAT 1.10.2.1 and 1.10.1). The answer is JSON (served as `text/plain`); each
XNAT site role is a group with `"isRole": true` and `"id": "role:<key>"`.
`FeatureDefinitionRestlet` builds it from `Roles.getRoles()`, which XNAT loads at start-up
by scanning the classpath for `config/roles/*-role-definition.properties`
(`RoleRepositoryServiceImpl`, `Reflection.findResources`). XNAT core's file defines
`Administrator`, `non_expiring`, `CustomFormManager` and `Privileged`; an installed XNAT
plugin's jar adds its own (tested: with Container Service 3.9.0 installed the answer
adds `role:ContainerManager`, and drops it again once the plugin is removed). A name that
is only granted, never defined (`DataManager` and `SiteUser`, which XNAT's setup grants to
`admin` and `guest`, or a mistyped name), is not listed; `GET /xapi/users/roles` lists
those too, because it reads the two role tables (section 3.2). A role file in a jar is
found only when the jar has the directory entries `config/` and `config/roles/`, as
normally built jars do.

**XAPI writes need no CSRF token** (tested). XNAT turns Spring Security's CSRF protection
off (`SecurityConfig.java:326`), and XNAT's own CSRF check does not cover XAPI
(`XnatSecureGuard.java:99-102`).

### 3.2 XNAT's two role tables

An account holds an XNAT site role when either role table has a row for the account and
the XNAT site role.

- **Reading combines both tables.** The Java methods `RoleServiceImpl.getRoles`,
  `RoleServiceImpl.getUsers` and `RoleServiceImpl.hasUsernameAndRole` read the new role
  table through Hibernate, query the old role table with SQL, and combine the results
  (`RoleServiceImpl.java:66, 74, 128`).
- **Adding writes only the new role table** (the Java method `XDATUser.addRole`,
  `XDATUser.java:479-503`).
- **Removing deletes from one table per request.** The Java method `XDATUser.deleteRole`
  runs `deleteXftRole(...) || deleteUserRole(...)` (`XDATUser.java:418`): when the old
  role table has a row, one request deletes only that row and reports success. NRG pull
  request NrgXnat/xnat#184 (open) deletes from both tables.

Both tables hold a row for the same account and XNAT site role only for older grants: an
older XNAT version wrote the old role table, and a later `XDATUser.addRole` wrote the new
role table. A grant by the reconciler writes one row. The reconciler handles both cases
the same way: after each `DELETE` the reconciler reads the account's XNAT site roles
again; while the XNAT site role remains, the removal stays due and the next Keycloak check
sends the next `DELETE` (section 4.6).

### 3.3 The last-administrator check

`XDATUser.deleteRole` refuses to remove `Administrator` from an account when no other
enabled, verified account holds `Administrator` (`XDATUser.java:411-416`; the SQL query
in the Java constant `QUERY_ADMIN_COUNT`, line 1202). XNAT answers 409 when other holders
exist but none is enabled and verified, and 500 when the target account is the only
holder (both tested). XNAT removes nothing in either case.

The check never blocks the reconciler: the deploy keeps the reconciler's own XNAT account
an enabled, verified `Administrator` (section 7.1), and the reconciler never changes a
protected account.

### 3.4 When a removal takes effect for a signed-in user

Tested on XNAT 1.10.2.1 by opening a session while the account held `Administrator`,
removing the XNAT site role without ending the session, and repeating requests that had
succeeded before. After the removal, XNAT refused the next request in almost every page
and API call tested, including requests made with a Keycloak bearer token or an XNAT
alias token. In the remaining cases XNAT applied the removal only when the XNAT session
ended. ADR 0044 section Sessions records that delay as an accepted risk until XNAT
changes the behavior. Whether the reconciler should end the account's XNAT sessions after
removing `Administrator` is an open question in the review of ADR 0044.

After a grant, the requests tested worked on the next request.

The XNAT session ends after 8 hours without a request by default
(`ansible/roles/xnat/templates/prefs-override.ini.j2:6` sets `sessionTimeout` from the
Ansible variable `keycloak_token_lifespan`, 28800 seconds,
`ansible/roles/scout_common/defaults/main.yaml:617`). A session that keeps sending
requests has no maximum age.

### 3.5 How an XNAT account is linked to Keycloak

From `OpenIdUserResolver.java` at the openid plugin's tag `1.6.0`:

- Scout sets `openid.keycloak.usernamePattern: '[preferred_username]'`
  (`ansible/roles/scout_common/defaults/main.yaml:431`), so `auth_user` holds the
  Keycloak username, not the Keycloak user ID.
- At sign-in the plugin looks the Keycloak auth link up by `(username, openid, keycloak)`
  and loads the account that the Keycloak auth link names (lines 73-75). The account's
  login does not have to resemble the Keycloak username.
- For a new account the plugin derives the login from the Keycloak username by replacing
  every character outside `[a-zA-Z0-9-_'.]` with `_` (lines 405-411): the Keycloak
  usernames `j@d` and `j_d` both give the login `j_d`. When the derived login is not a
  valid XNAT login, or another account already has the login, the plugin refuses the
  sign-in (lines 368-392) and does not take the other account over.
- The plugin creates accounts only at a browser sign-in: `forceUserCreate: 'true'` for
  the browser, `bearer.forceUserCreate: 'false'` for bearer tokens
  (`ansible/roles/scout_common/defaults/main.yaml:409, 447`).
- The plugin setting `linkExisting` (off in Scout) attaches a Keycloak identity to an
  existing account; an XNAT administrator can also add a Keycloak auth link by hand.
  Both give a login unrelated to the Keycloak username.

Scout's realm does not allow renaming a Keycloak user: the realm setting
`editUsernameAllowed` is not set and defaults to `false`, and Keycloak then refuses a
username change (`DeclarativeUserProfileProviderFactory.java:119-135` at tag 26.8.2).

### 3.6 Keycloak

- `/scout-admin` and `/scout-user` are top-level Keycloak groups (realm file lines
  264-334). Today only `/scout-user` grants `xnat-access` (lines 310-331); ADR 0044 adds
  the grant to `/scout-admin`. `/scout-admin` holds the `realm-management` client role
  `realm-admin` (lines 304-306).
- The Java class `ScoutUsersResource` in Scout's Keycloak extension
  (`keycloak/event-listener/`), which the launchpad's user-administration page calls,
  promotes, demotes and offboards users through group membership; offboarding removes the
  user from `/scout-user`, and from `/scout-admin` when the user is a member, and leaves
  the Keycloak user enabled (`ScoutUsersResource.java:230-248, 628-646`).
- Scout runs one Keycloak instance (`ansible/roles/keycloak/tasks/deploy.yaml:223`).

Admin REST API calls the reconciler uses (Keycloak 26.8.2 source; the last three also
tested with a service account that holds only `view-users`):

| REST endpoint | Behaviour |
|---|---|
| `GET /admin/realms/scout/groups?briefRepresentation=true&first=N&max=100` | Without `search`, returns the top-level groups only, each with `id`, `name` and `path` (`GroupsResource.java:92, 110-112`). The reconciler pages until a short page and matches each mapped group path exactly. |
| `GET /admin/realms/scout/groups/{id}/members?first=N&max=500&briefRepresentation=true` | Direct members only (`JpaUserProvider.java:894-911`; tested). Ordered by username; at most 100 entries without `max` (`GroupResource.java:336-354`). Each entry has `id`, `username`, `enabled`, `createdTimestamp`, `firstName`, `lastName`, `email`, `emailVerified` (`ModelToRepresentation.java:378-396`; tested). |
| `GET /admin/realms/scout/users?username=u&exact=true` | The one user with that username, or an empty list; the lookup ignores letter case, so the reconciler compares the returned username exactly with `auth_user`. |
| `GET /admin/realms/scout/users/{id}/groups` | The user's direct groups, each with `path` (`UserResource.java:1161-1175`; tested). |

Permissions (tested): the `realm-management` client role `view-users`, a composite of
`query-users` and `query-groups` (`RealmManager.java:285-287`), suffices for all four
calls and is refused on writes. Keycloak 26.8.2 also requires the client scope
`kc-admin-api` in the token (`AdminRoot.java:218-232`): without the scope every call was
answered 401. A client with `fullScopeAllowed: false` carries a `realm-management` client
role only when the realm file grants the role to the client's service-account user and
lists the role in the client's `clientScopeMappings`, as for `fragment_reconciler_svc`
(realm file lines 854-874, 983-993, 1363-1367).

### 3.7 The OPA user bundle

Scout's Keycloak extension (the Java code in `keycloak/event-listener/` that Scout loads
into Keycloak) keeps an in-memory map `username → {enabled, groups, attributes}` and
uploads the map to MinIO as the OPA user bundle (ADR 0021). Facts that section 10 uses:

- The map is filled once when Keycloak starts, then changed only on Keycloak admin events
  of the resource types `USER` and `GROUP_MEMBERSHIP` (`OpaUserBundlePublisherProvider.java:61`;
  `OpaUserBundlePublisherProviderFactory.java:136-145, 308-317`). A deleted or renamed
  Keycloak group fires neither event.
- `groups` holds group names, not paths (`OpaUserBundlePublisherProvider.java:109`,
  `GroupModel::getName`).
- Nothing compares the bundle with Keycloak, so a stale bundle is silent.

---

## 4. How the reconciler works, in detail

The ADR's section "How the reconciler works" states the rules. This section gives the
order of work and the handling of each failure.

### 4.1 One worker, one request at a time

One worker thread does all work, so no two changes run at once. The worker sends XNAT one
request at a time, with a fixed delay between requests (section 5.1) and a timeout on
each. Keycloak requests are also sent one at a time. The reconciler keeps no state on
disk: the in-memory copy, the last holder lists, the Keycloak group IDs and the timers are
rebuilt after a restart.

The worker runs one *item* at a time. An item is one unit of work: a Keycloak check, a
holder read, one auth-link read, one change with its live read, the pending-user read, or
one request of the start-up fill or the daily refresh. The holder reads, removals,
auth-link reads of unread holders and grants wait in one queue. The worker takes the next
item in this order:

1. the holder reads, then removals (step 4 of the ADR), then the auth-link reads of
   unread holders;
2. grants (step 5);
3. the pending-user read, when due;
4. the next request of the start-up fill or the daily refresh, and the background reads
   that are due. When both are due, the worker alternates between them, one request each,
   so neither can stop the other.

Background reads are never queued: each time the worker picks an item, it works out
which background read is due first from the retry list, the local holders and the time of
each login's last auth-link read. Each Keycloak check rebuilds the queue, but no
background read is in the queue, so a Keycloak check never drops or repeats a background
read. While XNAT is slow only the background reads run later than due; grants,
removals, the pending-user read and the daily refresh still run.

The Keycloak check runs every 60 seconds between items; a long read of the start-up fill
or the daily refresh never delays a Keycloak check by more than one XNAT request.

### 4.2 The Keycloak check

Every 60 seconds the reconciler:

1. reads the top-level Keycloak groups and resolves each mapped group path to a group ID
   (a group deleted and created again under the same path is found by its path);
2. reads the direct members of `/scout-user` and `/scout-admin` when any mapping's Keycloak
   group is not `/scout-admin`;
3. reads the direct members of each mapped Keycloak group, except for a retiring mapping;
4. computes each mapping's counted members.

A missing mapped group, a failed read of a mapped group, and a missing or unreadable
`/scout-user` or `/scout-admin` make the mapping a skipped mapping (section 4.8). A missing
group never reads as "no members". A Keycloak check is completed only when the top-level
group list was read; a 401 or 403 on that read counts as a Keycloak outage (section 4.9).

The reconciler then compares, per mapping:

- the counted members with the mapping's holder list from this check's holder read
  (section 4.3) and the auth links in the in-memory copy, to find grants due (a managed
  account that belongs to counted members and lacks the XNAT site role) and removals due
  (a managed account that holds the XNAT site role and does not belong to counted
  members).

Because the comparison is with what XNAT answered at this check, a change that did not
complete is due again at the next Keycloak check. No retry timer exists.

### 4.3 The holder read

At every Keycloak check, for every mapping, the reconciler sends
`GET /xapi/users/roles/{role}` (one request) and keeps the answer as the mapping's holder
list. The reconciler then works out the changes due for the mapping from the in-memory
copy at once, and queues `GET /xapi/users/authDetails/{login}` for each unread holder.
An unread holder gets no change until its auth links are read; right after that read,
the reconciler works out the changes due for that one login, in the same Keycloak check.
The auth-link reads of unread holders have no per-check limit: a Keycloak check drops
the reads still queued, but every completed read removes one unread holder, so the next
Keycloak check queues fewer. So a grant or removal made in XNAT by hand or by another
tool (a Pluggable App's install) is found within a minute, and the auth-link reads of new
holders never delay the changes of the holders already in the in-memory copy.

The reconciler never changes a local account. A local holder that is later
linked to Keycloak by hand, for a Keycloak user who is not a counted member, would
therefore keep the XNAT site role until the daily refresh. The local-holder re-read finds
such a link sooner: a background read (section 4.1) of each local holder, 15
minutes after its auth links were last read, the longest-unread first; protected
accounts are not re-read. An auth-link read by the start-up fill or the daily refresh
also counts as the holder's last read. At the normal 100 milliseconds per request, about
9,000 local holders fit in 15 minutes; with more, or while XNAT is slow, each holder is
re-read later than 15 minutes. Local holders are normally none (the dashboard lists
them), so the re-read costs little.

Two changes to auth links wait for the daily refresh: a second Keycloak auth link added by
hand to an account that already holds the role and is recorded as managed, and a Keycloak
auth link added by hand to an existing account that does not hold the role (a pending
user's grant then waits, because the pending-user read looks only for new logins).

When a holder read fails while XNAT answers other requests, the reconciler uses the last
holder list it read for that mapping, for grants and removals; every change still waits
for its live read (section 4.4), so a stale list can delay a change but never cause a
wrong one. Until a mapping's first holder read succeeds after a start-up, the reconciler
changes nothing for that mapping. A failed holder read counts in
`read_failures_total{call="holders"}` (alert A10).

A failed auth-link read (an error, a timeout, or an answer 502, 503 or 504) puts the
login on the retry list. The reconciler reads the login's auth links again as a background
read (section 4.1): 60 seconds after the failed attempt when the login holds a mapped
XNAT site role, because the removal of such a holder waits for that read, and 15 minutes
after it otherwise, whatever the outcome of the Keycloak checks. The login tried longest
ago goes first, so one account that always fails never starves another. The pending-user
read does not queue a login on the retry list. A holder on the retry list or unread holds
back only its own removal: grants to other accounts go out, because each grant's live read
(section 4.4) checks the target account itself and no other holder's auth links change
that answer. While a holder of a mapping's XNAT site role is unread, the reconciler
reports no pending user for that mapping, because the unread holder may be the pending
user's account.

### 4.4 The live read

Before each grant or removal the reconciler reads:

- `GET /xapi/users/authDetails/{login}`: the account's Keycloak auth links;
- `GET /xapi/users/{login}/roles`: the account's XNAT site roles;
- for each `auth_user`: `GET /admin/realms/scout/users?username=…&exact=true` and
  `GET /admin/realms/scout/users/{id}/groups`, to decide whether the user is enabled, an
  approved Scout user and a direct member of the mapped Keycloak group.

The reconciler makes the change only when the reason still holds: for a grant, the
account is a managed account, belongs to counted members and lacks the XNAT site role; for
a removal, the account is a managed account, holds the XNAT site role and does not belong
to counted members (for a skipped mapping: one Keycloak auth link names a user who is
disabled, deleted, not an approved Scout user, or no longer in the mapped group, section
4.8; for a retiring mapping: always). Otherwise the reconciler records the account's
actual state in the in-memory copy and drops the change.

### 4.5 Protected accounts

Before the first change after a Keycloak check, the reconciler reads the XNAT site
settings `primaryAdminUsername` and `receivedFileUser`. While either cannot be read, the
reconciler changes nothing for any mapping and tries again at the next Keycloak check.
`admin` and the reconciler's own login are protected without a read.

### 4.6 A removal

1. Live read (section 4.4).
2. `DELETE /xapi/users/{login}/roles/{role}`.
3. `GET /xapi/users/{login}/roles`. When the XNAT site role is gone, log line
   `event=role_removed` with the reason (section 6.3).
4. When the `DELETE` answered 2xx and the XNAT site role remains (both role tables held
   it, section 3.2), the removal is *not* counted as failed: the reconciler logs
   `event=role_remains`, the removal stays due, and the next Keycloak check plans it
   again and sends the next `DELETE`. An account with both rows loses the XNAT site role
   one Keycloak check later. A removal that never completes (for example XNAT's
   `xs_item_cache` entry for the account is stale after a direct database edit) stays
   due and raises alert A3. A `DELETE` that XNAT refuses (4xx, 500) counts as failed and
   toward alert A4.

A removal sends at most one `DELETE` per Keycloak check, so one removal costs at most four
XNAT requests per Keycloak check.

XNAT's audit trail records the change under the reconciler's XNAT account
(`XDATUser.java:431`).

### 4.7 A grant and the pending-user read

A grant is a live read, `PUT /xapi/users/{login}/roles/{role}`, and a read of the account's
XNAT site roles. A grant that the read does not confirm counts as failed.

A counted member whom no Keycloak auth link in the in-memory copy names is a pending user.
While pending users exist, the reconciler sends `GET /xapi/users` every 15 minutes (the
pending-user read) and reads `GET /xapi/users/authDetails/{login}` for each login that
the in-memory copy lacks. A list without the reconciler's own login is a failed read
(section 3.1). When many accounts appear at once, the grant comes later than 15 minutes:
about 0.1 seconds more per new login read and 0.4 seconds per grant queued before it
(1,000 pending users' accounts and 3,000 other new accounts at once: first grant after
776 seconds, last after 1,278 seconds, measured in a simulation with the `xnat-role-reconciler` test fakes). Each pending user has one reason:

| Reason | Meaning | Alert |
|---|---|---|
| `no_account` | No account has the derived login; usually the user has not signed in to XNAT yet. | none |
| `login_taken` | An account has the derived login but no Keycloak auth link naming the user (another person's account, or a letter-case difference). | A6 |
| `invalid_login` | The Keycloak username gives no valid XNAT login (section 3.5). | A6 |

### 4.8 Skipped mappings

A mapping other than a retiring mapping is skipped in a Keycloak check that finds:

| Problem | Mappings skipped |
|---|---|
| The mapping's Keycloak group does not exist | that mapping |
| The read of the mapping's Keycloak group failed | that mapping |
| `/scout-admin` does not exist or cannot be read | every mapping that is not retiring |
| `/scout-user` does not exist or cannot be read | every mapping that is not retiring and whose Keycloak group is not `/scout-admin` |
| XNAT does not define the mapping's XNAT site role (`role_undefined`) | that mapping |

**The defined-roles read.** The reconciler reads `GET /data/services/features?type=admin`
(section 3.1) at the start-up fill and at each daily refresh, one request each, and keeps
the set of `role:<key>` ids. XNAT loads its role definitions only at its own start-up, so
a plugin installed later takes effect after XNAT's restart; the reconciler sees it at its
next daily refresh or restart. An answer that does not list `Administrator`, which the
reconciler's own account holds, counts as a failed read. Until the first successful read,
no mapping grants; a later failed read keeps the last set. A failed read counts in
`read_failures_total{call="roles"}` (alert A10). After a start-up the first Keycloak check
plans nothing until this read has been tried once (the first request of the start-up fill),
so that no mapping changes before an undefined XNAT site role can be skipped; removals then
proceed whether or not the read succeeded.

A skipped mapping grants nothing. A skipped mapping still makes every removal whose reason
the reconciler can read: from a managed account with a Keycloak auth link naming a
Keycloak user who is disabled or deleted, who is not an approved Scout user (while
`/scout-user` and `/scout-admin` can be read), or who left the mapped Keycloak group
(while that Keycloak group can be read). A mapping skipped with reason `role_undefined`
changes nothing: no grant and no removal. `role_undefined` takes precedence over the
other reasons, so a mapping whose Keycloak group is also missing or unreadable is
reported with `role_undefined`, and its other problem shows once XNAT defines the role. The reconciler tries again at every Keycloak
check and resumes the mapping with no operator action.

A retiring mapping reads no Keycloak group and is never skipped. Like every mapping it
makes a holder read at every Keycloak check (section 4.3), so a grant made by hand while
the mapping retires is removed within a minute; the operator deletes the entry once the
mapping is retired.

### 4.9 Outages and sign-in failures

- **XNAT or Keycloak unavailable.** When every request to XNAT, or every request to
  Keycloak, fails with a connection error, a timeout or an answer 502, 503 or 504, the
  reconciler makes no change for any mapping and waits before trying again (the back-off,
  section 5.1). The back-off starts after 3 failed items (section 4.1) in a row. XNAT and
  Keycloak each have their own count; any item that ends without such a failure resets
  that service's count, also when the item failed with a 4xx or 500, so a few timeouts on
  a working XNAT do not stop the work. A sign-in that fails with a connection error, a
  timeout or an answer 502, 503 or 504 is such a failure of its item and counts the same.
- **One request fails.** A 4xx or a 500 on one account fails only that change; a failed
  read of one mapped group or one holder read affects only that mapping.
- **XNAT session expired.** When XNAT answers 401 to a request with the reconciler's
  session cookie, the reconciler signs in again at once with HTTP Basic authentication.
- **Credentials refused by XNAT.** A sign-in answered 401 or 403, or a 403 with a valid
  session on a read of a list or a site setting (the reconciler's account lost
  `Administrator`), means the reconciler can do nothing in XNAT. A 403 on a request about
  one account (its auth links, its XNAT site roles, a grant or a removal) fails only that
  request, like any other error status. XNAT adds one to the account's failed-login count at
  every rejected sign-in, however far apart, locks the account at the 20th for 1 hour
  (XNAT site settings `maxFailedLogins` and `maxFailedLoginsLockoutDuration`,
  `SiteConfigPreferences.java:1612, 1625`; a failed Basic sign-in counts,
  `XnatBasicAuthenticationFilter.java:110`), and resets the count only at a successful
  sign-in or after a lockout (`HibernateXdatUserAuthService.addFailedLoginAttempt`,
  `ResetFailedLogins`); a locked account refuses even the correct password. So after one
  refusal the reconciler sends XNAT **no request** (the *credentials stop*) until one of:
  the password file's content changes (compared at every Keycloak check, no XNAT request),
  the pod restarts (`make install-xnat` restarts it after repairing the account), or 6
  hours pass (one sign-in, for a refusal that was not about the password). Keycloak checks
  continue; the `backoff` and `credentials_rejected` gauges stay at 1 for the whole stop;
  `/healthz` and `/readyz` stay 200, because a restart costs another sign-in and an unready
  pod drops out of Prometheus' scrape. Alert A12 fires within a minute.
- **Other sign-in failures** (an error status other than 401, 403, 502, 503 or 504, an
  answer without a session cookie, an unreadable or empty password file) never reach
  XNAT's password check and do not count toward the lockout. The reconciler logs
  `event=xnat_signin_failed` (ERROR) and takes the back-off at once (1 minute, doubling up
  to 10 minutes, section 5.1).
- **Keycloak token rejected.** The reconciler requests a new token once; a second refusal,
  or a 401 or 403 on the read of the top-level group list, sets `credentials_rejected
  {service="keycloak"}` (alert A12) and counts toward the Keycloak back-off, which starts
  at the third failure in a row. Keycloak does not lock a client, so the back-off keeps
  retrying.

The reconciler signs in to XNAT once and reuses the session cookie: every Basic request
without a cookie opens a new XNAT session (tested), and XNAT refuses sign-ins beyond 1,000
concurrent sessions per account (XNAT site setting `concurrentMaxSessions`,
`SiteConfigPreferences.java:1039`).

### 4.10 Start-up fill and daily refresh

The start-up fill has these stages, in this order:

1. `GET /data/services/features?type=admin`, the XNAT site roles XNAT defines (section
   4.8); `GET /xapi/siteConfig/primaryAdminUsername` and
   `GET /xapi/siteConfig/receivedFileUser`, the two XNAT site settings that name protected
   accounts (section 4.5); and `GET /xapi/users/roles/{role}` for every mapped XNAT site
   role;
2. `GET /xapi/users/authDetails/{login}` for every holder of a mapped XNAT site role;
3. `GET /xapi/users`, then `GET /xapi/users/authDetails/{login}` for every other login.

After stage 2 every removal can be decided, so removals start before the start-up fill
completes. A list read that fails (an error, an incomplete list, a timeout, or an answer
502, 503 or 504) leaves the queue, so the other steps go on. A failed holder list is not
read again by the start-up fill or daily refresh: the holder read at the next Keycloak
check reads it (section 4.3), so one mapping's failing holder list never holds the
start-up fill or daily refresh open for the other mappings. Any other failed list read
(the defined XNAT site roles, the protected settings, the login list) returns to the
front of the queue 15 minutes later, and the start-up fill or daily refresh completes
only after that list read succeeds, because without it no mapping can be worked out completely. A
failed auth-link read goes to the retry list (section 4.3);
the start-up fill or daily refresh completes without waiting for it. A grant to a counted
member whose account appears only in stage 3 waits until stage 3 reaches the account.
Every Keycloak check runs as usual during the start-up fill.

The daily refresh reads the same data again and replaces the in-memory copy, so a new or
changed auth link, including one from a direct database edit or a restore, is corrected
within one day. Grants and removals made by hand are found sooner, by the holder read
(section 4.3). Removals and grants due go
before the requests of the daily refresh (section 4.1).

### 4.11 Dry-run

In dry-run (the Ansible variable `xnat_role_reconciler_dry_run`, default `false`, or a
mapping entry with `dry_run: true`) the reconciler computes the same plan from Keycloak and
the holder reads and logs each planned change with `dry_run=true`, but sends XNAT no
request for a planned change: no live read, no `PUT`, no `DELETE`. The holder reads, the
start-up fill, the daily refresh and the pending-user read still run, so the plan shows
grants for users who signed in since the last daily refresh. A mapping applies changes only
when both the global setting and the entry's `dry_run` are false.

### 4.12 Configuration checks

The Ansible deploy, and the reconciler again at start-up, check the list
`xnat_role_reconciler_mappings`: each XNAT site role appears in one mapping only, each
group path is top-level, each name is non-empty, and `dry_run` and `retire` are booleans.
An XNAT site role name may not contain a dot, a slash, a backslash, `%`, `?`, `#` or a
control character: these would change the REST path, and XNAT's REST API may read the
part after a dot as a format suffix (as it does for a login, ID-20) and act on another
XNAT site role.
While the list is invalid the reconciler changes nothing for any mapping, and alert A1
fires. The reconciler checks the XNAT site role names against XNAT's definitions at
runtime (section 4.8); the deploy checks only that each name is well formed.

---

## 5. Tuning values and load

### 5.1 Tuning values

All values are fixed in the reconciler's code (the Python file `tuning.py`).

| Value | Setting |
|---|---|
| Keycloak check | every 60 seconds (ADR 0044) |
| Pending-user read | every 15 minutes while pending users exist (ADR 0044) |
| Daily refresh | once a day (ADR 0044): 24 hours after the previous start-up fill or daily refresh started, at no fixed time of day |
| Failed list read in a start-up fill or daily refresh | leaves the queue; a holder list is read again by the next Keycloak check's holder read, any other list returns to the front of the queue 15 minutes later |
| Auth-link reads that failed | read again as a background read: 60 seconds after the attempt for a holder of a mapped XNAT site role, 15 minutes after it for any other login |
| Local-holder re-read | 15 minutes after the holder's last auth-link read, as a background read (the same interval as the pending-user read) |
| Delay between XNAT requests | 100 milliseconds |
| XNAT timeout | 5 seconds for a request on one account; 30 seconds for a list (`GET /xapi/users`, `GET /xapi/users/roles/{role}`) |
| Keycloak timeout | 10 seconds |
| Keycloak page sizes | 100 top-level groups, 500 members |
| Keycloak token | reused for the token's lifetime (300 seconds by default, realm file line 29) |
| `DELETE` requests | at most one per removal per Keycloak check |
| Back-off (XNAT or Keycloak unavailable) | 1 minute, doubling up to 10 minutes |
| Credentials stop (XNAT refuses the reconciler's credentials) | no XNAT request until the password file changes, the pod restarts, or 6 hours pass |

### 5.2 Keycloak load

Requests per Keycloak check:

```
⌈top-level groups / 100⌉
+ Σ over mapped groups (not retiring) of ⌈members / 500⌉
+ ⌈members of /scout-user / 500⌉ + ⌈members of /scout-admin / 500⌉   (when a mapping's group is not /scout-admin)
+ 2 per live read (only when a change is due)
+ 1 per linked Keycloak user that no readable member list classifies (only while a mapping is skipped)
```

While any mapping is skipped, each Keycloak check also looks up, one request each, every
Keycloak user that a holder's Keycloak auth link names and that no readable member list
classifies, so that a skipped mapping can still remove the XNAT site role from a disabled
or deleted user's account.

| Site | Requests per check | Requests per day (×1,440) |
|---|---|---|
| Default mapping only, a few hundred users | 2 | about 2,900 |
| Typical: 1 to 3 mappings, 500 users | 2 to 6 | about 2,900 to 8,600 |
| Worst case: 10,000 users, 10 mapped groups of about 100 members | about 32 (1 or 2 + 10 + 20 + 1) | about 46,000 |

At the worst-case size one Keycloak check reads about 11,000 user records (about 4 MB of
JSON) in a burst of a few seconds, one request at a time.

### 5.3 XNAT load

| Work | XNAT requests |
|---|---|
| A Keycloak check with no change due | 1 per mapping (the holder read) |
| A grant | 4: auth links, XNAT site roles, `PUT`, XNAT site roles |
| A removal | 4: auth links, XNAT site roles, `DELETE`, XNAT site roles; an account whose role was in both role tables takes 4 more at the next Keycloak check |
| Protected-account settings | 2, before the first change after a Keycloak check, and 2 in each start-up fill and daily refresh |
| Holder read | 1 per mapping at every Keycloak check, plus one per unread holder |
| Local-holder re-read | 1 per local holder every 15 minutes (at most 96 a day each); normally none |
| Failed auth-link reads | 1 a minute per holder of a mapped XNAT site role on the retry list, 1 per 15 minutes per other login on it, for as long as the reads fail |
| Pending-user read | 1 plus one per new login, at most every 15 minutes (at most 96 a day) |
| Start-up fill and daily refresh | 1 per mapped XNAT site role + 1 (logins) + 1 (defined roles) + 2 (protected-account settings) + 1 per XNAT account |

| Site | XNAT requests per day |
|---|---|
| Typical: 300 accounts, 2 mappings, a few changes | about 2,880 (holder reads) + 300 + 6 + up to 96 + a few per change: about 3,300 |
| Worst case: about 10,000 accounts, 10 mappings | about 14,400 (holder reads) + 10,000 + 14 + up to 96 + a few hundred for changes: about 25,000 |

The reconciler sends one XNAT request at a time, so the reconciler holds at most one or two
of XNAT's database connections, against a pool of 20 initial and 40 maximum connections
(`DatabaseConfig.java:47-48`). At 100 milliseconds between requests and about 50
milliseconds per request, the worst-case daily refresh takes about 25 minutes; at 5
seconds per request it takes about 14 hours, during which removals still go first.
Measured on the local test stack, the start-up fill read 10,003 to 10,009 XNAT accounts in
about 17 minutes (1,010 to 1,021 seconds) at 100 milliseconds between requests.

A change to many users at once takes a few XNAT requests per affected account, one at a
time: about one second per removal on a healthy XNAT, so 1,000 removals take about 17
minutes.

Measured on the local test stack (XNAT 1.10.2.1, 2,000 Keycloak users, 1,000 XNAT
accounts with Keycloak auth links, 3 mappings; before holder reads ran at every check,
which add 3 requests a minute here): with no Keycloak change, XNAT received only the
pending-user reads; each Keycloak check sent about 8 Keycloak requests; the
start-up fill read 1,122 XNAT accounts in 65 seconds with a 10-millisecond delay between
requests (a test setting), and the reconciler applied 1,397 grants one at a time.

---

## 6. Operations

### 6.1 Metrics

Prometheus scrapes the pod's `/metrics` endpoint. Every metric name starts with
`scout_xnat_role_reconciler_`, following the fragment reconciler.

| Metric (after the prefix) | Type and labels | Meaning |
|---|---|---|
| `last_check_success_timestamp_seconds` | gauge | Time of the last Keycloak check that completed. |
| `check_duration_seconds` | histogram | Duration of each Keycloak check. |
| `changes_total` | counter; `action` = `grant`, `remove`; `role` | Changes applied and confirmed. Not counted in dry-run. |
| `change_failures_total` | counter; `action`; `role`; `reason` = `not_confirmed`, `xnat_refused`, `keycloak_failed`, `bad_response`, `protected_unreadable` | Changes that XNAT refused, grants that the read afterwards did not confirm, whose live read of the Keycloak user failed, or that the reconciler dropped because XNAT's protected site settings could not be read. |
| `oldest_due_removal_age_seconds` | gauge; `role` | Age of the oldest removal that is due and not yet confirmed, counted from the Keycloak check that first found the removal due, also while holder reads fail. Zero when none is due. |
| `planned_changes` | gauge; `action`; `role` | Changes that dry-run keeps from being applied. |
| `mapping_dry_run` | gauge; `role` | 1 while a mapping is in dry-run, through the global setting or the mapping's own `dry_run: true`. |
| `skipped_mappings` | gauge; `role`; `group`; `reason` = `group_missing`, `group_read_failed`, `approval_group_unavailable` (`/scout-user` or `/scout-admin` missing or unreadable), `role_undefined` (XNAT does not define the mapping's XNAT site role) | 1 for each mapping that the last Keycloak check skipped. |
| `read_failures_total` | counter; `call` = `holders`, `logins`, `links`, `settings`, `roles` | XNAT reads that failed or returned an incomplete list. |
| `unreadable_accounts` | gauge | XNAT accounts whose login XNAT rejects (400) on the auth-link read; the reconciler never changes them. |
| `step_errors_total` | counter | Errors the reconciler's code does not expect, caught by the worker loop. |
| `up` | gauge | 1 while the process runs. |
| `pending_users` | gauge; `role`; `reason` (section 4.7) | Pending users. |
| `counted_members`, `managed_holders` | gauge; `role` | Counted members, and managed accounts that hold the XNAT site role. |
| `local_holders` | gauge; `role`; `login` | 1 for each local account, other than a protected account, that holds a mapped XNAT site role. The gauge has one series per such account and XNAT site role, which suits sites with few local holders (normally none). |
| `full_read_complete_timestamp_seconds` | gauge; `kind` = `startup_fill`, `daily_refresh` | Time the last start-up fill or daily refresh completed. |
| `backoff` | gauge; `service` = `xnat`, `keycloak` | 1 while the back-off or the credentials stop is active. |
| `credentials_rejected` | gauge; `service` = `xnat`, `keycloak` | 1 from a refusal of the reconciler's credentials (XNAT: sign-in 401/403 or a 403 with a valid session on a list or site-setting read; Keycloak: token or group-list 401/403) until the next successful request to that service. |
| `auth_failures_total` | counter; `service`; `status` | Sign-in or token refusals. |
| `request_duration_seconds` | histogram; `service`; `call` | Requests to XNAT and Keycloak, by REST endpoint; the histogram's `_count` series gives the request count. |

`kube_pod_container_status_restarts_total` (from kube-state-metrics) counts restarts.

### 6.2 Alerts

Grafana alert rules in `ansible/roles/grafana/templates/alerts/`, titled "XNAT Role
Reconciler: " plus the name below. `make install-monitor` renders the rules while the
Ansible variable `enable_xnat` is true and deletes the rules when `enable_xnat` is false. The
thresholds are the values in the alert files; each alert was driven to firing on a local
Grafana and Prometheus (section 11).

| Alert | Fires when | Meaning |
|---|---|---|
| A1 Checks stopped | more than 300 seconds since the last completed Keycloak check, held for 5 minutes (so no completed check for 10 minutes), or no completed check 5 minutes after a start, or the metric is missing | The reconciler does not run, the mapping list is invalid, or every check fails. |
| A2 XNAT or Keycloak unreachable | `backoff == 1 and credentials_rejected == 0` for 10 minutes | XNAT or Keycloak is down, overloaded or behind a failing proxy. |
| A3 Removal delayed | `oldest_due_removal_age_seconds > 900` | A removal has been due for 15 minutes: an outage, a slow XNAT, the start-up fill at a large site, or a burst of removals. |
| A4 Change keeps failing | `increase(change_failures_total[30m]) > 2.5` for one `role` (3 failures; `increase()` extrapolates) | XNAT refuses or does not confirm a change repeatedly, or changes are dropped while XNAT's protected site settings cannot be read. |
| A5 Mapping skipped | `skipped_mappings > 0` for 5 minutes | A mapped Keycloak group, `/scout-user` or `/scout-admin` is missing or unreadable, or XNAT does not define a mapped XNAT site role. |
| A6 Pending user needs an operator | `pending_users{reason!="no_account"} > 0` for 1 hour | A counted member cannot get the XNAT site role without an operator. |
| A7 Daily refresh not completed | no completed start-up fill or daily refresh for 26 hours, or none since the container started 26 hours ago (kube-state-metrics `kube_pod_container_state_started`) | Hand changes in XNAT are not being corrected, or the start-up fill never completes. |
| A8 Dry-run with planned changes | the plan is non-empty in at least 259 of the last 288 five-minute samples (90% of 24 hours; `sum_over_time` over a subquery, so a pod restart does not reset the count); the alert clears about 2.5 hours after dry-run ends | The global setting or a mapping has stayed in dry-run with a non-empty plan. |
| A9 Pod restarting | more than 2.5 restarts of the reconciler's container in 30 minutes (3 restarts) | The reconciler keeps exiting. |
| A10 XNAT reads failing | `increase(read_failures_total[1h]) > 3.5` (4 failures) | XNAT answers holder reads, login lists, auth-link reads or site-setting reads with errors or incomplete lists. |
| A11 Unexpected error | `increase(step_errors_total[15m]) > 0` | The reconciler's code hit an error it does not expect; after each one the reconciler drops its queued work and waits one minute. |
| A12 Credentials refused (critical) | `credentials_rejected == 1` for 1 minute | XNAT or Keycloak refuses the reconciler's credentials; the reconciler can change nothing until they are repaired, and every due removal waits. |

### 6.3 Log lines

One line per event on standard output, collected by Loki. Lines carry logins, Keycloak
usernames and XNAT site role names, never profile data.

| Log line | Level | Fields |
|---|---|---|
| `event=start` | INFO | `version`, `dry_run`, `mappings` |
| `event=config_invalid` | ERROR | `detail` |
| `event=role_granted`, `event=role_removed` | INFO | `login`, `keycloak_user`, `role`, `reason`, `dry_run` |
| `event=change_failed` | ERROR | `action`, `login`, `role`, `reason`, `status` |
| `event=role_remains` | INFO | `login`, `role` (the `DELETE` answered 2xx and the role is still listed; the removal stays due and the next Keycloak check sends the next `DELETE`) |
| `event=change_dropped` | INFO | `action`, `login`, `role` (the live read found the reason gone) |
| `event=mapping_skipped` | WARN | `role`, `group`, `reason` |
| `event=holder_read_failed` | WARN | `role`, `status` |
| `event=link_read_failed` | WARN | `login`, `status` (the account's auth links are read again as a background read, section 4.3) |
| `event=login_list_failed`, `event=full_read_list_failed` | WARN | `status`; `step` for the second |
| `event=protected_settings_unreadable` | WARN | `status` (every queued change of the check is dropped) |
| `event=account_unreadable` | WARN | `login` (once per account) |
| `event=check_failed` | ERROR | `call`, `status` |
| `event=user_lookup_failed` | WARN | `keycloak_user` (the lookup of one Keycloak user for a skipped mapping failed; once per user) |
| `event=step_error` | ERROR | the traceback |
| `event=pending_user` | WARN | `keycloak_user`, `role`, `reason` (once per user and reason, and again after a restart) |
| `event=local_holder` | WARN | `login`, `role` (once per account and XNAT site role, and again after a restart) |
| `event=request_unavailable` | WARN | `service`, `call`, `status` (an unavailable answer before the back-off starts, the first two of a row) |
| `event=backoff` | WARN | `service`, `status`, `call`, `next_attempt_in` |
| `event=backoff_end` | INFO | `service` (the first successful request after the back-off) |
| `event=xnat_signin_failed` | ERROR | `status`, `next_attempt_in` (a sign-in that failed without a refusal; the back-off starts, section 4.9) |
| `event=xnat_signin_rejected` | ERROR | `status`, `resume` (`password_change`, `restart`, or the time of the 6-hour attempt) |
| `event=xnat_access_refused` | ERROR | `call`, `status` (a 403 with a valid session on a list or site-setting read; the credentials stop starts) |
| `event=xnat_password_changed` | INFO | — (the password file changed during the credentials stop; XNAT requests resume) |
| `event=full_read_complete` | INFO | `kind`, `duration`, `accounts` |
| `event=shutdown` | INFO | — |

The field `reason` of `role_granted` is `counted_member`. The field `reason` of
`role_removed` is one of `not_member` (the Keycloak user exists, is enabled and is not a
direct member of the mapping's Keycloak group), `not_approved`, `user_disabled`,
`user_missing` (no Keycloak user has the username), or `retired`. In dry-run,
`role_granted` and `role_removed` carry `login`, `role`, `reason` and `dry_run=true`, and
no `keycloak_user`, because no live read runs.

### 6.4 Dashboard and health

The reconciler's Helm chart ships a Grafana dashboard "XNAT role sync" as a ConfigMap
labelled `grafana_dashboard: "1"`, which Grafana's dashboard sidecar loads into the folder
"Scout" (ADR 0038; `ansible/roles/grafana/templates/grafana.values.yaml.j2:222-228`). Panels:
time since the last Keycloak check; dry-run per mapping; planned changes per mapping (from
`planned_changes`); skipped mappings with reason;
counted members against managed holders per mapping; pending users by reason; the age of
the oldest due removal; changes and failures over time; the local accounts that hold a
mapped XNAT site role (from `local_holders`); request rates and durations; recent
`role_granted`, `role_removed`, `change_failed` and `mapping_skipped` lines from Loki.

The pod serves `/healthz` (the worker loop runs), `/readyz` (200 after the first completed
Keycloak check) and `/metrics`, like the fragment reconciler. `/healthz` does not test
XNAT or Keycloak, so an XNAT upgrade does not restart the reconciler.

### 6.5 Runbook

| Alert or report | First checks | Action |
|---|---|---|
| A1 | Pod status; `event=config_invalid`, `event=backoff`, `event=check_failed`, `event=step_error` | Fix the mapping list and redeploy; fix XNAT or Keycloak; if the log shows none of these, restart the pod. |
| A2 | XNAT's or Keycloak's pod, logs and load | Restore the service; the reconciler resumes by itself. |
| A3 | A2, A4, A5; `event=full_read_complete` after a restart | Fix the underlying alert. For a single urgent removal, remove the XNAT site role by hand in XNAT; the reconciler's live read then finds the XNAT site role gone and drops the removal. Repeated `event=role_remains` for one login: XNAT's `xs_item_cache` row for that account is stale (a direct database edit); delete that row and the next Keycloak check removes the XNAT site role. |
| A4 | `event=change_failed` (`status`, `reason`) | 409 or 500 on `Administrator`: check that the reconciler's XNAT account is enabled and verified, then run `make install-xnat`. Other refusals: check the account in XNAT. |
| A5 | `event=mapping_skipped` | Re-create the Keycloak group or fix the group path in the inventory; for `role_undefined`, fix the name (XNAT site role names are case-sensitive) or install the XNAT plugin that defines it; for a mapping no longer wanted, set `retire: true`. |
| A6 | `event=pending_user` | `login_taken`: compare the account with the derived login and the Keycloak user, then add a Keycloak auth link to the correct XNAT account in XNAT, or rename the Keycloak user. `invalid_login`: change the Keycloak username or grant by hand to an account the user can use. |
| A7 | `event=full_read_complete`, `event=full_read_list_failed`; A2, A10 | Restore XNAT's speed; restart the reconciler to start a start-up fill. |
| A8 | `planned_changes` per mapping | Review the plan in the log (`dry_run=true`), then set dry-run to false or remove the mapping's `dry_run: true`. |
| A9 | Pod events and the last log lines | Check the Kubernetes Secrets and the image; see A1. |
| A10 | `read_failures_total` by `call`; the matching log line | Check XNAT's log for the failing request. A mapping whose holder read fails keeps working from its last holder list. |
| A11 | `event=step_error` and its traceback | Report the traceback; a repeating error shows as a steady count. |
| A12 | `event=xnat_signin_rejected`, `event=xnat_access_refused`, `auth_failures_total`; `credentials_rejected` by `service` | XNAT: run `make install-xnat`, which repairs the reconciler's XNAT account (password, enabled and verified state, `Administrator`) and restarts the reconciler. If XNAT locked the account (20 rejected sign-ins), the repair waits for the 1-hour lockout or an administrator unlocks the account. Keycloak: run `make install-auth`. |
| Restore of XNAT's database | — | Restart the reconciler, which runs the start-up fill at once. |
| "I lost the XNAT site role `Administrator`" | `event=role_removed` for the login | Expected after a Keycloak change; otherwise check membership of the mapped Keycloak group and A6. |
| A local account holds a mapped XNAT site role (dashboard) | `event=local_holder` | Decide whether the account is legitimate; remove the XNAT site role by hand otherwise. |
| Stop all changes now | — | Set `xnat_role_reconciler_dry_run: true` and run `make install-xnat`. |
| Rotate a credential | — | Change the Ansible Vault value and run `make install-xnat` (XNAT password) or `make install-auth` then `make install-xnat` (Keycloak client secret). |

---

## 7. Deployment, rollout and switching off

### 7.1 Deployment

- `make install-auth` creates the Keycloak client `xnat_role_reconciler_svc` and grants the
  Keycloak client role `xnat-access` to `/scout-admin`, through keycloak-config-cli.
- `make install-xnat` deploys XNAT; then, signed in as `admin`, creates or repairs the
  reconciler's XNAT account `xnat-role-reconciler`: password, enabled and verified state,
  and the XNAT site roles `Administrator` and `non_expiring`. `non_expiring` keeps XNAT
  from refusing the password after the default expiry of one year
  (`SiteConfigPreferences.java:568`; `XnatExpiredPasswordFilter.java:119-151`). Then
  `make install-xnat` writes the two Kubernetes
  Secrets and the NetworkPolicies, checks the mapping list (section 4.12), and deploys the
  reconciler, restarting it when the repair changed the account (section 4.9).
- **XNAT site role name check.** The reconciler, not the deploy, checks the names (section
  4.8), so both deploy lanes get the same check. The Flux lane does not deploy the
  reconciler yet.
- `make install-monitor` renders the alert rules (section 6.2).
- The reconciler's image joins the CI image catalog and the air-gap archive (ADR 0033).

### 7.2 Rollout

A new install (no XNAT before) needs no preview: there are no grants made by hand, and the
reconciler runs live. A site that upgrades an existing XNAT follows these steps; the
release's breaking-change note says so.

1. Before upgrading, set `xnat_role_reconciler_dry_run: true`, then upgrade.
2. Read the planned changes (`event=role_granted` and `event=role_removed` with
   `dry_run=true`, and the dashboard panel of planned changes per mapping). Going live
   removes `Administrator` from every managed account with a Keycloak auth link that names
   a user who is not a counted member of the `/scout-admin` mapping.
3. Add the wanted members to the mapped Keycloak groups.
4. Set `xnat_role_reconciler_dry_run: false` and run `make install-xnat`.
5. Add a new mapping with `dry_run: true` first, review, then remove `dry_run`.

Sites that map an XNAT site role that a Pluggable App also grants first turn that grant
off; otherwise the app grants the role again on every install and upgrade, and the
reconciler removes it from a managed account within a minute, after every install.

### 7.3 Switching off

- **Stop changes, keep XNAT:** `xnat_role_reconciler_dry_run: true`.
- **Retire one mapping:** `retire: true`, preview with `dry_run: true`, then delete the
  entry. Deleting an entry without `retire` leaves the XNAT site role in place.
- **`enable_xnat: false`:** `make install-xnat` runs a task that deletes the reconciler
  and its Secrets and leaves XNAT itself running. When XNAT still runs, the task also
  disables the reconciler's XNAT account; when XNAT was never installed, the task does
  nothing; when an installed XNAT cannot be reached, the task skips that step and prints a
  warning. XNAT accounts keep their XNAT site roles. The Keycloak client stays in Keycloak
  with its secret and `view-users`, because keycloak-config-cli runs in no-delete mode; an
  operator deletes the Keycloak client by hand.

---

## 8. Edge cases

Each case gives the handling in the final design and the signal an operator sees. "Within
a minute" means at the next Keycloak check in normal operation. During a burst of
changes, a change waits behind the changes queued before it: about 0.4 seconds per queued
change at the normal request delay, and every grant waits for every removal. With 2,000
removals queued (about 14 minutes of work), a grant made by hand was removed after 6 to
757 seconds, and a removal made by hand was granted again after 432 to 765 seconds
(measured in a simulation with the `xnat-role-reconciler` test fakes).

### 8.1 Identity

| ID | Case | Handling | Signal |
|---|---|---|---|
| ID-1 | A Keycloak user is renamed at a site that enables renames | The old account's Keycloak auth link names a username no Keycloak user has: the mapped XNAT site roles are removed within a minute. The next sign-in creates a new account (section 3.5), which gets the XNAT site roles once the pending-user read finds the account. | `role_removed reason=user_missing` |
| ID-2 | A Keycloak user is deleted | Mapped XNAT site roles removed within a minute; the XNAT account stays enabled (out of scope); nobody can sign in to the account through Keycloak until a Keycloak user takes the username. An alias token or open XNAT session of the account keeps working until the alias token expires or the XNAT session ends. | `role_removed reason=user_missing` |
| ID-3 | A Keycloak user is deleted and created again with the same username | Removed, then granted again when the new user is a counted member. | `role_removed`, `role_granted` |
| ID-4 | A username is reused for a different person | The new person signs in to the old account and gets its mapped XNAT site roles when a counted member (accepted, ADR Security). | none |
| ID-5 | A local account has the same login as a Keycloak user | Never changed; listed on the dashboard when the account holds a mapped XNAT site role. When the Keycloak user is a counted member, the Keycloak user is pending with `login_taken`. | A6; `local_holder` |
| ID-6 | Two Keycloak usernames give the same login (`j@d`, `j_d`) | The second user's sign-in is refused; that user is pending with `login_taken`. | A6 |
| ID-7 | A managed account whose login is unrelated to the Keycloak username (migrated, `linkExisting`, linked by hand) | Found through the Keycloak auth link in the in-memory copy; grants and removals work. | none |
| ID-8 | A Keycloak username gives no valid login | Pending with `invalid_login`. | A6 |
| ID-9 | `auth_user` differs from the Keycloak username in letter case | Not the same identity: the live read compares exactly. A holder with such a link is removed; the Keycloak user is pending with `login_taken`. Scout's configuration does not produce the difference. | A6 |
| ID-10 | An account has a Keycloak auth link and a local password | A managed account; a removal applies to every sign-in method. | none |
| ID-11 | An account linked only through another provider | A local account; never changed. | `local_holder` if the account holds a mapped XNAT site role |
| ID-12 | A role row or auth-link row names a login without an account | `authDetails` returns an empty list: treated as a local account and never changed. The holder stays in the in-memory copy across the start-up fill and daily refresh while it holds a mapped XNAT site role. | none |
| ID-13 | A counted member has never signed in to XNAT | Pending with `no_account`; granted up to 15 minutes after the first browser sign-in, later when many accounts appear at once (section 4.7). | none |
| ID-14 | A member of `/scout-admin` is not in `/scout-user` | ADR 0044 grants `xnat-access` to `/scout-admin`, so the access check passes and the account is created at first sign-in. | none |
| ID-15 | A service account is put into a mapped group | Has no XNAT account; pending with `no_account`. | none |
| ID-16 | One account has Keycloak auth links for two users | Keeps a mapped XNAT site role only while both users are counted members. | `role_removed` |
| ID-17 | A counted member used XNAT only with bearer tokens | No account (bearer sign-in creates none); granted after the first browser sign-in. | none |
| ID-18 | A local account holds a mapped XNAT site role and is linked to Keycloak by hand after the daily refresh; the linked user then leaves the mapped group | The local-holder re-read (section 4.3) finds the link about 15 minutes after the holder's last auth-link read, and the removal follows right after; later with many local holders or while XNAT is slow (section 4.1). | `role_removed` |
| ID-19 | A pending user's Keycloak auth link is added by hand to an existing account that lacks the mapped XNAT site role | The pending-user read looks only for new logins, so the grant waits for the daily refresh. Accepted: a late grant delays access and widens no permission. | A6 when the account has the derived login (`login_taken`); none when its login differs (`no_account`) |
| ID-20 | A Keycloak username ends in `.json` or `.xml` (for example `bob.json`), and an XNAT account named without that ending (`bob`) exists | The reconciler reads the auth links of `bob.json` with a trailing slash, so it gets the rows of `bob.json`, never those of `bob`; an answer naming another account counts as a failed read. `bob.json` is never granted or removed a role because of `bob`'s Keycloak auth link (section 3.1, the `authDetails` row). | none |
| ID-21 | An XNAT account with the reconciler's login (`xnat-role-reconciler`) already exists before the first deploy and is linked to an SSO identity | The deploy reads the account's auth links and stops before it sets the password or grants `Administrator`; the operator removes the link or chooses another login (`xnat_role_reconciler_xnat_username`). Every deploy repeats the check, so a link added later is refused at the next deploy; between deploys the reconciler never changes its own account. | deploy failure |

### 8.2 Groups and mappings

| ID | Case | Handling | Signal |
|---|---|---|---|
| GR-1 | A mapped Keycloak group is deleted | Mapping skipped; removals for disabled, deleted and not-approved users continue; removals for users who only left the group wait. | A5 |
| GR-2 | A mapped group is deleted and created again under the same path | Found by path at the next Keycloak check; members are re-read; users not in the new group lose the XNAT site role within a minute. | `role_removed reason=not_member` |
| GR-3 | A user is a member of a subgroup only | Not a counted member (direct members only); add the user to the group itself. | none |
| GR-4 | A mapped group is renamed | The path no longer exists: mapping skipped until the inventory names the new path. | A5 |
| GR-5 | A mapping names a group that never existed | Mapping skipped. | A5 |
| GR-6 | A mapping names an undefined XNAT site role (a typo, a name only granted, or a removed plugin's role) | Skipped with `role_undefined`: nothing granted or removed for it; other mappings continue; resumes when XNAT defines the name (after a plugin install and XNAT restart, at the next daily refresh or reconciler restart). A retiring entry is exempt. | A5 |
| GR-7 | A mapped group is emptied | Every holder loses the XNAT site role within a minute; an empty readable group is a real empty group. | `role_removed` |
| GR-8 | Two mappings name the same XNAT site role | The list is invalid: the deploy fails, and the reconciler changes nothing. | deploy error; A1 |
| GR-9 | One user is in several mapped groups | Each mapping is decided on its own. | none |
| GR-10 | An entry is deleted from the list | The XNAT site role stays on every account that holds the XNAT site role; use `retire: true` first. | none |
| GR-11 | An identity-provider mapper or LDAP federation sets group membership | Read through the Admin REST API like any membership; a federation outage that empties a group removes the XNAT site role (the group is readable and empty). | `role_removed` |
| GR-12 | A very large group | Read in pages of 500; one Keycloak check grows by one request per 500 members. | `check_duration_seconds` |
| GR-13 | A mapping is added while the reconciler runs | Takes effect after the next deploy restarts the reconciler. | none |
| GR-14 | `/scout-user` or `/scout-admin` is missing | Every affected mapping skipped (section 4.8). | A5 |
| GR-15 | A retiring mapping's Keycloak group is deleted | Not affected: a retiring mapping reads no Keycloak group. | none |

### 8.3 XNAT

| ID | Case | Handling | Signal |
|---|---|---|---|
| XN-1 | Both role tables hold the XNAT site role | The first `DELETE` clears one table; the removal stays due without counting as failed, and the next Keycloak check's `DELETE` clears the other (section 4.6). | `role_remains`; A3 only if it never completes |
| XN-2 | The last-administrator check refuses a removal | Cannot happen while the reconciler's account is an enabled, verified `Administrator`; otherwise the removal fails and repeats. | A4 |
| XN-3 | A disabled or unverified XNAT account holds or is due a mapped XNAT site role | Handled like any managed account. | none |
| XN-4 | Someone grants a mapped XNAT site role by hand to a managed account | Removed within a minute: the next holder read lists the account. | `role_removed` |
| XN-5 | Someone removes a mapped XNAT site role by hand from a counted member's account | Granted again within a minute: the next holder read no longer lists the account. | `role_granted` |
| XN-6 | Someone grants a mapped XNAT site role to a local account | Never changed; listed on the dashboard. | `local_holder` |
| XN-7 | A signed-in user loses an XNAT site role | Applied at the next request almost everywhere; the remaining cases last until the XNAT session ends (section 3.4; accepted). | none |
| XN-8 | Alias tokens of a user who lost an XNAT site role | Refused at the next request (tested). | none |
| XN-9 | XNAT restarts | Nothing lost: XNAT keeps XNAT site roles in XNAT's database; the reconciler's session expires and the reconciler signs in again. | none |
| XN-10 | XNAT is down, restarting or being upgraded | Back-off; no change for any mapping; resumes by itself. | A2, A3 |
| XN-11 | XNAT answers while partly initialised | Failed requests fail only their change or holder read; a total failure is an outage. | A4, A2 |
| XN-12 | XNAT's first boot, before the reconciler's account exists | `make install-xnat` creates the account before it deploys the reconciler, so no sign-in is rejected; a reconciler started earlier by hand stops after one rejection and resumes when `make install-xnat` restarts it. | A12 if lasting |
| XN-13 | The reconciler's XNAT account is damaged (disabled, `Administrator` removed, password changed) | Sign-in rejected, or the next holder read answered 403: the credentials stop, one refusal only; `make install-xnat` repairs and restarts the reconciler. | A12 |
| XN-14 | XNAT's lockout after failed logins | One rejected sign-in, then none until the password file changes, the pod restarts, or 6 hours pass: at most about 5 per day, so the 20th is never reached in practice. | A12 |
| XN-15 | More than one XNAT replica | Out of scope. | none |
| XN-16 | XNAT's database is restored | Mapped XNAT site roles corrected within a minute; auth links at the daily refresh, or at once after a reconciler restart (runbook). | `role_granted`, `role_removed` |
| XN-17 | A mapped XNAT site role differs in letter case from XNAT's definition | XNAT does not define the name as written: the reconciler skips the mapping with `role_undefined` at runtime (GR-6). | A5 |
| XN-18 | An XNAT upgrade changes the API | Requests fail; changes fail or the mapping's holder read fails. | A4, A1 |
| XN-19 | A change times out | Outcome unknown: the next Keycloak check finds the change still due or done through the in-memory copy and a live read. | A4 |
| XN-20 | A 500 on one account | Only that change fails. | A4 |
| XN-21 | XNAT is overloaded (502, 503, 504, timeouts on every request) | Back-off. | A2 |
| XN-22 | Thousands of accounts hold `Administrator` | The holder read returns a long list at every check (one request); auth links are read for unread holders; local-holder re-reads are background reads, which wait for other work. The start-up fill takes longer. | A3 if a removal waits |
| XN-23 | The holder read fails while other requests work | The mapping keeps working from its last holder list; every change still waits for its live read. A holder list that fails during the start-up fill or daily refresh does not hold it open; the next Keycloak check reads the list again. | `holder_read_failed`, A10 |
| XN-24 | `GET /xapi/users` returns an empty list | Treated as a failed read: no account is assumed gone. | A7 if the daily refresh cannot complete |
| XN-25 | A Pluggable App's install grants a mapped XNAT site role | A grant to a managed account is removed within a minute; a grant to a local account stays. | `role_removed` |

### 8.4 Keycloak

| ID | Case | Handling | Signal |
|---|---|---|---|
| KC-1 | Keycloak is down or restarting | Back-off; no change. | A2 |
| KC-2 | Keycloak is slow | The Keycloak check takes longer; a timeout fails the check. | `check_duration_seconds`; A1 |
| KC-3 | Membership changes between two pages of a member list | The next Keycloak check reads the new state; every change passes a live read. | none |
| KC-4 | A read returns fewer members than exist (a broken read) | A missing user is due for removal, but the live read reads the user's groups again and drops the removal if the user is still a member. | `change_dropped` |
| KC-5 | The token expires during a Keycloak check | A new token is requested once. | none |
| KC-6 | The client secret is rotated in one place only | Token refused: credentials refused, Keycloak back-off. | A12, A1 |
| KC-7 | The service account loses `view-users`, or the client loses `kc-admin-api` | 403 or 401 on every call: credentials refused, Keycloak back-off. | A12, A1 |
| KC-8 | A realm re-import on deploy | No membership change (no-delete mode). | none |
| KC-9 | A Keycloak user is disabled | Not a counted member: removal within a minute, also for a skipped mapping. | `role_removed reason=user_disabled` |
| KC-10 | A user is offboarded | Not an approved Scout user: removal within a minute (a mapping skipped for `/scout-user` or `/scout-admin` waits). | `role_removed reason=not_approved` |
| KC-11 | Keycloak is restored from an older backup | The reconciler follows the restored membership. | `role_granted`, `role_removed` |
| KC-12 | The Keycloak client `xnat_role_reconciler_svc` is disabled or deleted | Token refused: credentials refused, Keycloak back-off. | A12, A1 |
| KC-13 | An administrator removes the wrong person from a mapped group | The XNAT site role is removed within a minute; adding the person back grants the XNAT site role again within a minute. | `role_removed`, `role_granted` |
| KC-14 | A Keycloak upgrade changes a response | Parse failures fail the check. | A1 |

### 8.5 The reconciler

| ID | Case | Handling | Signal |
|---|---|---|---|
| RC-1 | The reconciler restarts (crash, upgrade, eviction) | Start-up fill; holders and their auth links first, so removals resume after stage 2; a mapping changes nothing until its first holder read succeeds. | `full_read_complete` |
| RC-2 | Two reconciler pods run at once | Prevented: one replica, rollout strategy `Recreate`. Two pods would only repeat the same live-read-confirmed changes. | none |
| RC-3 | Switching from dry-run to live | The planned changes are applied in order: removals first. | `role_removed`, `role_granted` |
| RC-4 | Many removals at once | Applied one at a time, about one second each. | A3 if the oldest waits over the threshold |
| RC-5 | A large first grant | Applied one at a time after removals. | `changes_total` |
| RC-6 | A configuration typo | The deploy fails; at start-up the reconciler changes nothing. | deploy error; A1 |
| RC-7 | The reconciler is down for hours | No change meanwhile; the start-up fill corrects everything. | A1, A9 |
| RC-8 | A Kubernetes Secret is missing or empty | The reconciler exits at start-up. | A9, A1 |
| RC-9 | The metric or log pipeline is down | The reconciler keeps working; the reconciler's alerts are silent. | none from the reconciler |
| RC-10 | Dry-run forgotten (left on after a preview) | Nothing applied. | A8 |
| RC-12 | An existing XNAT is upgraded without setting dry-run first | Live at once: `Administrator` is removed from managed accounts whose user is not a counted member of `/scout-admin`. Recovery: add the people to `/scout-admin` (granted again within a minute). The release's breaking-change note tells such a site to set dry-run before upgrading. | `role_removed` |
| RC-11 | `enable_xnat` turned off and on again, or a fresh XNAT database | The deploy recreates the account; the start-up fill reads the new state. | none |

### 8.6 Timing

| ID | Case | Handling |
|---|---|---|
| TM-1 | A user is added and removed within 60 seconds | No change, or a change and its reversal at consecutive Keycloak checks. |
| TM-2 | A user is removed and added again within 60 seconds | Same as TM-1. |
| TM-3 | Membership changes during a Keycloak check | The live read uses the current state; the next check corrects the rest. |
| TM-4 | A counted member signs in for the first time | Granted up to 15 minutes later (pending-user read); later when many accounts appear at once (section 4.7). |
| TM-5 | Someone changes the same XNAT site role by hand while the reconciler writes | The read after the change records the real state; the next Keycloak check corrects any remaining difference. |
| TM-6 | A removal is due during the start-up fill | Removals go first; a removal for an account not yet read waits for stage 2 of the start-up fill. |

---

## 9. Security review

| Risk | Handling |
|---|---|
| One pod holds an XNAT `Administrator` credential and a Keycloak `view-users` credential | Only the reconciler's pod mounts the two Secrets; NetworkPolicies limit the pod's outbound connections to Keycloak and XNAT; the pod accepts inbound connections only for health and metrics; `view-users` cannot write; the reconciler's own XNAT account makes every change attributable and rotatable. |
| The reconciler's XNAT password outside the cluster | XNAT's Ingress requires an oauth2-proxy session of an approved Scout user (`ansible/roles/xnat/templates/values.yaml.j2:61-64`) and passes the HTTP Basic header through, because the shared middleware forwards only `X-Auth-Request-Preferred-Username` (`ansible/roles/oauth2-proxy/tasks/deploy.yaml:96-97`). The password alone is useless from outside; the password plus such a session works. Inside the cluster no NetworkPolicy limits who reaches XNAT's Service (a separate hardening item). |
| Who can grant `Administrator` | Whoever can change a mapped Keycloak group. Members of `/scout-admin` hold `realm-admin` and can join any group; narrowing `realm-admin` is a Scout-wide decision. |
| A wrong grant to a local account with a matching login | Grants go only to managed accounts that belong to counted members (ID-5). |
| A wrong removal from a stale in-memory copy | The live read confirms every change. |
| A mass removal from a broken Keycloak read | A missing group never reads as empty; a broken member list is caught by the live read of each user (KC-4); a genuinely emptied group removes every holder (GR-7). |
| An outdated XNAT site role after a Keycloak change | About one minute; outages raise A2 and A3; the session exception of section 3.4 is accepted. |
| Hidden administrators in local accounts | Never changed; listed on the dashboard (`local_holders`). |
| A reused username | The new person gets the old account and its XNAT site roles when a counted member (ID-4, accepted). |
| Load that harms XNAT | One request at a time, 100 milliseconds apart; at most one or two database connections; back-off on outages; no code inside XNAT. |
| Data minimisation | Brief user representations; no profile data in logs, although `view-users` allows reading every profile. |
| Audit | XNAT's audit trail names the reconciler's account; the reconciler logs the reason; Keycloak logs the membership change. |

---

## 10. Rejected alternatives, with evidence

The ADR lists the rejected alternatives and their reasons. This section adds the evidence.

- **Token-based XNAT site role sync at sign-in in the openid plugin** (openid plugin pull
  request #35). A removal would wait for the user's next sign-in; bearer requests would
  gain database work, bounded by the 10-second cache of plugin pull request #37; a token
  without the claim, or a still-valid old token, could remove or restore an XNAT site
  role wrongly.
- **A scheduled task inside the openid plugin.** XNAT would hold a Keycloak administrator
  credential and spend XNAT's threads and database connections; fixes would follow NRG's
  release schedule.
- **A Keycloak webhook for each change plus a full re-read every few hours.** Gain: a
  removal in seconds instead of about one minute, and fewer Keycloak reads; no XNAT
  request saved (the holder reads stay, section 5.3).
  Cost: an inbound authenticated endpoint in the pod that holds the XNAT credential, and
  two procedures that decide changes. A call lost in a burst or during a restart, or a
  change that fires no per-user event (a deleted or renamed group), waits for the full
  re-read.
- **The OPA user bundle as the source, or its S3 ETag as a wake-up.** The bundle can go
  stale silently and lists group names, not paths (section 3.7); the bundle saves only
  Keycloak reads; the reconciler would need a MinIO credential and would receive every
  user's data-access attributes, which the reconciler does not need.
- **Reading the holders only after a Keycloak change** (a saved list of counted members
  detects a user who left and triggers the holder read). Saves one XNAT request per
  mapping a minute, but a grant made by hand, `Administrator` included, stays until the
  daily refresh, and the trigger needs its own state and rules. At most about 10 mappings
  exist (XNAT core defines 4 XNAT site roles), so holder reads at every Keycloak check
  cost at most about 14,400 requests a day.
- **`GET /xapi/users/rolemap`.** One long request with two queries per XNAT site role
  (section 3.1).
- **XNAT's workflow history as a change feed.** No REST endpoint returns XNAT site role
  changes since a time; restores and direct database edits write no workflow rows.
- **Inferring an account's Keycloak user from the login.** Wrong for migrated,
  hand-linked and colliding accounts (section 3.5), which is a missed removal.
- **Keycloak's admin-events feed.** Needs the `realm-management` client role
  `view-events`, which exposes every admin event and every user's sign-in history.
- **A Keycloak extension that writes to XNAT.** Keycloak would hold an XNAT credential,
  and nothing would repair a change made in XNAT.
- **Keycloak client roles instead of Keycloak groups.** The reconciler would resolve
  direct grants, Keycloak composite roles and subgroups; a Keycloak client role granted to
  a user directly survives offboarding; no-delete mode leaves removed Keycloak client
  roles in Keycloak.
- **Mappings declared on entries of the Ansible variable `xnat_plugins` or by separately
  installed apps.** XNAT core's site roles have no plugin entry, and any app could map
  its own Keycloak client role.
- **A dedicated `/xnat-admins` group now.** No enforcement while `/scout-admin` holds
  `realm-admin`.
- **Several Keycloak groups for one XNAT site role.** Scout has no use case.
- **A Kubernetes CronJob.** A new pod and an XNAT sign-in every minute.
- **The XNAT account `admin` as the credential.** An outdated password would lock `admin`
  for an hour after 20 failed logins (`SiteConfigPreferences.java:1612, 1625`) and break
  Scout's deploy-time XNAT calls (`ansible/roles/xnat/tasks/xnat_api.yaml:16`).
- **A bearer token of the Keycloak service account as the XNAT credential.** The service
  account would need a linked XNAT account with `Administrator`, and that XNAT account
  would be a managed account that the reconciler itself changes.
- **Ending the user's XNAT sessions after each removal.** Would close the remaining cases
  of section 3.4 at the cost of interrupting the user's XNAT work; ADR 0044 accepts the
  remaining delay instead.

Follow-up with NRG: an XNAT endpoint that returns every Keycloak auth link (login and
`auth_user`) in one response would replace about 10,000 requests of each start-up fill and
daily refresh in the worst case with one query over `xhbm_xdat_user_auth`, comparable to
the all-accounts query of `GET /xapi/users/profiles` (`User.java:74`).

---

## 11. What was verified, and how

**On the test stack** (XNAT 1.10.2.1, Keycloak 26.8.2, made-up users, 2026-11-30):

- `GET /xapi/users/{login}/roles` and `GET /xapi/users/authDetails/{login}` answers for an
  unknown login; `PUT` 404 for an unknown login.
- The last-administrator check's answers 409 and 500.
- The effect of a removal and a grant on a signed-in user (section 3.4).
- XAPI writes without a CSRF token.
- A local account with `Administrator` and `non_expiring` calling XAPI with HTTP Basic
  authentication while `enabledProviders` lists only Keycloak; one reused session serving
  `GET`, `PUT` and `DELETE`; a new session per cookie-less Basic request.
- Keycloak: direct members only; the brief representation's fields; `view-users`
  sufficient and refused on writes; `kc-admin-api` required (401 without).

**From source reading only:** the role-definition loading (section 3.1); `GET /xapi/users` returning an empty list on failure; the two role
tables and `XDATUser.deleteRole`; the openid plugin's login derivation; the OPA bundle
publisher; the load figures in section 5 other than the measurement at the end of
section 5.3.
