# XNAT role reconciler: how it works

This page gives a high-level overview of the XNAT role reconciler, a Scout service. The
full design, with every edge case and the alternatives that were rejected, is in
ADR 0044 (`docs/internal/adr/0044-xnat-role-reconciler.md`).

## The problem

XNAT, the imaging platform in Scout, has *XNAT site roles*: roles that apply across the
whole XNAT server, such as `Administrator`. Today an XNAT administrator grants XNAT site
roles by hand, so the XNAT site roles drift from Scout's user groups in Keycloak (Scout's
sign-in service), and nothing removes an XNAT site role when a user leaves a group.

The *reconciler* (the Scout service `xnat-role-reconciler`) grants and removes XNAT site
roles so that XNAT matches Keycloak groups. Example: every member of the Keycloak group
`/scout-admin` holds the XNAT site role `Administrator`, and a user who leaves
`/scout-admin` loses `Administrator` within about a minute.

## Terms

| Term | Meaning |
|---|---|
| *Mapping* | One top-level Keycloak group paired with one XNAT site role, for example `/scout-admin` → `Administrator`. The operator (the person who deploys Scout) lists the mappings in the Ansible variable `xnat_role_reconciler_mappings`. Each XNAT site role can appear in one mapping only. |
| *Approved Scout user* | A Keycloak user who is a direct member of the Keycloak group `/scout-user` or `/scout-admin`. *Offboarding* a user in Scout's launchpad removes the user from both groups. |
| *Counted member* | A Keycloak user who is enabled, a direct member of the mapping's Keycloak group (a member of a subgroup does not count), and an approved Scout user. |
| *Login* | An XNAT account's username. |
| *Keycloak auth link* | A row in XNAT's table `xhbm_xdat_user_auth` that ties an XNAT account to a Keycloak user. XNAT's openid plugin (the XNAT plugin that signs users in through Keycloak) writes the row at a user's first XNAT sign-in. The row's field `auth_user` names the Keycloak user. |
| *Owner* | The Keycloak user that an XNAT account's Keycloak auth link names. |
| *Managed account* | An XNAT account with a Keycloak auth link that is not a protected account. The reconciler changes only managed accounts. |
| *Protected account* | One of the XNAT accounts that the reconciler never changes: `admin`, the reconciler's own XNAT account, and the accounts named in the XNAT site settings `primaryAdminUsername` and `receivedFileUser`. |
| *Local account* | An XNAT account without a Keycloak auth link. The reconciler never changes a local account. |
| *In-memory copy* | The reconciler's record of XNAT, kept in memory only: the owner of every XNAT account. The reconciler rebuilds the in-memory copy from XNAT after every restart. |
| *Pending user* | A counted member who owns no XNAT account in the in-memory copy, usually because the user has never signed in to XNAT. |
| *Change* | One grant or one removal of an XNAT site role on one XNAT account, sent by the reconciler. A change is *due* while XNAT does not match Keycloak for that account. |

## The pieces

```mermaid
flowchart LR
    KC[(Keycloak<br/>groups and users)]
    REC[Reconciler<br/>one pod in namespace xnat]
    XNAT[(XNAT<br/>accounts, Keycloak auth links,<br/>XNAT site roles)]
    MON[Prometheus, Loki, Grafana<br/>metrics, logs, alerts]
    KC -- "who should hold each XNAT site role<br/>(read every 60 s)" --> REC
    XNAT -- "who holds each XNAT site role,<br/>who owns each account" --> REC
    REC -- "grant or remove<br/>one XNAT site role" --> XNAT
    REC -- "metrics and log lines" --> MON
```

- The reconciler only **reads** Keycloak, through Keycloak's Admin REST API with its own
  Keycloak client `xnat_role_reconciler_svc`. Keycloak decides who should hold each
  mapped XNAT site role.
- The reconciler **reads and writes** XNAT through XNAT's REST API with its own XNAT
  account `xnat-role-reconciler`, one request at a time and 100 milliseconds apart, so
  the reconciler never sends XNAT a burst of requests.
