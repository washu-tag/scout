# xnat_role_reconciler

Deploys the XNAT role reconciler (ADR 0044): the service that grants each mapped XNAT
site role to the XNAT accounts of a Keycloak group's members and removes it from every
other XNAT account linked to Keycloak. Every 60 seconds it reads Keycloak and, from XNAT,
the accounts that hold each mapped XNAT site role (one request per mapping); it reads every
XNAT account's auth links at start-up and once a day.

Runs from `playbooks/xnat.yaml` after the `xnat` role. The playbook runs
`tasks/validate.yaml` first, so a missing setting or a mapping list that the chart
refuses stops the run before the `xnat` role changes XNAT. With `enable_xnat: false`
the same playbook runs `tasks/remove.yaml` instead: it deletes the Helm release and the
two Secrets and, when XNAT's StatefulSet exists, disables the reconciler's XNAT account
if XNAT shows it enabled. When XNAT does not answer, refuses `admin` or refuses the
disable request, the run prints a warning that the account may still be enabled and
does not fail.
XNAT accounts keep their XNAT site roles. While the reconciler is removed it changes no
XNAT site role: an account whose user leaves a mapped group (by default `/scout-admin`)
keeps the mapped role (`Administrator`) until `enable_xnat` is true again and the
reconciler's first check removes the role.

## Required variables

The deploy removes whitespace around both values, such as the newline that
`openssl rand -hex 16 | ansible-vault encrypt_string` keeps.

