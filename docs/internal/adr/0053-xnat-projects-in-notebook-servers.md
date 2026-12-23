# ADR 0053: XNAT Projects in Notebook Servers

**Date:** 2026-12
**Status:** Proposed
**Decision Owner:** TAG Team

## Context

People who work with imaging in XNAT also work in Scout's notebook servers, and want their XNAT data there without copying it (#1020). XNAT already has a Jupyter launch: the XNAT JupyterHub plugin holds a hub token, starts a server on a JupyterHub from XNAT's UI, and mounts the one project, subject or session it was started from.

Scout's servers start differently. Users start them from the launchpad, through Scout's own JupyterHub, and expect every project they can read, not one per server. Giving XNAT a token for Scout's hub would let XNAT start and stop any user's server, and would tie the two services together in both directions. Research servers already sign in to XNAT as their user (ADR 0051).

## Decision

1. **The hub asks XNAT what to mount, as the user, when a research server starts.** With the token exchange from ADR 0051, a pre-spawn hook calls the plugin's `PUT /xapi/jupyterhub/users/{username}/mounts[/{servername}]`. The plugin answers only for the signed-in user, with the projects that user can read.
2. **XNAT never calls the hub.** It holds no hub token for this flow. The plugin's daily orphan cleanup asks a hub which servers are running, so sites that use this flow turn it off (`cleanupOrphanedSharedData`).
3. **Data is mounted read-only from a claim on XNAT's archive.** The hub mounts a PVC in the Jupyter namespace with the archive at its root (`jupyter_xnat_archive_claim`), one read-only `subPath` per project under `/data/projects`. The hook drops any mount whose source leaves the archive or whose target leaves `/data/projects`.
4. **Shared data goes through link folders.** A project with data shared into it gets a folder of links that the plugin makes under `jupyter-mounts/<user>/<server>/<project>` in the archive. `PUT` reuses an existing folder, so a repeated call never disturbs a running server. The hub deletes the folder before each start and after each stop, so changes to a user's access apply at their next start.
5. **XNAT problems never block a server.** With no XNAT account, a refused call, or XNAT down, the server starts without XNAT data and the hub logs a warning.

## Open questions

- **How the archive reaches notebook nodes.** The site makes the claim by hand today. Which storage sites supply for XNAT's archive, and whether Scout makes the notebook claim from it, is #1112.
- **Which servers get mounts when only some nodes can reach the archive.** `jupyter_xnat_archive_profiles` lists those profiles for now.

## Alternatives considered

- **XNAT's own launch flow.** XNAT would hold a token that can start and stop any user's server on Scout's hub, launches would start in XNAT rather than the launchpad, and each server would hold one project.
- **Mount the whole archive.** The archive's files all belong to XNAT's own user, so file permissions cannot keep one user out of another's projects. Every user would see every project.
- **The hub reads XNAT's permissions itself**, from XNAT's database or with an XNAT admin token. The hub would then hold a credential that can read every project, and would duplicate XNAT's permission rules.
- **Copy data into the user's home.** Slow for imaging, and it duplicates the archive.

## Consequences

- Access changes in XNAT reach a running server only after it restarts.
- Sites need the plugin release with the mounts endpoint.
- Each readable project is its own mount, so a user who can read very many projects gets that many mounts.