- The reconciler writes each change to its pod log, which Loki collects, and publishes
  metrics that Prometheus collects. Grafana shows the reconciler's dashboard and sends
  its alerts.

## The loop: every 60 seconds

```mermaid
flowchart TD
    A[Keycloak check:<br/>read the counted members<br/>of every mapping] --> B[Holder read:<br/>ask XNAT which accounts hold<br/>each mapped XNAT site role]
    B --> C[Compare, per mapping:<br/>owners who should hold the role<br/>vs accounts that hold the role]
    C --> D{Any change due?}
    D -- no --> Z[Wait for the next<br/>Keycloak check]
    D -- yes --> E[Removals first,<br/>then grants,<br/>one account at a time]
    E --> F[Live read: read the account<br/>from XNAT and its owner<br/>from Keycloak again]
    F -- "change still due" --> G[Send the change to XNAT,<br/>read the account again to confirm,<br/>write a log line]
    F -- "no longer due" --> H[Skip the change]
    G --> Z
    H --> Z
```

1. **Keycloak check.** The reconciler reads from Keycloak the members of each mapped
   Keycloak group, and of `/scout-user` and `/scout-admin`, and works out the counted
   members of each mapping.
2. **Holder read.** For each mapping, the reconciler asks XNAT which accounts hold the
   mapping's XNAT site role (`GET /xapi/users/roles/{role}`, one request per mapping).
   An XNAT site role granted or removed by hand in XNAT therefore appears in the
   comparison (step 3) within a minute. The comparison runs right after the holder read;
   a holder that the in-memory copy does not know yet gets its Keycloak auth links read
   after the comparison, and its changes are worked out right after that read. A holder
   recorded as a local account gets its auth links read again 15 minutes after the last
   read, when no other work is due; protected accounts are not read again.
3. **Compare.** Using the in-memory copy to find each account's owner, the reconciler
   lists the changes due for each mapping:
   - **removal:** a managed account holds the XNAT site role, but the account's owner is
     not a counted member;
   - **grant:** a managed account lacks the XNAT site role, but the account's owner is a
     counted member.
4. **Live read, then change.** Before each change the reconciler reads that account's
   XNAT site roles and Keycloak auth links again from XNAT, and the account's owner
   again from Keycloak, and sends the change only if the change is still due. Removals
   go before grants across all mappings, because losing access must not wait behind
   gaining access. After the change the reconciler reads the account again to confirm.
5. **Retries.** A change that did not finish is still due at the next Keycloak check,
   so the reconciler tries the change again then; no separate retry timer exists.

The Keycloak check runs every 60 seconds even while a long list of changes is being
sent: the reconciler starts the next Keycloak check between two changes, so the list
of changes due is always computed from fresh Keycloak data.

## Less frequent work

| When | What the reconciler does | Why |
|---|---|---|
| **Start-up** (every pod start, including upgrades) | Reads the Keycloak auth links of every XNAT account into the in-memory copy, about 17 minutes for 10,000 accounts, measured on a test environment (the *start-up fill*). The Keycloak check and the holder read run during the start-up fill. The holders of mapped XNAT site roles are read first. | Removals can start within minutes. A grant to an account not read yet waits for the start-up fill to finish. |
| **While a pending user exists** (the *pending-user read*) | Reads XNAT's list of logins (`GET /xapi/users`) and the Keycloak auth links of each XNAT account that the in-memory copy does not know. Runs at once when a user becomes pending, unless a pending-user read ran less than 15 minutes ago; then 15 minutes after that read. | A pending user's first XNAT sign-in creates an XNAT account, and the reconciler then grants the mapping's XNAT site role to that account. |
| **Once a day** (the *daily refresh*) | Reads the Keycloak auth links of every XNAT account again, while the loop keeps running. | Finds a Keycloak auth link added or changed by hand in XNAT. |

## A user's journey