| Variable | Notes |
| --- | --- |
| `keycloak_xnat_role_reconciler_svc_client_secret` | The credential of the realm's `xnat_role_reconciler_svc` client (`realm-management` `view-users` only). The `keycloak` role writes it into the realm; this role writes it into the Secret `xnat-role-reconciler-keycloak`. Run `make install-auth` before `make install-xnat` after changing it. |
| `xnat_role_reconciler_xnat_password` | The password of the reconciler's own local XNAT account `xnat-role-reconciler`. This role creates the account, or on each deploy repairs what XNAT shows is wrong: the password (when a sign-in with it is refused), enabled and verified, and the XNAT site roles `Administrator` and `non_expiring`. It restarts the reconciler when it created or repaired the account or changed the password Secret; a deploy that fails before the restart leaves the restart due for the next deploy (annotation `xnat-role-reconciler.scout.xnat.org/restart-pending` on the password Secret). The login is `xnat_role_reconciler_xnat_username` (default `xnat-role-reconciler`); the deploy refuses `admin`, because it sets this account's password. The deploy also stops when an existing account with that login is linked to an SSO identity (it belongs to that identity's user). The pod never receives the password of `admin`. |

## Settings

| Variable | Default | Notes |
| --- | --- | --- |
| `xnat_role_reconciler_mappings` | `/scout-admin` → `Administrator` | List of `{keycloak_group, xnat_role, dry_run?, retire?}`. Setting it replaces the whole list. Each XNAT site role appears in one entry only; each group is a top-level path. The chart rejects an invalid list at deploy time. The reconciler skips a mapping whose `xnat_role` XNAT does not define (`GET /data/services/features?type=admin`, read at start-up and at each daily refresh), except an entry with `retire: true` (A5). |
| `xnat_role_reconciler_dry_run` | `false` | Plan and log every change, apply none. Must be `true` or `false` (`yes` and `no` also work); the deploy stops on any other value. A mapping applies changes only when this and its own `dry_run` are both false. Set it true before adding the reconciler to an XNAT with XNAT site roles granted by hand, review the planned removals (A8), then set it false. |
| `xnat_role_reconciler_account_sync` | `false` | Account sync (ADR 0049). An *enabled approved Scout user* is a direct member of `/scout-user` or `/scout-admin` whose Keycloak user is enabled. The reconciler creates an XNAT account for each enabled approved Scout user whom no Keycloak auth link names. The reconciler disables each managed account whose Keycloak auth links name no enabled approved Scout user, and enables a disabled managed account again once one of its Keycloak auth links names an enabled approved Scout user. Must be `true` or `false`, like `xnat_role_reconciler_dry_run`. With `xnat_role_reconciler_account_sync` true the deploy also requires exactly one Keycloak provider in `xnat_plugins_all` with `openid.keycloak.usernamePattern` `[preferred_username]`, because the reconciler derives the XNAT login the same way as the openid plugin. |
| `xnat_role_reconciler_account_sync_dry_run` | `false` | Account sync logs the account changes it would make (`event=account_planned`) and makes none; `xnat_role_reconciler_dry_run: true` does the same. Before the first switch-on, run `UPDATE xdat_user SET enabled = 1 WHERE enabled IS NULL;` in XNAT's database (section "Tools for the account sync runbook"): XNAT's sign-in reads a NULL in the column `enabled` of the table `xdat_user` as enabled, XNAT's user list reads the NULL as disabled, and account sync never disables an account that the user list shows as disabled. Run account sync's own dry-run first, wait until the dry-run plan is complete (A17), review the planned creates, disables and enables, then set `xnat_role_reconciler_account_sync_dry_run` false. Must be `true` or `false`. |

A mapped group other than `/scout-admin` and `/scout-user` must exist in Keycloak.
Declare it in `keycloak_site_groups` (the `keycloak` role) and admins manage its members
from the launchpad user console (ADR 0048).

Terms of account sync:

- *Keycloak auth link*: a row of XNAT's table `xhbm_xdat_user_auth` with `auth_method`
  `openid` and `auth_method_id` `keycloak`; its column `auth_user` holds the Keycloak
  username and `xdat_username` the XNAT login.
- *Managed account*: an XNAT account with at least one Keycloak auth link, except `admin`,
  the reconciler's own account, the accounts that XNAT's site settings
  `primaryAdminUsername` and `receivedFileUser` name, an account whose Keycloak auth links
  XNAT does not return (`event=account_unreadable`), and an account with a fixed-path
  login (A13 `invalid_login`).
- Account sync is *off* while `xnat_role_reconciler_account_sync` is false; in *dry-run*
  while `xnat_role_reconciler_account_sync` is true and `xnat_role_reconciler_account_sync_dry_run` or
  `xnat_role_reconciler_dry_run` is true (account sync logs its changes and sends none);
  and *live* otherwise (account sync sends its changes to XNAT).

While account sync is live and XNAT's inactivity lockout disables the account of an
enabled approved Scout user, account sync enables the account again after its next
15-minute read of every account's flags. With XNAT email on, XNAT mails inside each
create call, enable request and change of the verified flag, so a slow mail server
makes these requests pass the reconciler's 5-second timeout; the next Keycloak check
finds the finished change.
A site switches account sync off by setting `xnat_role_reconciler_account_sync: false`;
accounts then stay as they are (see "Account sync stopped" under Other situations).

A changed list, dry-run setting or account sync setting changes the pod template, so
`make install-xnat` restarts the pod with it. Retiring a mapping: set `retire: true`, preview it with
`dry_run: true`, then apply and delete the entry afterwards. Deleting an entry without
retiring it leaves its XNAT site role in place.

Sites that map an XNAT site role that a Pluggable App also grants must first turn that
grant off: otherwise the app grants the role again on every install and upgrade.

## Monitoring

The chart ships the Grafana dashboard "XNAT role sync" (folder Scout, ADR 0038).
`make install-monitor` renders the seventeen alert rules below while `enable_xnat` is true and
deletes them when it is false, so run `make install-monitor` after every change of
`enable_xnat`: otherwise alert A1 fires for a reconciler that was removed on purpose, or a
newly enabled reconciler runs without alert rules. Logs are one `event=...` line per
event; the pod serves `/healthz`, `/readyz` (200 after the first completed Keycloak
check) and `/metrics`.

## Runbook

### A1 Checks stopped

No completed Keycloak check for 10 minutes, or none 5 minutes after the pod started.
Check the pod status and its log for `event=config_invalid` (fix the mapping list and
redeploy), `event=backoff` (see A2), `event=check_failed` (Keycloak answered the check with an
error; the `call` and `status` say which request) and `event=step_error` (see A11). If
the log shows none of these, restart the pod.

### A2 XNAT or Keycloak unreachable

The reconciler has been backing off for 10 minutes (`event=backoff`) without a refusal of
its credentials. A sign-in to XNAT that failed without a refusal (an error status other
than 401 or 403, an answer without a session cookie, or an unreadable or empty password
file) also starts the back-off and logs `event=xnat_signin_failed`. Check XNAT's or
Keycloak's pod, logs and load. The reconciler resumes by itself once the service answers.
Refused credentials raise A12 instead. When Keycloak's pod is healthy and the back-off
lines name `service=keycloak` with `call=token` and status 400 or 0, or with
`call=members` or `call=user` and status 403, look at the reconciler's Keycloak client
instead: status 0 on `call=token` also means an empty or unreadable client-secret file,
and 403 on `call=members` or `call=user` means the client lost its permission to read
users. Run `make install-auth`, then `make install-xnat`.

### A3 Removal delayed

A removal has been due for 15 minutes. Look at A2, A4, A5 and A10 first, at
`event=protected_settings_unreadable` (no change is made while XNAT's site settings
`primaryAdminUsername` and `receivedFileUser` cannot be read), and at
`event=full_read_complete` after a restart. For one urgent removal, remove the XNAT site
role by hand in XNAT; the reconciler's next read finds it gone.

### A4 Change keeps failing

See `event=change_failed` (`status`, `reason`) and the `reason` label of the metric
`change_failures_total`. The label `reason="protected_unreadable"` has no
`change_failed` line: XNAT did not answer the read of its site settings, so every change
of that check was dropped; see `event=protected_settings_unreadable` and A10. `reason=keycloak_failed`: Keycloak answered
the live read of a user with an error; see A2. A 409 or 500 on `Administrator`: check
that the reconciler's XNAT account is enabled and verified, then run
`make install-xnat`. `reason=not_confirmed` on a grant: XNAT answered the `PUT` but the
XNAT site role is not listed afterwards; check XNAT's log for that login.

A removal that XNAT answered but that still lists the XNAT site role is not a failure:
`event=role_remains`, and the next check sends the next `DELETE` (an older account
can hold the role in both of XNAT's role tables). A removal that stays held raises A3;
then XNAT's cached copy of the account is usually stale after a direct database edit:
delete that login's row from XNAT's table `xs_item_cache`, and the next check removes the
role.

A change that XNAT answered, followed by a failed read of the account's XNAT site roles,
is logged as `event=role_granted` or `event=role_removed` with `confirmed=false` and the
`status` of that read, and counted with `reason="confirm_read_failed"`; the next holder
read shows whether the change took effect, and a read that keeps failing raises A4.

### A5 Mapping skipped

See `event=mapping_skipped` and its `reason`. `group_missing` or `group_read_failed`:
re-create the Keycloak group or fix its path in the inventory. `role_undefined`: XNAT does
not define the mapped XNAT site role; fix the name, or install the XNAT plugin that
defines it (while the mapping is skipped, the reconciler reads XNAT's list of XNAT site
roles at every check, so the mapping resumes within about two minutes of XNAT's
restart). For a mapping no longer wanted, set `retire: true`. A skipped mapping still
removes the XNAT site role from disabled, deleted and (while `/scout-user` and
`/scout-admin` can be read) unapproved users, except a mapping skipped with
`role_undefined`, which changes nothing.

### A6 Pending user needs an operator

See `event=pending_user`. This alert fires only while account sync is not live; while
account sync is live, A13 replaces it. A Keycloak username never changes, so the fix is
on the XNAT side. `login_taken`: compare the XNAT account that has the derived login with
the Keycloak user. When an XNAT site administrator confirms that the account is the
user's own, the administrator adds the Keycloak auth link as in A13 `login_taken`;
otherwise the administrator creates the user's account under a free valid XNAT login
with `POST /xapi/users` (A13 `login_taken`). `invalid_login`: the administrator creates
the user's account under a free valid XNAT login with `POST /xapi/users`. The pending-user
read finds a new XNAT login within 15 minutes.

A Keycloak auth link added or corrected by hand must name the Keycloak username in
lowercase, as Keycloak stores it: XNAT and the reconciler match it exactly, so a link to
`JDoe` neither signs `jdoe` in nor gets `jdoe` a mapped XNAT site role. The reconciler
sees a link changed on an existing account only at its daily refresh; restart the
reconciler to pick the change up at once:
`kubectl rollout restart deployment/xnat-role-reconciler -n xnat` (the namespace is
`xnat_namespace`, by default `xnat`).

### A7 Daily refresh not completed

No start-up fill or daily refresh has completed for 26 hours, or none since the
container started 26 hours ago. See `event=full_read_complete`,
`event=full_read_list_failed`, and A2 and A10. Restore XNAT's speed; restarting the
reconciler starts a new full read at once.

### A8 Dry-run with planned changes

Dry-run has kept planned changes from being applied for at least 90% of the last
24 hours. Review the planned changes in the log
(`dry_run=true`) and on the dashboard, then set `xnat_role_reconciler_dry_run: false` or
remove the mapping's `dry_run: true`, and run `make install-xnat`. The alert clears about
2.5 hours after dry-run ends, once fewer than 90% of the last 24 hours had planned changes.
While XNAT's site settings `primaryAdminUsername` and `receivedFileUser` cannot be read
(`event=protected_settings_unreadable`, or A2 while XNAT is unavailable), dry-run logs no
planned change.

### A9 Pod restarting

Check the pod's events and last log lines, the two Secrets and the image; see A1.

### A10 XNAT reads failing

XNAT answered more than three reads in one hour with an error or an incomplete list. The
metric `read_failures_total` names the `call`. A read that XNAT did not answer (a connection
error, a timeout or status 502-504) is not counted when the two or more XNAT requests
(reads or writes) sent right before the read also went unanswered: that read starts or
continues the back-off, and the alert of A2 fires after 10 minutes of back-off. An XNAT
outage that ends before those 10 minutes adds at most two to the metric
`read_failures_total` and fires neither the alert of A10 nor the alert of A2; the log events
`event=backoff` and `event=backoff_end` record the outage. The reconciler keeps the count of
unanswered requests in memory, so a reconciler restart during an XNAT outage counts up to
two more reads; when the log shows `event=backoff` in the same hour, see A2.

- `holders`: `event=holder_read_failed`, or `event=full_read_list_failed step=holders`
  during a start-up fill or daily refresh. The reconciler plans from the last holder
  list it read; before the first successful read after a start-up it changes nothing for
  that mapping.
- `roles`: `event=full_read_list_failed step=roles`, or `event=roles_read_failed` while a
  mapping is skipped with `role_undefined`. XNAT did not list its defined XNAT site roles;
  grants wait until the read succeeds after a start-up, and a skipped mapping stays
  skipped until a read succeeds.
- `links`: `event=link_read_failed` with the login and the `status` of XNAT's answer
  (logged at WARNING once per status, then at DEBUG). The reconciler reads that account's
  auth links again 1 minute after the failure when the account holds a mapped XNAT site
  role, or while account sync is live and an enabled approved Scout user who is not a
  blocked user has no account; otherwise 15 minutes after it. Until a read succeeds, no
  XNAT site role grant or removal, disable or enable of that account is made (each change
  reads the account's auth links first), and every create call waits (A18); changes to
  other accounts go ahead.
- `logins`: `event=login_list_failed` or `event=full_read_list_failed step=logins`. New
  XNAT accounts are not found until the read succeeds.
- `settings`: `event=protected_settings_unreadable` or
  `event=full_read_list_failed step=protected`. No change is made while either site
  setting cannot be read.
- `profiles`: `event=profiles_read_failed` (WARNING once per `status`, then DEBUG while
  the same `status` repeats). Account sync's read of every account's enabled and verified
  flags (`GET /xapi/users/profiles`, every 15 minutes) failed. Until the read succeeds,
  account sync plans no disable and no enable for an account, except an account that a
  live read, the read after a change or a create call has read since the failure, and
  every blocked user stays blocked; the reconciler tries the read again every minute.

Check XNAT's log for the failing request (the `status` field gives XNAT's answer).

### A11 Unexpected error

The reconciler hit an error its code does not expect. See `event=step_error` and the
traceback after it. The reconciler drops its queued work, waits one minute and starts
again from the next Keycloak check; a repeating error shows as a steady count. Report the
traceback.

### A12 Credentials refused

XNAT refused the reconciler's sign-in (`event=xnat_signin_rejected`, also logged when XNAT
answers 401 to a request right after a new sign-in) or answered 403 on a list or
site-setting read (`event=xnat_access_refused`: the account lost `Administrator`), or
Keycloak answered 401 or 403 to the reconciler's token or group read (`service=keycloak`
with `call=token` or `call=groups` in `event=request_unavailable` or `event=backoff`). The
metric `credentials_rejected` names the service. The metric keeps its value until the next
request to that service succeeds, so a later outage of the same service also shows here:
an `event=backoff` line with a status other than 401 or 403 means the service is
unreachable (see A2).

