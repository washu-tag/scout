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

A mapped group other than `/scout-admin` and `/scout-user` must exist in Keycloak.
Declare it in `keycloak_site_groups` (the `keycloak` role) and admins manage its members
from the launchpad user console (ADR 0048).

A changed list or dry-run setting changes the pod template, so `make install-xnat`
restarts the pod with it. Retiring a mapping: set `retire: true`, preview it with
`dry_run: true`, then apply and delete the entry afterwards. Deleting an entry without
retiring it leaves its XNAT site role in place.

Sites that map an XNAT site role that a Pluggable App also grants must first turn that
grant off: otherwise the app grants the role again on every install and upgrade.

## Monitoring

The chart ships the Grafana dashboard "XNAT role sync" (folder Scout, ADR 0038).
`make install-monitor` renders the twelve alert rules below while `enable_xnat` is true and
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

See `event=pending_user`. `login_taken`: compare the XNAT account that has the derived
login with the Keycloak user, then add a Keycloak auth link to the right XNAT account or
rename the Keycloak user. `invalid_login`: change the Keycloak username, or grant by hand
to an account the user can use.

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
metric `read_failures_total` names the `call`:

- `holders`: `event=holder_read_failed`, or `event=full_read_list_failed step=holders`
  during a start-up fill or daily refresh. The reconciler plans from the last holder
  list it read; before the first successful read after a start-up it changes nothing for
  that mapping.
- `roles`: `event=full_read_list_failed step=roles`, or `event=roles_read_failed` while a
  mapping is skipped with `role_undefined`. XNAT did not list its defined XNAT site roles;
  grants wait until the read succeeds after a start-up, and a skipped mapping stays
  skipped until a read succeeds.
- `links`: `event=link_read_failed` with the login. The reconciler reads that account's
  auth links again 1 minute after the failure when the account holds a mapped XNAT site
  role, otherwise 15 minutes after it. Until a read succeeds, a removal from that account
  waits; changes to other accounts go ahead.
- `logins`: `event=login_list_failed` or `event=full_read_list_failed step=logins`. New
  XNAT accounts are not found until the read succeeds.
- `settings`: `event=protected_settings_unreadable` or
  `event=full_read_list_failed step=protected`. No change is made while either site
  setting cannot be read.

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
next check, within a minute.

### Other situations

| Situation | Action |
| --- | --- |
| XNAT's database was restored | Restart the reconciler; it reads XNAT again at once. |
| A user lost `Administrator` | Look for `event=role_removed` with the login; expected after a Keycloak change. Otherwise check the user's membership of the mapped Keycloak group, and A6. |
| `event=account_unreadable` | XNAT rejects the login as badly formed, so the reconciler cannot read the account's auth links and never changes the account. Check the account in XNAT and change its XNAT site roles by hand if needed. |
| The dashboard lists a local account holding a mapped XNAT site role | `event=local_holder`. Decide whether the account is legitimate; otherwise remove the XNAT site role by hand. The reconciler never changes local accounts. |
| Stop all changes now | Set `xnat_role_reconciler_dry_run: true` and run `make install-xnat`. |
| Rotate a credential | Change the vault value, then `make install-xnat` (XNAT password) or `make install-auth` and `make install-xnat` (Keycloak client secret). |
