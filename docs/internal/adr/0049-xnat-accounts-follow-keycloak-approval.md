# ADR 0049: XNAT Accounts Follow Keycloak Approval

**Date:** 2026-12
**Status:** Proposed
**Decision Owner:** TAG Team
**Amends:** ADR 0044 at eight places, each marked in ADR 0044 with "(Amended by ADR
0049: …)", so `grep -n "ADR 0049" docs/internal/adr/0044-*.md` finds them after the
note at the top of ADR 0044:

- Context: requirement 10
- Section "XNAT accounts and their auth links": when a pending user stops being pending
- Section "Operations": the pending-user alert
- Section "Security": a new Keycloak user who reuses a username
- Section "Consequences": the grant to a pending user, the XNAT load, the script-only
  user, and disabling the accounts of deleted or renamed users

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
  XNAT does not return).
- *In-memory copy*: the reconciler's copy of every account's Keycloak auth links, filled
  after start-up (the *start-up fill*) and read again each day (the *daily refresh*).
- *Live read*: reading Keycloak and XNAT again just before a change.
- *Pending user*: an approved Scout user whom no Keycloak auth link names yet.
- *Dry-run*: ADR 0044's setting under which the reconciler logs changes instead of making
  them. *XNAT back-off*: the pause after XNAT stops answering.

Terms of this ADR:

- *Enabled approved Scout user*: an approved Scout user whose Keycloak user is enabled.
- *Account sync*: the reconciler creates, disables and enables XNAT accounts so that a
  managed account is enabled while a user its links name is an enabled approved Scout
  user. A *create call* is the XNAT REST request that creates one account. Account sync
  is *live* when its switch is on and neither ADR 0044's dry-run nor account sync's own
  dry-run is on.