After one XNAT refusal the reconciler sends XNAT nothing until its password file changes,
the pod restarts, or 6 hours pass (then one sign-in), because XNAT locks an account at the
20th rejected sign-in however far apart. Run `make install-xnat`: it repairs the account
and password and restarts the reconciler when either changed. When the alert still fires
a few minutes later, `make install-xnat` found nothing to repair (for example, an
administrator already gave the account `Administrator` back, or the refusal was
temporary): restart the reconciler with
`kubectl rollout restart deployment/xnat-role-reconciler -n xnat` (the namespace is
`xnat_namespace`, by default `xnat`). For a refused Keycloak token or group read run
`make install-auth`, then `make install-xnat`; the reconciler tries Keycloak again at its
next check, within a minute. On a Flux site, bump the cluster-var `xnat_setup_revision`
in place of `make install-xnat`, and re-import the realm in place of `make install-auth`
(`deploy/README.md`, XNAT).

### Tools for the account sync runbook

The commands assume XNAT's namespace `xnat` (`xnat_namespace`).

- **XNAT request as `admin`** (the password is the inventory variable
  `xnat_admin_password`), from inside XNAT's pod; add
  `-H 'Content-Type: application/json' -d '<body>'` for a body:
  `kubectl -n xnat exec xnat-0 -c xnat -- curl -s -u 'admin:<password>' -X PUT http://localhost:8080/xapi/users/<login>/enabled/true`.
  Read one account with `GET /xapi/users/<login>/`; the trailing slash keeps XNAT from
  reading a login ending such as `.org` as a format.
