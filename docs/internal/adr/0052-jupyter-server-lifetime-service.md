# ADR 0052: Code Server Lifetime as a Separate Service

**Date:** 2026-12
**Status:** Proposed
**Decision Owner:** TAG Team

## Context

A Code server (a user's JupyterHub single-user server) runs until JupyterHub's idle culler stops it, or until it reaches the culler's maximum age (`jupyter_cull_max_age`, two days by default). Users can't see when that will happen, and the maximum age is the same for everyone. Users have asked to choose how long a server runs, to see in the launchpad when it will stop, and to be warned before it stops so they can save their work.

Three things are involved: JupyterHub, which starts and stops servers; the launchpad, which shows the Code tile and the rail on every Scout page (ADR 0042) and has the bell for notices (ADR 0043); and something that acts when a server's time is up. Requirements:

1. The user picks a stop time when starting a server, in one place.
2. The server is stopped at that time whether or not anyone has a Scout page open, and the user is warned before and told after.
3. The launchpad shows the state of the user's own server and the time it stops, and can stop it.
4. Nothing a user does from the launchpad can read or stop another user's server.
5. The idle culler stays, for servers started before this existed and as a backstop.

## Decision

### The hub owns starting

There is one Start, and it opens the hub's spawn page. The spawn page has a Server lifetime field, a profile option offered with every profile (8 hours, 1 day or 2 days by default, set per site or per profile). The pick reaches the hub as the server's `user_options.stop_after`, which JupyterHub keeps with the server. The stop time is the server's start time plus that duration. The launchpad has no start dialog and never sets or changes a stop time.

### A separate service enforces it

A small service, `jupyter-server-lifetime`, runs beside the hub in the Jupyter namespace. It is registered with the hub as a JupyterHub service whose role holds only `list:users`, `read:servers` and `delete:servers`. Every minute it lists the active servers, named servers included, and for each one with a stop time:

- an hour before, and again fifteen minutes before, it sends the user a bell notice;
- at the stop time it stops the server through the hub's API and sends a notice that the server stopped.

A server without `stop_after` is left to the idle culler. The service keeps no state of its own. It remembers in memory which notices it has sent for the servers it still sees, and gives each notice an idempotency key derived from the server's start, so a restart does not send a notice twice. One server's notices share a collapse key, so each replaces the one before in the bell.

Notices go through the launchpad's notices API (ADR 0043) as the service's own Keycloak client. The service's chart ships that client as a realm fragment with `sendNotifications` (ADR 0037) and a sender registration whose links open on the hub's subdomain. With the launchpad's notices off, the service stops servers without notices.

### The launchpad asks with the user's own token

The service has a small HTTP API: the caller's own default server (state, start and stop time, and what the spawn page recorded about it), and stopping that server. The launchpad's server-side routes call it with an access token minted for the signed-in user from the launchpad session. The service checks the token's signature against the realm's keys, its expiry, its issuer, and that its audience includes `jupyter-server-lifetime`, then takes the user from `preferred_username`, the claim the hub also names users by. A caller can only ever read or stop the server of the user the token names. The launchpad shows status and links (VS Code, JupyterLab, Terminal) and holds no hub credential.

The audience comes from an audience mapper on the launchpad's Keycloak client in the base realm. ADR 0037 keeps fragments and the base realm disjoint, so a fragment can't add a mapper to the launchpad's client. The mapper is gated by the realm chart's `enableJupyterServerLifetime`, the same setting that deploys the service.

## Consequences

- Turning the service on takes the realm (`make install-auth`) as well as `make install-jupyter`, so that the launchpad's tokens carry the audience.
- Every launchpad access token is also accepted by the Jupyter server lifetime service, so a leaked one could also read or stop that user's own server until it expires.
- The service holds a hub token that can stop any user's server. Its NetworkPolicy lets only the launchpad's pods reach it, and lets it reach only DNS, Keycloak, the hub and the launchpad.
- A notice reaches the bell only while the launchpad's notices are on, and a warning missed while the service was down for its whole window (ten minutes) is not sent late, because its text names a fixed time. The server is still stopped on time.
- The stop time is fixed when the server starts. Letting a user extend it needs somewhere to store the new time, which this service would own.
- The idle culler still stops idle servers earlier, and its maximum age must stay at least the longest Server lifetime choice.

## Alternatives considered

- **The launchpad as a JupyterHub service.** The launchpad would read and stop servers through the hub's API directly, with no new deployment. It couples the launchpad to the hub's API and deployment, and the launchpad would hold a hub token able to stop anyone's server, in a process that serves every Scout page. The launchpad's own sign-in would be the only thing keeping one user from another's server.
- **Enforcement in the hub.** A hub-side timer (a `pre_spawn_hook` or a hub extension) could stop servers, but it would run inside the hub process, add code to the hub image, and still need a way to send notices and to answer the launchpad.
- **The idle culler's maximum age per user.** The culler has one maximum age for everyone and sends no warning.

## Related

- **ADR 0037**: the service's notice client is a realm fragment; the launchpad's audience mapper is a base realm change because fragments can't edit base realm clients.
- **ADR 0042**: the launchpad rail and shell where the Code tile shows the server's state.
- **ADR 0043**: the notices API and sender registration the service uses.
- **ADR 0044**: the closest precedent for a small Scout service with its own image, chart and Ansible role.