| Event | What the reconciler does | Time |
|---|---|---|
| A user whose XNAT account the in-memory copy knows joins `/scout-admin` | Grants `Administrator` | 7–38 s, median 32 s (measured, 5 samples) |
| A user leaves `/scout-admin`, is offboarded, or is disabled or deleted in Keycloak | Removes `Administrator` | 5–54 s, median 27 s (measured, 10 samples) |
| A user who signed in to XNAT after the last start-up fill or daily refresh joins `/scout-admin` | The user is pending until the next pending-user read, then gets `Administrator` | at most 15 min |
| A new member of `/scout-admin` signs in to XNAT for the first time | Grants `Administrator` at the next pending-user read | at most 15 min (measured: 14 min for a sign-in just after a pending-user read) |
| An XNAT administrator grants or removes a mapped XNAT site role by hand on a managed account | Reverses the hand-made grant or removal at the next holder read | 13–57 s, median 24–40 s (measured, 10 samples) |
| An XNAT administrator grants a mapped XNAT site role to a local account | Nothing: the reconciler never changes a local account; the dashboard lists such accounts | — |
| 10,000 users added to 10 mapped groups at once | Sends 10,000 grants, one at a time | first grant about 8 s after the import; all 10,000 in about 69 min (0.41 s per grant, measured) |
| The same 10,000 users deleted from Keycloak at once | Sends 10,000 removals, one at a time | first removal 15 s after the deletion; all 10,000 in about 67 min (0.40 s per removal, measured) |

The measured times come from a local test environment with the reconciler's real
intervals. The time of a Keycloak change depends on where in the 60-second cycle the
change happens, so any time from a few seconds to about 60 seconds is normal.

## When something goes wrong

| Problem | What the reconciler does | Alert |
|---|---|---|
| XNAT or Keycloak is unreachable | Sends no change and tries again after a delay that starts at 60 seconds and grows to at most 10 minutes. | after 10 minutes unreachable |
| A mapped Keycloak group was deleted or cannot be read | Skips that mapping: no grants, and no removals except from accounts whose owner was disabled or deleted in Keycloak or is not an approved Scout user. The other mappings keep running. The mapping resumes by itself once the problem is gone. | after 5 minutes skipped |
| XNAT does not define the mapped XNAT site role (a typo, or a plugin that is not installed) | Skips that mapping and changes nothing for it. The reconciler reads XNAT's list of defined roles at start-up and at each daily refresh. | after 5 minutes skipped |
| XNAT or Keycloak refuses the reconciler's credentials | After one refusal by XNAT, sends XNAT no request until the password file changes, the pod restarts, or 6 hours pass (then one sign-in), so that XNAT does not lock the reconciler's XNAT account. `make install-xnat` repairs the account and restarts the reconciler. | after 1 minute (critical) |
| A removal stays due | Tries again at every Keycloak check. | after 15 minutes due |
| The mapping list is invalid | Changes nothing for any mapping, and the pod's readiness check (`/readyz`) fails. | after 5 minutes (A1: no completed Keycloak check) |

## Safety rules

- The reconciler never changes a local account or a protected account.
- Every change passes the live read first.
- Removals go before grants.
- Every change is written to the pod log with the XNAT account, the XNAT site role and
  the reason.
- *Dry-run* (the Ansible variable `xnat_role_reconciler_dry_run`, default false) makes
  the reconciler log the changes it would send without sending them. When the reconciler
  is added to a Scout installation whose XNAT already has XNAT site roles granted by
  hand, the operator turns dry-run on first, reviews the planned removals on the
  dashboard and in the log, then turns dry-run off.

## Where to look

- Design and edge cases: ADR 0044 (`docs/internal/adr/0044-xnat-role-reconciler.md`).
- Detailed design review: `docs/internal/xnat-role-sync-reconciler-review.md`.
- Operations and alert runbook: `ansible/roles/xnat_role_reconciler/README.md`.
- Code: `xnat-role-reconciler/` (Python service) and `helm/xnat-role-reconciler/` (Helm
  chart).