- **SQL in XNAT's database**: find the primary with
  `kubectl -n xnat get pod -l cnpg.io/cluster=xnat-postgres,cnpg.io/instanceRole=primary -o name`,
  then `kubectl -n xnat exec <pod> -c postgres -- psql -d xnat -c "<SQL>"`.
- **The reconciler's log events**:
  `kubectl -n xnat logs deploy/xnat-role-reconciler --since=24h | grep 'event=account_blocked'`,
  or in Grafana Explore on Loki: `{namespace="xnat", container="reconciler"} |= "event=account_blocked"`.
- **Restarts**: the reconciler with
  `kubectl -n xnat rollout restart deployment/xnat-role-reconciler`, XNAT with
  `kubectl -n xnat rollout restart statefulset/xnat`.
- **A free valid XNAT login**: a letter followed by at most 63 letters, digits, `-`, `_`,
  `'` or `.`, not one of the nine fixed-path logins of A13 `invalid_login`, and absent from
  the list `GET /xapi/users` (XNAT compares logins case-sensitively).

### A13 Blocked user

Account sync has not been able to give an enabled approved Scout user an enabled XNAT
account for an hour. See `event=account_blocked`, which names the Keycloak username
(`keycloak_user`), the XNAT login (`login`) and the `reason`; the metric `blocked_users`
counts blocked users by `reason`. Account sync tries a blocked user again when the user's
Keycloak data or the account's flags change, at the daily refresh, and after a restart.
Only an XNAT site administrator (an XNAT account with `Administrator`) sends the requests
below, as that account or as `admin` (section "Tools for the account sync runbook").