- *XNAT login*: XNAT's term for an account's username (XNAT's `login` field), as opposed
  to the Keycloak username. The *derived XNAT login* is the XNAT login the openid plugin
  derives from a Keycloak username: Keycloak `a.b@site.org` gives `a.b_site.org`.
- *Blocked user*: an enabled approved Scout user whom account sync cannot give an enabled
  XNAT account. An XNAT site administrator (an XNAT account with the XNAT site role
  `Administrator`) resolves a blocked user by hand, following the runbook.
- *Keycloak admin*: a person who administers Scout's Keycloak realm.

Statements about XNAT's behaviour come from XNAT 1.10's source and from tests on XNAT
1.10.2.1.

## Assumptions

1. **A Keycloak username never changes.** In Scout's realm a user cannot edit the
   username (Keycloak's realm setting "Edit username" is off), GitHub and Microsoft
   sign-in set the username once, and neither the Keycloak admin console nor the
   launchpad's user console can change the username. A Keycloak admin does not change a
   username through Keycloak's admin REST API.
2. **Scout never deletes a Keycloak user.** Scout removes a user by offboarding (ADR
   0025). Only a Keycloak admin deletes a user, by hand; the username is then free to be
   taken again.
3. **The Keycloak client role `xnat-access` comes only from direct membership of an
   approval group.** Scout grants the role nowhere else and creates no subgroups of the
   approval groups. At a site that granted the role another way, account sync disables
   those users' XNAT accounts, and a dry-run lists the accounts first.
4. **The reconciler and the openid plugin derive the same XNAT login.** The openid plugin
   derives the XNAT login by an XNAT site setting, and the reconciler applies the value
   Scout configures. A site that changes the setting must not switch account sync on.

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
   hand in XNAT is corrected at the next 15-minute read.
4. Account sync deletes nothing in XNAT, and an XNAT site administrator can set back each
   change of account sync through XNAT's REST API. A created account remains, disabled,
   because XNAT cannot delete an account.
5. A site can switch account sync off, or dry-run account sync while XNAT site roles
   change as usual.
6. A user who stays a blocked user for an hour raises an alert. Logs name users by
   Keycloak username and XNAT login only, never by name or email.

The Accepted rows in section Scenarios are the known exceptions to these requirements.

## Decision

At each Keycloak check the reconciler reads the members of both approval groups, with
their enabled state, names and email, and compares them with the in-memory copy and with
the managed accounts' enabled state.

### Creating

- For an enabled approved Scout user whom no Keycloak auth link names, the reconciler
  first makes a live read of the Keycloak user and of the account that already has the
  derived XNAT login, if one does. When that account's Keycloak auth link names the user,
  the account is the user's, and nothing is created. Otherwise the reconciler sends a
  create call with the derived XNAT login, the user's names and email, no password, and
  a Keycloak auth link to the user's Keycloak username.
- The user is a blocked user, and no create call is sent, when the user has no first name,
  last name or email; XNAT does not accept the derived XNAT login, or the derived XNAT
  login is a protected account's; or an account with no Keycloak auth link, or with a
  link to a different Keycloak username, already has the derived XNAT login.
- The reconciler tries a blocked user again only when the member list or the 15-minute
  read shows a change that could unblock the user, at the daily refresh, and after a
  restart; a retry at any other time sends no request. A create call that XNAT does not
  answer, or answers with a server error, falls under the XNAT back-off and does not make
  a blocked user.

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
names an enabled approved Scout user, whoever disabled the account, and also sets XNAT's
verified flag when the flag is clear (XNAT's inactivity lockout clears both flags). To
stop a person, a Keycloak admin disables the user in Keycloak; a disable made by hand in
XNAT is undone.

**Reuse guard.** Under assumptions 1 and 2, and while account sync is live and the
reconciler runs, a new Keycloak user behind an old username was created after the old
account was disabled. The reconciler therefore enables an account
only when the Keycloak user was created before the account's last change in XNAT;
otherwise the account stays disabled, and the user is a blocked user. An XNAT site
administrator who finds that the user is the same person enables the account by hand,
and the reconciler keeps the account enabled from then on.

### Order and alerts

- Account sync changes nothing before the start-up fill is complete, while an approval
  group cannot be read, during an XNAT back-off, or while XNAT or Keycloak refuses the
  reconciler's credential; ADR 0044's alerts for a stopped Keycloak check and failed reads
  cover these cases.
- Before each enable or disable the reconciler makes a live read of the Keycloak users
  the account's links name and of the account.
- Account sync's XNAT requests follow ADR 0044's rules: one request at a time, changes of
  a Keycloak check before background reads, and the XNAT back-off.
- The order of changes is ADR 0044's removals, disables, ADR 0044's grants, enables, then
  create calls. Removals go first because they are few, while a wrong member list can
  queue thousands of disables that would otherwise delay the removal of `Administrator`
  from an enabled account. No kind of change is limited per Keycloak check, but a long run
  of account sync's changes delays the removals of a later Keycloak check by at most one
  Keycloak check, as ADR 0044 rules for a long run of grants.
- While account sync is live, the reconciler grants no XNAT site role to a disabled
  account; the grant comes at the Keycloak check after the enable. A grant counts as a
  change of the account, so a grant before the reuse guard could let the guard pass.
- Every 15 minutes the reconciler reads the enabled and verified flags of every account
  with one request to XNAT's user list, to see changes made in XNAT itself; while account
  sync is live, this read replaces ADR 0044's pending-user read. When the read fails, the
  flags stay unknown, and account sync changes nothing on their basis until the next
  read.
- While account sync is live, the blocked-user alert replaces ADR 0044's pending-user
  alert.

### Settings

Two boolean Ansible settings: account sync's switch and account sync's own dry-run, both
off by default. With the switch off, account sync does nothing. With the switch on and
account sync not live, account sync logs the changes it would make. A mapping's own
dry-run does not affect account sync.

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

Account sync never changes a protected account, an unreadable account, or an account
without a Keycloak auth link. Ending an XNAT session that is already open is outside
this ADR.

## Security

- No new credential: the reconciler's XNAT `Administrator` account and the Keycloak
  client role `view-users` (of Keycloak's `realm-management` client) already allow
  account sync.
- While account sync is live, offboarding, disabling or deleting a Keycloak user also
  disables the user's managed XNAT accounts.
- A new Keycloak user who takes a deleted user's username does not get the old account,
  apart from the Accepted rows in section Scenarios.

## Consequences

- The owner of an XNAT project can add any approved Scout user to the project, and Data
  Explorer can search XNAT's user list.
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
- **Accounts for every holder of `xnat-access`.** The reconciler would need a different
  Keycloak read from ADR 0044's approved Scout user (assumption 3).

## Dependencies

- Scout turns XNAT email off by default before account sync is switched on at any site,
  because XNAT sends an email at each create call and each enable, and an email cannot be
  set back.
- Scout turns XNAT's inactivity lockout off before account sync can be switched on,
  because the lockout would disable accounts that account sync keeps enabled.

## Scenarios

*Handled*: this ADR covers the scenario. *Accepted*: rare and not handled now; a later
change can add handling if the scenario becomes a problem.

| Scenario | Outcome | Status |
|---|---|---|
| **Creating** | | |
| User approved in Keycloak | Account created in about a minute | Handled |
| Users approved before account sync was switched on | Accounts created over the following minutes to hours, one XNAT request at a time | Handled |
| User has no first name, last name or email | Blocked user | Handled |
| Derived XNAT login not valid, or a protected account's | Blocked user | Handled |
| Derived XNAT login held by an account linked to a different Keycloak username, an account with no Keycloak auth link, an account linked through another sign-in provider, or an unreadable account | Blocked user; the other account is not changed | Handled |
| An unlinked account `JDoe` against a derived `jdoe` | XNAT compares XNAT logins case-sensitively, so a second account `jdoe` is created, as the openid plugin creates at a first sign-in today | Accepted |
| User's account exists under another XNAT login | Found by its Keycloak auth link; nothing created | Handled |
| User removed between the live read and the create call | Account created, then disabled at the next Keycloak check | Handled |
| XNAT rejects a create call as invalid and saves nothing | Blocked user; retried at the daily refresh or after a change or restart | Handled |
| XNAT does not answer a create call, or answers with a server error | XNAT back-off; the next attempt's live read finds a finished account, an account without its link (blocked user), or no account (a new create call) | Handled |
| Create call times out or the reconciler restarts, and XNAT finished the account | The next live read finds the account by its derived XNAT login and link | Handled |
| XNAT saves the account but not its link (XNAT saves the two in two steps) | Blocked user; the runbook adds the link | Handled |
| User's link on an unreadable account, or on another XNAT login and added by hand since the last daily refresh | A second account is created | Accepted |
| **Races with other writers** | | |
| Same user: create call and first browser sign-in at once | One account; the losing side fails once, and the next live read finds the account | Handled |
| Two Keycloak usernames give one derived XNAT login, and the two accounts are created within milliseconds (create call, first sign-in or an XNAT site administrator) | XNAT can save both links on one account; the same race exists today between two first sign-ins | Accepted |
| Member list read in pages while membership changes | Each change waits for its live read | Handled |
| Keycloak keeps answering with success but alternates between a full and a partial member list | Accounts are disabled and enabled in turn; the one-request-at-a-time rule caps the rate of XNAT requests, and the live reads keep Keycloak busy too | Accepted |
| Two reconcilers briefly overlap | Duplicate attempts; one fails | Accepted |
| **Disabling** | | |
| User offboarded, disabled or deleted in Keycloak | Account disabled; XNAT refuses its passwords, alias tokens and sign-ins | Handled |
| Account with two Keycloak auth links, one user still approved | Account stays enabled | Handled |
| Account with two Keycloak auth links, one username deleted and taken by a new person while the other user stays approved | The account is never disabled, so the new person reaches the account | Accepted |
| User's link on a protected or unreadable account | That account is never changed and stays enabled | Accepted |
| XNAT refuses an enable or a change of the verified flag | Retried at the next Keycloak check | Handled |
| Users holding `xnat-access` other than by direct membership of an approval group | Their accounts are disabled (assumption 3); a dry-run lists them first | Handled |
| Keycloak or XNAT answers with an error status or times out, or an approval group is missing | Nothing changed until Keycloak or XNAT answers; ADR 0044's alerts fire | Handled |
| Keycloak answers a wrong member list with success (restore, mistaken group change) | Affected accounts disabled until Keycloak is corrected, then enabled again with nothing lost | Handled |
| First switch-on at a site with users who are no longer enabled approved Scout users | Their accounts are disabled; a dry-run lists them first | Handled |
| XNAT refuses a disable | Retried and alerted on | Handled |
| User approved again between the live read and a disable | Account disabled until the next Keycloak check, then enabled | Handled |
| **Enabling** | | |
| User enabled or approved again | Account enabled; its alias tokens work again | Handled |
| Account disabled by hand in XNAT, user still approved | Enabled again within 15 minutes | Handled |
| Account enabled by hand in XNAT, user not approved | Disabled again within 15 minutes | Handled |
| Account disabled earlier by XNAT's inactivity lockout | Enabled, and its verified flag set, under the reuse guard | Handled |
| Deleted username taken by a new Keycloak user | Account stays disabled and gets no XNAT site role; blocked user | Handled |
| Same person deleted in Keycloak and signing in again | Blocked user until an XNAT site administrator enables the account by hand | Handled |
| Keycloak users created again, for example by a realm re-import | All become blocked users; their retries send no requests until something changes | Handled |
| Account disabled before its user's Keycloak user existed, for example by the lockout on a migrated site | Blocked user until an XNAT site administrator enables the account by hand | Handled |
| Username deleted and taken again within one Keycloak check, while the reconciler is down, or while account sync is not live | The account was never disabled, so the new person gets the old account | Accepted |
| An XNAT site administrator edits a disabled account after a new Keycloak user took its username | The reuse guard passes | Accepted |
| A Keycloak username changed through the admin REST API (outside assumption 1) | The old account is disabled, and a new account is created for the new username without the old account's projects | Accepted |
| **Settings** | | |
| Account sync's switch on but account sync not live | Changes logged, not made | Handled |
| Account sync switched off | Accounts stay as they are | Handled |
| A site turns XNAT email on | Each create call and enable sends an email that cannot be set back | Accepted |
| A site turns XNAT's inactivity lockout back on | The lockout disables accounts, and account sync enables them again | Accepted |
