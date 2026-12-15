# ADR 0049: XNAT Accounts Follow Keycloak Approval

**Date:** 2026-12
**Status:** Proposed
**Decision Owner:** TAG Team
**Amends:** ADR 0044 at eleven places, each marked in ADR 0044 with "(Amended by ADR
0049: …)", so `grep -n "ADR 0049" docs/internal/adr/0044-*.md` finds them after the
note at the top of ADR 0044:

- Context: requirement 10
- Section "XNAT accounts and their auth links": when a pending user stops being pending
- Section "How the reconciler works": step 5 (one place, on the grant and the
  pending-user read)
- Section "Skipped mappings", two places: which XNAT answers 403 count as a refusal of
  the reconciler's credentials, and how soon a failed auth-link read is repeated
- Section "Operations": the pending-user alert
- Section "Security": a new Keycloak user who reuses a username
- Section "Consequences", four places: the grant to a pending user, the XNAT load, the
  script-only user, and disabling the accounts of deleted or renamed users

## Context

Today XNAT's openid plugin (the XNAT plugin that signs users in through Keycloak) creates
a user's XNAT account at the user's first browser sign-in. Until then the owner of an
XNAT project cannot add the user to the project, and Data Explorer (Scout's imaging
application) cannot find the user. After a user is offboarded, disabled or deleted in
Keycloak, the XNAT account stays enabled, and its XNAT alias tokens (XNAT's own API keys)
keep working.

Terms from ADR 0044, with the gist of each:

- *Reconciler*: Scout's service that gives XNAT site roles (such as `Administrator`) to
  members of Keycloak groups, as a *mapping* from a Keycloak group to an XNAT site role
  says.
- *Keycloak check*: the reconciler's read of Keycloak, every 60 seconds. *Grants* and
  *removals* are the reconciler's changes of XNAT site roles.
- *Approved Scout user*: a direct member of `/scout-user` or `/scout-admin` (the
  *approval groups*). Both groups grant the Keycloak client role `xnat-access`, which the
  openid plugin requires at sign-in. *Offboarding* removes a user from both approval
  groups in the user console of the launchpad (Scout's landing page).
- *Keycloak auth link*: XNAT's record that ties an XNAT account to a Keycloak username. A
  *managed account* is an account with at least one Keycloak auth link that is neither a
  *protected account* (such as XNAT's `admin`) nor an *unreadable account* (whose links
  XNAT does not return). For account sync, a managed account also excludes an account
  with a *fixed-path login* (section Creating); ADR 0044's removals still cover such an
  account.
- *In-memory copy*: the reconciler's copy of every account's Keycloak auth links, filled
  after start-up (the *start-up fill*) and read again each day (the *daily refresh*).
- *Live read*: reading Keycloak and XNAT again just before a change.
- *Pending user*: an enabled approved Scout user who is a direct member of a mapping's
  Keycloak group and whom no Keycloak auth link names yet.
- *Dry-run*: ADR 0044's reconciler-wide setting under which the reconciler logs changes
  instead of making them; ADR 0044 also gives each mapping its own dry-run. *XNAT
  back-off*: the pause after XNAT stops answering.

Terms of this ADR:

- *Enabled approved Scout user*: an approved Scout user whose Keycloak user is enabled.
- *Account sync*: the reconciler creates, disables and enables XNAT accounts so that a
  managed account is enabled while a user its links name is an enabled approved Scout
  user. A *create call* is the XNAT REST request that creates one account. Account sync
  is *live* when account sync's switch (section Settings) is on and neither ADR 0044's
  dry-run nor account sync's own dry-run is on.
- *XNAT login*: XNAT's term for an account's username (XNAT's `login` field), as opposed
  to the Keycloak username. A *valid XNAT login* is a letter followed by at most 63
  letters, digits, `-`, `_`, `'` or `.`. The *derived XNAT login* is the XNAT login the
  openid plugin derives from a Keycloak username by replacing every other character
  with `_`: Keycloak `a.b@site.org` gives `a.b_site.org`.
- *Blocked user*: an enabled approved Scout user whom account sync cannot give an enabled
  XNAT account. An XNAT site administrator (an XNAT account with the XNAT site role
  `Administrator`) resolves a blocked user by hand, following the runbook.
- XNAT *refuses* a disable, an enable or a change of the verified flag when XNAT answers
  the request with an error status other than 401, 403 (a refused credential) and
  502–504 (ADR 0044's XNAT unavailable, `httpio.py:12`), or answers with success while
  the next read of the account shows the change not made. XNAT *rejects a create call as
  invalid* when XNAT answers the create call with a status from 400 to 499, except 401
  and 403 (XNAT refuses the reconciler's credential or access) and 409 (the XNAT login
  already exists).
- *Keycloak admin*: a person who administers Scout's Keycloak realm.

Statements about XNAT's behaviour come from XNAT 1.10's source and from tests on XNAT
1.10.2.1.

## Assumptions

1. **A Keycloak username never changes.** In Scout's realm a user cannot edit the
   username (Keycloak's realm setting "Edit username" is off), GitHub and Microsoft
   sign-in set the username once, and while that setting is off neither the Keycloak
   admin console, Keycloak's admin REST API nor the launchpad's user console can change
   the username. A Keycloak admin does not switch "Edit username" on.
2. **Scout never deletes a Keycloak user.** Scout removes a user by offboarding (ADR
   0025). Only a Keycloak admin deletes a user, by hand; the username is then free to be
   taken again.
3. **The Keycloak client role `xnat-access` comes only from direct membership of an
   approval group.** Scout grants the role nowhere else and creates no subgroups of the
   approval groups. At a site that granted the role another way, account sync disables
   those users' XNAT accounts, and a dry-run lists the accounts first.
4. **The reconciler and the openid plugin derive the same XNAT login.** The openid plugin
   derives the XNAT login by filling its provider property `usernamePattern` from the
   user's token and then replacing characters by a fixed rule, and the reconciler fills
   the same pattern, the value Scout configures, and applies the same rule. A site that
   changes the property must not switch account sync on.

## Requirements

1. In normal operation, an enabled approved Scout user who is not a blocked user has a
   linked XNAT account about a minute after approval. At a site's first switch-on,
   accounts are created one XNAT request at a time, which takes minutes to hours with
   the number of users.
2. Account sync never creates a second account for a Keycloak username that a Keycloak
   auth link already names.
3. In normal operation, an account is disabled about a minute after its users stop being
   enabled approved Scout users, and enabled about a minute after a user it names is an
   enabled approved Scout user again, unless that user is a blocked user. A change made by
   hand in XNAT is corrected at the next 15-minute read (the read of every account's
   flags, section Order and alerts).
4. Account sync deletes nothing in XNAT, and an XNAT site administrator can set back each
   change of account sync through XNAT's REST API. A created account remains, disabled,
   because XNAT cannot delete an account.
5. A site can switch account sync off, or dry-run account sync while XNAT site roles
   change as usual.
6. A user who stays a blocked user for an hour raises an alert. Logs name users by
   Keycloak username and XNAT login only, never by the first name, last name or email
   that account sync reads.

The Accepted rows in section Scenarios are the known exceptions to these requirements.

## Decision

At each Keycloak check the reconciler reads the members of both approval groups, with
their enabled state, names and email, and compares them with the in-memory copy and with
the managed accounts' enabled state.

### Creating

- For an enabled approved Scout user whom no Keycloak auth link names, the reconciler
  first makes a live read of the Keycloak user and of the account that already has the
  derived XNAT login, if one does. When that account's Keycloak auth link names the user,
  the account is the user's, and nothing is created. Otherwise, unless the user is a
  blocked user, the reconciler sends a create call with the derived XNAT login, the user's
  names and email, no password, the enabled and verified flags set, and a Keycloak auth
  link to the user's Keycloak username.
- The user is a blocked user, and no create call is sent, when the user has no first name,
  last name or email; the derived XNAT login is not a valid XNAT login, is a protected
  account's, or is a *fixed-path login* (a login equal to a fixed path name of XNAT's
  user REST API, such as `current` or `profile`, whose account the REST endpoint
  `GET /xapi/users/{login}` cannot return); or an unreadable account, an account with no
  Keycloak auth link, or an account with a link to a different Keycloak username already
  has the derived XNAT login. A create call that XNAT rejects as invalid also makes a
  blocked user.
- The reconciler sends no create call while an account's auth-link read has failed and no
  later read of that account has succeeded, because the link of a user who has no account
  yet may be on that account. While account sync is live and an enabled approved Scout user
  who is not a blocked user has no account, the reconciler repeats such a read 60 seconds
  later instead of ADR 0044's 15 minutes, still as one of ADR 0044's background reads, so a
  read that keeps failing raises ADR 0044's alert "XNAT Reads Failing" within minutes.
- The reconciler sends requests for a blocked user again only when the member list or
  the 15-minute read shows a change that could unblock the user, at the daily refresh,
  and after a restart. A create call that XNAT does not answer, or answers with 502–504
  (XNAT unavailable), is tried again at a following Keycloak check, after the XNAT back-off
  when one is running, and never makes a blocked user.
  A create call that XNAT answers with another server error is tried again at a following
  Keycloak check; after 3 such failures for one user within 30 minutes, the user is a
  blocked user.

### Disabling

- The reconciler disables a managed account when none of the account's Keycloak auth
  links names an enabled approved Scout user. XNAT then refuses every password, alias
  token and Keycloak sign-in of the account, and accepts them again once the account is
  enabled.
- The reconciler trusts the status of Keycloak's REST answers: a user counts as deleted
  only when Keycloak answers that the user does not exist, and an error status, a
  timeout or a missing approval group changes nothing. A wrong member list that Keycloak
  answers with success, such as after a restore, disables the affected accounts until
  Keycloak is corrected.
- A disable that XNAT refuses is retried and alerted on, as ADR 0044 does for a removal.

### Enabling

The reconciler enables a disabled managed account when one of its Keycloak auth links
names an enabled approved Scout user, whoever disabled the account. The reconciler also
sets XNAT's verified flag when the flag is clear (XNAT's inactivity lockout clears the
enabled flag and the verified flag), after the enable or on an account that is already
enabled. To stop a person, a Keycloak admin disables the user in Keycloak; a disable made by
hand in XNAT is undone.

### Order and alerts

- Account sync changes nothing before the start-up fill is complete, while an approval
  group cannot be read, while an XNAT site setting that names a protected account cannot
  be read, during an XNAT back-off, or while XNAT or Keycloak refuses the reconciler's
  credential. ADR 0044's alerts "Daily Refresh Not Completed" (for an unfinished start-up
  fill, only after 26 hours), "Mapping Skipped", "XNAT Reads Failing", "XNAT or Keycloak
  Unreachable" and "Credentials Refused" fire in these cases, except for an approval
  group that cannot be read at a site whose mappings name only the other approval group:
  while account sync's switch is on, an alert fires when an approval group has been
  missing or unreadable for 5 minutes.
- Before each enable or disable the reconciler makes a live read of the Keycloak users
  the account's links name and of the account. A live read, the read after a change and a
  create call that XNAT answers with success also update the account's auth links in the
  in-memory copy and the account's enabled and verified flags that the 15-minute read
  keeps, so the next Keycloak check plans from them.
- Account sync's XNAT requests follow ADR 0044's rules: one request at a time, changes of
  a Keycloak check before background reads, and the XNAT back-off.
- The order of changes is ADR 0044's removals, disables, ADR 0044's grants, enables, then
  create calls. Removals go first because they are few, while a wrong member list can
  queue thousands of disables that would otherwise delay the removal of `Administrator`
  from an enabled account. No kind of change is limited per Keycloak check, but a long run
  of account sync's changes delays the removals of a later Keycloak check by at most one
  Keycloak check, as ADR 0044 rules for a long run of grants.
- While account sync is live, the reconciler grants no XNAT site role to a disabled
  account, or to an account with a fixed-path login (whose enabled flag the live read
  cannot return). The grant to a disabled account comes at the Keycloak check after the
  enable.
- Every 15 minutes the reconciler reads the enabled and verified flags of every account
  with one request to XNAT's user list (the REST endpoint `GET /xapi/users/profiles`), to
  see changes made in XNAT itself; while account sync is live, this read replaces ADR
  0044's pending-user read. When the read fails, an account's flags stay unknown, and
  account sync changes nothing on their basis, until the next 15-minute read or a live
  read of that account.
- While account sync is live, the blocked-user alert replaces ADR 0044's pending-user
  alert.
- An alert fires when 3 of account sync's changes of one kind (create calls, disables or
  enables) fail within 30 minutes, as ADR 0044 alerts on 3 failed changes to one mapped
  XNAT site role.

### Settings

Two boolean Ansible settings: account sync's switch and account sync's own dry-run, both
off by default. With the switch off, account sync does nothing. With the switch on and
account sync not live, account sync logs the changes it would make. A mapping's own
dry-run does not affect account sync. An alert fires when account sync has logged planned
changes without making them for 90% of the last 24 hours, as ADR 0044 alerts on its
dry-run.

### Setting changes back

Account sync changes an account only by create calls and through XNAT's enabled flag and
verified flag. Account sync never uses XNAT's full account update, removes no Keycloak
auth link, and changes no project membership, name or email of an existing account.

| Change of account sync | Set back with |
|---|---|
| A create call | Disabling the account |
| Disabling an account | Enabling the account; its alias tokens work again |
| Enabling an account | Disabling the account |
| Setting the verified flag | Clearing the flag |

While account sync is live, account sync redoes a change that is set back by hand, so a
rollback starts by switching account sync off. The accounts then stay as they are, and an
XNAT site administrator sets back what is needed.

### Scope

Account sync never changes a protected account, an unreadable account, an account with a
fixed-path login, or an account without a Keycloak auth link. Ending an XNAT session that
is already open is outside this ADR.

## Security

- No new credential: the reconciler's XNAT `Administrator` account and the Keycloak
  client role `view-users` (of Keycloak's `realm-management` client) already allow
  account sync.
- While account sync is live, offboarding, disabling or deleting a Keycloak user also
  disables the user's managed XNAT accounts, unless another Keycloak auth link of the
  account names an enabled approved Scout user.
- A new Keycloak user who takes a deleted user's username gets the old account once the
  new user is an enabled approved Scout user. Account sync does not add this exposure: Scout
  sets the openid plugin's `usernamePattern` to `[preferred_username]`, so a Keycloak auth
  link names the Keycloak username (ADR 0044), where the plugin's default
  `[providerId]_[sub]` would name Keycloak's user ID. Assumption 2 keeps this rare, and the
  runbook tells a Keycloak admin to offboard a user instead of deleting the Keycloak user.

## Consequences

- The owner of an XNAT project can add any approved Scout user to the project, and Data
  Explorer can search XNAT's user list.
- XNAT's site setting `restrictUserListAccessToAdmins` is off by default, so every XNAT
  user can read the first name, last name and email of every account in XNAT's user list.
  Account sync adds approved Scout users who have never opened XNAT to that list, and
  their accounts stay after offboarding.
- A mapped XNAT site role reaches a user who has never signed in to XNAT a Keycloak check
  after the account is created.
- Switching account sync on at a running site disables the accounts of users who are no
  longer enabled approved Scout users. Account sync is therefore off by default, and a
  site reviews a dry-run first.
- While account sync's switch is on, the reconciler reads both approval groups at every
  Keycloak check, also when the only mapping is `/scout-admin` → `Administrator`.
- Every user ever approved keeps an XNAT account, because XNAT cannot delete one, so ADR
  0044's start-up fill and daily refresh, one request per account, grow with every user
  ever approved. The member read of `/scout-user` costs one Keycloak request per 500
  members at each Keycloak check.
- After a restart, disables wait for the start-up fill, which takes longer at a large
  site.

## Rejected alternatives

- **A Keycloak extension that acts at the Keycloak change.** Keycloak would hold an XNAT
  `Administrator` credential and need its own retry for missed changes.
- **The launchpad creates the account at the user's next Scout sign-in.** The launchpad
  would miss users who have not signed in since approval, and could not disable.
- **The reconciler adds the missing link to an account without one.** The account may
  belong to another person whose username gives the same derived XNAT login, while a
  blocked user only waits for an XNAT site administrator.
- **A lock in XNAT's database around account creation.** The openid plugin and XNAT's
  own pages would have to take the lock, and the reconciler would need database
  credentials.
- **Remove the Keycloak auth link when a user is deleted.** XNAT's REST API cannot remove
  a link, and the removal could not be set back.
- **Disable with XNAT's full account update.** The update also deactivates the
  account's alias tokens for good.
- **A limit on disables per Keycloak check.** Every disable can be set back, and a wrong
  member list is undone in full once Keycloak is corrected.
- **Leave an account disabled by hand in XNAT disabled.** XNAT records no reason for a
  disable, so the reconciler could not tell a disable by hand from its own.
- **Other dry-run designs.** ADR 0044's dry-run alone would stop `Administrator` removals
  during a review; separate switches for creating and disabling would allow accounts that
  are never disabled.
- **A reuse guard that keeps a deleted username's account disabled for a newer Keycloak
  user.** The guard enabled an account only for a Keycloak user created before the
  account's last change in XNAT (XNAT's `lastModified`). The guard blocked the same person
  coming back, every user after a realm rebuild, and accounts that the lockout disabled on
  migrated sites, while any edit of the account, such as a project owner adding the account
  to a project, moved `lastModified` and let the new user through.
- **Accounts for every holder of `xnat-access`.** The reconciler would need a different
  Keycloak read from ADR 0044's approved Scout user (assumption 3).

## Dependencies

- Scout turns XNAT email off by default before account sync is switched on at any site,
  because XNAT sends an email at each create call, each enable and each change of the
  verified flag (`UsersApi.java:335-341, 574-577, 612-619`), and an email cannot be set
  back (#1148).
- Scout stops XNAT's inactivity lockout only at a site that switches account sync on, because
  the lockout would disable accounts that account sync keeps enabled. XNAT 1.10.2.1 has
  no switch for the lockout, so the deploy that switches account sync on sets XNAT's site
  setting `inactivityBeforeLockout` to 50 years, which the lockout never reaches (#1175).
  Scout never sets `inactivityBeforeLockout` while the switch is off, so a site that has
  never switched account sync on keeps XNAT's default or its own value. No deploy-time check enforces the setting, because an
  XNAT site administrator can change it in XNAT's admin UI; section Scenarios accepts a
  lockout turned back on, and a lockout that stays stopped after account sync stops.

## Scenarios

*Handled*: this ADR covers the scenario. *Accepted*: rare and not handled now; a later
change can add handling if the scenario becomes a problem.

| Scenario | Outcome | Status |
|---|---|---|
| **Creating** | | |
| User approved in Keycloak | Account created in about a minute | Handled |
| Users approved before account sync was switched on | Accounts created over the following minutes to hours, one XNAT request at a time | Handled |
| User has no first name, last name or email, for example after a Keycloak sign-in through GitHub whose GitHub profile has a one-word name or none | Blocked user | Accepted |
| Derived XNAT login not valid, a fixed-path login, or a protected account's | Blocked user | Handled |
| Derived XNAT login held by an account linked to a different Keycloak username, an account with no Keycloak auth link, an account linked through another sign-in provider, or an unreadable account | Blocked user; the other account is not changed | Handled |
| An unlinked account `JDoe` against a derived `jdoe` | XNAT compares XNAT logins case-sensitively, so a second account `jdoe` is created, as the openid plugin creates at a first sign-in today | Accepted |
| User's account exists under another XNAT login | Found by its Keycloak auth link; nothing created | Handled |
| User removed between the live read and the create call | Account created, then disabled at the next Keycloak check | Handled |
| XNAT rejects a create call as invalid and saves nothing | Blocked user; retried at the daily refresh or after a change or restart | Handled |
| XNAT does not answer a create call, or answers with 502–504, for example while XNAT restarts | Tried again at a following Keycloak check, after the XNAT back-off when one is running, with no limit and no blocked user; ADR 0044's alert "XNAT or Keycloak Unreachable" fires when XNAT has been unreachable for 10 minutes; the next attempt's live read finds a finished account, an account without its link (blocked user), or no account (a new create call) | Handled |
| XNAT answers a create call with a server error other than 502–504 | Tried again at a following Keycloak check after a new live read, and a blocked user after 3 failures within 30 minutes | Handled |
| One user's create call times out at every attempt while XNAT answers other requests | Tried again at every Keycloak check with no limit; each attempt holds the reconciler's XNAT requests for the length of the request timeout, and the alert of section Order and alerts on 3 failed changes within 30 minutes fires | Accepted |
| Create call times out or the reconciler restarts, and XNAT finished the account | The next live read finds the account by its derived XNAT login and link | Handled |
| XNAT saves the account but not its link (XNAT saves the two in two steps) | Blocked user; the runbook adds the link once an XNAT site administrator confirms that the account is the user's own, and restarts the reconciler, which otherwise finds the link at the daily refresh | Handled |
| An account's auth-link read failed once, at the start-up fill or later | No create call for any user until the read, repeated 60 seconds later, succeeds | Handled |
| One account's auth-link read keeps failing with an answer other than 400 (which would make the account an unreadable account) | No create call for any user until the read succeeds; "XNAT Reads Failing" fires within minutes, and an XNAT site administrator repairs the account following the runbook | Accepted |
| User's link on an unreadable account, or on another XNAT login and added by hand since the last daily refresh | A second account is created without a Keycloak auth link, because XNAT refuses a second auth link for one Keycloak username; blocked user | Accepted |
| **Races with other writers** | | |
| Same user: create call and first browser sign-in at once | One account; the request whose save XNAT handles second (the create call or the sign-in) fails once, and the next live read finds the account | Handled |
| Two Keycloak usernames give one derived XNAT login, and the two accounts are created within milliseconds (create call, first sign-in or an XNAT site administrator) | XNAT can save both links on one account, or let the later first sign-in overwrite the account's names and email and sign that user in once to the other user's account; the same race exists today between two first sign-ins | Accepted |
| Member list read in pages while membership changes | Each change waits for its live read | Handled |
| Keycloak keeps answering with success but alternates between a full and a partial member list | Accounts are disabled and enabled in turn; the one-request-at-a-time rule caps the rate of XNAT requests, and the live reads keep Keycloak busy too | Accepted |
| Two reconcilers briefly overlap | Duplicate attempts; one fails | Accepted |
| **Disabling** | | |
| User offboarded, disabled or deleted in Keycloak | Account disabled; XNAT refuses its passwords, alias tokens and sign-ins | Handled |
| Account with two Keycloak auth links, one user still approved | Account stays enabled | Handled |
| Account with two Keycloak auth links, one username deleted and taken by a new person while the other user stays approved or is approved again | The account stays enabled or is enabled again, so the new person can sign in to the account | Accepted |
| User's link on a protected or unreadable account, or on an account with a fixed-path login | That account is never changed and stays enabled | Accepted |
| XNAT refuses an enable or a change of the verified flag | Retried at the next Keycloak check, and a blocked user after 3 failures within 30 minutes | Handled |
| Users holding `xnat-access` other than by direct membership of an approval group | Their accounts are disabled (assumption 3); a dry-run lists them first | Handled |
| Keycloak or XNAT answers with an error status or times out, or an approval group is missing | Nothing changed until Keycloak or XNAT answers; the alerts of section Order and alerts fire | Handled |
| Keycloak answers a wrong member list with success (restore, mistaken group change) | Affected accounts disabled until Keycloak is corrected, then enabled again with nothing lost | Handled |
| First switch-on at a site with users who are no longer enabled approved Scout users | Their accounts are disabled; a dry-run lists them first | Handled |
| XNAT refuses a disable | Retried and alerted on | Handled |
| User approved again between the live read and a disable | Account disabled until the next Keycloak check, then enabled | Handled |
| **Enabling** | | |
| User enabled or approved again | Account enabled; its alias tokens work again | Handled |
| Account disabled by hand in XNAT, user still approved | Enabled again within 15 minutes | Handled |
| Account enabled by hand in XNAT, user not approved | Disabled again within 15 minutes | Handled |
| Account disabled earlier by XNAT's inactivity lockout | Enabled, and its verified flag set | Handled |
| Keycloak user deleted and created again with the same username, for example the same person signing in again or a rebuilt realm whose users sign in again | Account enabled again once the user is an enabled approved Scout user | Handled |
| Deleted username taken by a different person who becomes an enabled approved Scout user | The old account is enabled, with its projects, so the new person gets the old account, as the openid plugin already does at sign-in with Scout's `usernamePattern` | Accepted |
| XNAT's database restored from a backup taken before accounts were disabled | Accounts disabled since the backup are enabled until the next 15-minute read, which disables them again | Accepted |
| A Keycloak username changed after a Keycloak admin switched "Edit username" on (outside assumption 1) | The old account is disabled, and a new account is created for the new username without the old account's projects | Accepted |
| **Settings** | | |
| Account sync's switch on but account sync not live | Changes logged, not made | Handled |
| Account sync switched off | Accounts stay as they are; an account that account sync disabled stays disabled, also after its user is approved again, until an XNAT site administrator enables it | Handled |
| Account sync stops: switched off, `enable_xnat: false`, or a reconciler release from before this ADR | `inactivityBeforeLockout` stays at 50 years, so nothing disables an offboarded user's account until an XNAT site administrator sets the setting back, as the runbook says | Accepted |
| A site turns XNAT email on | Each create call, enable and change of the verified flag sends an email that cannot be set back | Accepted |
| A site turns XNAT's inactivity lockout back on | The lockout disables accounts, and account sync enables them again | Accepted |