- `no_profile`: the Keycloak user has no email. The user or a Keycloak admin fills it in;
  the next Keycloak check sends the create call. A missing first or last name does not
  block a user: the create call sends the Keycloak username in its place.
- `invalid_login`: XNAT's login rule refuses the derived XNAT login, or the login is one
  of the nine names that XNAT's user REST API serves from a fixed path (`profiles`,
  `profile`, `authProviders`, `current`, `active`, `rolemap`, `roles`, `projects`,
  `username`). Account sync never creates, disables or enables an account with a
  fixed-path login and, while account sync is live, grants that account no XNAT site role.
  The administrator therefore disables that account at offboarding with
  `PUT /xapi/users/<login>/enabled/false`, enables it with
  `PUT /xapi/users/<login>/enabled/true`, and grants its XNAT site roles by hand with
  `PUT` or `DELETE /xapi/users/<login>/roles/<role>`. These three-segment paths match no
  fixed route of XNAT 1.10.2.2 (`UsersApi.java:560, 743, 761`). Shorter paths can:
  `GET /xapi/users/<login>` for all nine logins, and for `profile`, `active` and `roles`
  also two-segment paths such as `/xapi/users/<login>/enabled` or `.../roles`, which
  match `profile/{username}`, `active/{username}` and `roles/{role}`
  (`UsersApi.java:145, 259, 517, 661`). Check the result in the list
  `GET /xapi/users/profiles`. When no account exists, the administrator creates one under
  a free valid XNAT login with `POST /xapi/users`, as in the second case of `login_taken`.
