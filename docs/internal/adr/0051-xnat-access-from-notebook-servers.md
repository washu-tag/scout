# ADR 0051: XNAT Access from Notebook Servers

**Date:** 2026-12
**Status:** Proposed
**Decision Owner:** TAG Team

## Context

People who work with imaging in XNAT also work in Scout's notebook servers, and want to reach XNAT from them with xnatpy and other XNAT clients (#1020). Released xnatpy signs in with a username and password or an XNAT alias token, not a Keycloak token.

XNAT's public address sits behind oauth2-proxy, which lets through only browser sessions and bearer tokens. Notebook servers also read the lake, and a server's data zone decides which tables its queries read.

## Decision

1. **Servers pick a data zone.** With XNAT enabled, the spawn page offers Research and Clinical (`jupyter_zones`). The pick sets `SCOUT_ZONE` and labels the server's pod with its zone. Servers without the choice read the clinical zone.
2. **Research servers get an XNAT alias token for their user.** A pre-spawn hook exchanges the user's Keycloak token for one addressed to XNAT (standard token exchange on the `jupyterhub` client, scope `xnat-audience`), gets an alias token from the XNAT JupyterHub plugin's `POST /xapi/jupyterhub/users/{username}/tokens/xnat`, and sets `XNAT_USER` and `XNAT_PASS`, which XNAT clients take as a username and password. The token expires a few minutes after the server's Server lifetime, capped at XNAT's site-wide alias token timeout. With an older plugin, the hook falls back to XNAT's own `/data/services/tokens/issue` and the site's timeout.
3. **The token is revoked when the server stops.** The hook saves the alias in the server's `user_options`, and the post-stop hook revokes it with `/data/services/tokens/invalidate/{alias}`. The alias alone cannot sign in.
4. **`XNAT_HOST` is XNAT's in-cluster address**, because oauth2-proxy at the public one turns away alias tokens.
5. **Only research servers reach XNAT.** Clinical servers get no token and no `XNAT_HOST`, and a NetworkPolicy lets only pods labeled with the research zone reach XNAT, since a user can make their own alias token in XNAT's web UI.
6. **XNAT problems never block a server.** With no XNAT account, a refused exchange, or XNAT down, the server starts without a token and the hub logs a warning.

## Alternatives considered

- **A Keycloak token for XNAT clients in the notebook.** XNAT takes it, but it expires in minutes, and xnatpy would need changes to send and refresh it. We should consider moving to it in the future.
- **Let alias tokens through oauth2-proxy at the public address.** It would open password-style sign-in to XNAT from outside the cluster.

## Consequences

- A user without an XNAT account gets no token until the account exists (ADR 0049 creates accounts for approved users).
- The revoke at stop needs the user's Keycloak session, so it misses when the session has ended. The token then expires on its own shortly after the server's stop time.
- XNAT's site-wide alias token timeout (2 days by default) should be at least the longest server lifetime, or tokens end before their servers do.