- `protected_login`: the derived XNAT login is the login of `admin`, of the reconciler's
  own account, or of the account that XNAT's site setting `primaryAdminUsername` or
  `receivedFileUser` names. Resolve it as the second case of `login_taken`: a new account
  under a free valid XNAT login with `POST /xapi/users`.
- `login_taken`: another account holds the derived XNAT login. Compare that account with
  the Keycloak user (`event=account_blocked` names both). When the administrator confirms
  that the account is the user's own, whatever other sign-in methods the account has (such
  as a password or LDAP), the administrator first puts the user in the mapped Keycloak
  group of each mapped XNAT site role the account holds (such as `/scout-admin` for
  `Administrator`): the linked account is a managed account, so the reconciler's next
  Keycloak check removes each mapped XNAT site role whose group the user is not in. The
  administrator then adds the Keycloak auth link in XNAT's database and restarts the
  reconciler:

  ```sql
  INSERT INTO xhbm_xdat_user_auth (created, disabled, enabled, timestamp, auth_method,
    auth_method_id, auth_user, xdat_username, failed_login_attempts)
  VALUES (now(), to_timestamp(0), true, now(), 'openid', 'keycloak',
    '<keycloak username>', '<login>', 0);
  ```

  When the account belongs to someone else, the administrator creates the user's account
  under a free valid XNAT login with `POST /xapi/users` and this body; account sync then
  finds the account by its Keycloak auth link:

  ```json
  {"username": "<free login>", "firstName": "<first>", "lastName": "<last>",
   "email": "<email>", "enabled": true, "verified": true,
   "authorization": {"type": "default", "authUser": "<keycloak username>",
                     "authMethod": "openid", "authMethodId": "keycloak",
                     "failedLoginAttempts": 0}}
  ```

- `create_rejected`: XNAT rejected the create call. The log field `status` tells a 400
  (XNAT refused the names or the email) from another 4xx (a fault of the reconciler or of
  a proxy). For a 400, correct the name or email in Keycloak (XNAT refuses `&`, `<`, `>`,
  `"` and `/` in names); the next Keycloak check tries again. For another 4xx, see A2,
  then restart the reconciler.
- `repeated_failure`: a create call that XNAT answered with a server error other than
  502-504, or an enable, failed 3 times within 30 minutes. Find
  `event=account_change_failed` with the same `keycloak_user` or `login`, read the `reason`
  and `status` of that line, and see A2, A10 and A15.

### A14 Approval group unavailable

Account sync could not read `/scout-user` or `/scout-admin` for 5 minutes. See
`event=approval_group_unavailable` with `group`, `reason` and `status`.
`group_missing`: re-create the group, or rename it back. `group_read_failed`: Keycloak
answered the member read with the error `status`, or the 30-second limit of a Keycloak
check passed (`status` 0); see A2. Meanwhile account sync creates, disables and enables
no account, and every blocked user stays blocked. A5 covers the role mappings.

### A15 Account change keeps failing

An account create, disable or enable failed at least 3 times in 30 minutes. See
`event=account_change_failed` with `action`, `reason` and `status`, and the `reason`
label of the metric `account_change_failures_total`.

- `reason=outcome_unknown`: XNAT did not answer the write (no answer, a timeout, or
  502-504). A create call or an enable is tried again at a following Keycloak check, and
  the failure never counts toward `repeated_failure` (A13).
- `reason=protected_unreadable` has no `account_change_failed` line: XNAT did not answer
  the read of its site settings; see `event=protected_settings_unreadable` and A10.
- `reason=confirm_read_failed` is logged as the write's own event
  (`event=account_created`, `account_disabled`, `account_enabled` or `account_verified`)
  with `confirmed=false`.
- `reason=keycloak_failed`, `xnat_refused`, `bad_response` or `not_confirmed`: see A2,
  and XNAT's log for the login.

### A16 Disable delayed

An account disable has been due for 15 minutes. Check A2, A10, A14 and A15 first. At a
site's first switch-on, more than about 900 disables keep this alert firing until they
are done. For one urgent disable of an unapproved user's account, an XNAT site
administrator sends `PUT /xapi/users/<login>/enabled/false`; account sync keeps the
account disabled.

### A17 Account sync dry-run with planned changes

Account sync's dry-run has kept planned account changes from being applied for at least
90% of the last 24 hours. Before the review, wait until the dry-run plan is complete: the
metric `scout_xnat_role_reconciler_planned_account_changes` then has a sample for each
`action`, and a 0 is a planned count. The metric has no sample until the start-up fill and
the reads of both approval groups (A14), of XNAT's site settings and of every account's
flags have succeeded. After a failed flags read (`event=profiles_read_failed`), the
metric drops its sample at the next Keycloak check that reads both approval groups and
XNAT's site settings, and has a sample again once a flags read has succeeded and the
dry-run plan is made again, at the latest at the next such Keycloak check. Without a
sample, `event=account_planned` may list part of the plan or none of it. Review
`event=account_planned`, then set to false whichever is true,
`xnat_role_reconciler_account_sync_dry_run` or `xnat_role_reconciler_dry_run`, and run
`make install-xnat`.

### A18 Auth-link read keeps failing

A10 fires with `call=links`, and `event=link_read_failed` names the login and `status`
(repeated at DEBUG while the read keeps failing with the same `status`). Until a read of
that account's auth links succeeds, account sync sends no create call for any user, so
approved users without an account wait, and makes no change of that account (A10);
changes to other accounts go ahead. There is no bypass: a restart of the reconciler does
not release the create calls, because its start-up fill reads the account's auth links
again. An XNAT site administrator reads the account with
`GET /xapi/users/authDetails/<login>/` as `admin` (section "Tools for the account sync
runbook"), finds the failing request in XNAT's log by the `status`, and repairs the
account as XNAT's log says. When XNAT's log names no cause the administrator can repair,
report the `status`, the exception class and the time of the failing request to
Scout's maintainers, without the login, names, emails or other profile data from XNAT's
log; the create calls stay held until the read succeeds. After the repair,
`read_failures_total{call="links"}` stops rising. While account sync is live,
`event=account_created` follows for each waiting user within two minutes (the repeated
read, then the next Keycloak check). In dry-run the read is repeated 15 minutes after the
last failure, and `event=account_planned action=create` follows; with account sync off
no create call is planned.

### Other situations

| Situation | Action |
| --- | --- |
| XNAT's database was restored | Restart the reconciler; it reads XNAT again at once. |
| A user lost `Administrator` | Look for `event=role_removed` with the login; expected after a Keycloak change. Otherwise check the user's membership of the mapped Keycloak group, and A6. |
| `event=account_unreadable` | XNAT rejects the login as badly formed, so the reconciler cannot read the account's auth links and never changes the account. Check the account in XNAT and change its XNAT site roles by hand if needed. |
| The dashboard lists a local account holding a mapped XNAT site role | `event=local_holder`. Decide whether the account is legitimate; otherwise remove the XNAT site role by hand. The reconciler never changes local accounts. |
| Stop all changes now | Set `xnat_role_reconciler_dry_run: true` and run `make install-xnat`. On a Flux site, set `dryRun: true` in `xnat-role-reconciler-site-values`. |
| Account sync stopped | After account sync is switched off, rolled back, or stopped by "Stop all changes now", an account that account sync disabled stays disabled, also after its user is approved again. List the logins of `event=account_disabled` whose users are approved again. An XNAT site administrator enables each with `PUT /xapi/users/<login>/enabled/true`, only after confirming that the user is the person who held the account. |
| Remove a person for good | Offboard the user or disable the Keycloak user; never delete the Keycloak user. A new Keycloak user with the same username gets the old XNAT account and its projects once the new user is an enabled approved Scout user. When the Keycloak user was already deleted, a Keycloak admin gives any other person a username other than the deleted one. |
| Keep one person out of XNAT | Offboard the user or disable the Keycloak user: while account sync is live, a disable made only in XNAT is undone within 15 minutes. For an immediate stop, disable the Keycloak user first, then send `PUT /xapi/users/<login>/enabled/false` as an XNAT site administrator. |
| Rotate a credential | Change the vault value, then `make install-xnat` (XNAT password) or `make install-auth` and `make install-xnat` (Keycloak client secret). On a Flux site, see `deploy/README.md`, XNAT. |
