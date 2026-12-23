# ADR 0026: XNAT Deployment Posture and Lifecycle

**Date**: 2026-06-10
**Status**: Proposed
**Decision Owner**: TAG Team

> **Note:** XNAT ships as an opt-in, single-node feature. One item remains an
> open follow-up, called out inline below: `enable_xnat: false` skips the play
> rather than actively tearing the workload down (§1).

> **Superseded in part:** §5's statement that `xnat-access` is provisioned but
> unenforced no longer holds. The openid plugin now requires the role at browser
> sign-in as well as for bearer tokens (#927); see the XNAT role README.

> **Amended:** §8 originally used the chart's bundled CloudNativePG cluster. XNAT
> now has a separate cluster that the role owns (#931).

> **Amended:** Section 5's edge gate no longer covers every request to XNAT. API
> requests whose only credential is a bearer token, and the public
> `/.well-known/oauth-protected-resource` document, reach XNAT without passing
> oauth2-proxy, and XNAT checks the token itself. The `security-headers-sameorigin`
> middleware moved to XNAT's namespace (#1034); see the XNAT role README.

> **Amended by [ADR 0051](0051-app-logins-follow-the-scout-sign-in.md):** §5's browser ingress moves to the namespace of
> a proxy, the guard (`app-login-guard`), which passes requests to XNAT. The middlewares and the bearer-token route stay
> the same.

> **Amended:** Section 1's account of `enable_xnat: false` no longer holds in two
> ways (#1103). First, Scout runs keycloak-config-cli in no-delete mode, so the
> next auth deploy does not delete the Keycloak clients `xnat` and
> `xnat_role_reconciler_svc`: both clients stay in Keycloak until an operator
> deletes them by hand, and deleting the `xnat` client is the step that orphans
> XNAT users. The realm import does remove the grant of the `xnat` client role
> `xnat-access` from the Keycloak groups `/scout-user` and `/scout-admin`, so
> Keycloak sign-in to an XNAT that still runs is refused. Second, the XNAT play no
> longer only skips: it removes the XNAT role reconciler (its Helm release and two
> Secrets) and, when XNAT answers, disables the reconciler's XNAT account
> `xnat-role-reconciler` (ADR 0044). XNAT itself still keeps running until removed
> by hand.

## Context

XNAT (the imaging informatics platform — repo
<https://github.com/nrgxnat/xnat>; formerly published as `xnatworks/xnat-web` on
Docker Hub, now published to GHCR — `ghcr.io/nrgxnat/xnat` for the monorepo lane
that supersedes `ghcr.io/nrgxnat/xnat-web`; Scout pulls GHCR only, see §10) is being
added to Scout as an **optional** service for
storing and working with DICOM imaging studies. It is deployed via Ansible on
top of the upstream Helm chart — published as an OCI artifact
(`oci://ghcr.io/nrgxnat/charts/xnat`) and pinned by chart version —
the same way Scout deploys its other services.

Adding XNAT raises a set of deployment decisions that are not obvious from the
chart alone: how the feature is gated, how a first boot is made non-interactive
and reproducible, how it integrates with Scout's existing Keycloak/oauth2-proxy
authentication, how it is sized, and how it stores data. This ADR records those
decisions. Plugin delivery — a large enough topic on its own — is covered
separately in ADR 0027.

XNAT is a stateful Java/Hibernate application backed by PostgreSQL. Out of the
box its first run launches an interactive setup wizard and seeds a default
`admin:admin` account. Neither is acceptable for an automated, multi-tenant
platform deployment, which shapes several of the decisions below.

## Decision

Deploy XNAT as an **opt-in feature** behind a single `enable_xnat` flag,
configured non-interactively via a templated first-boot preferences file,
fronted by Scout's standard oauth2-proxy edge gate plus an application-level
OIDC client, and sized for a **single-node deployment** with dynamically
provisioned storage following existing Scout conventions.

### 1. Opt-in behind a single feature flag

`enable_xnat` (default `false`) is the single control point for the feature.
When it is `false`:

- the XNAT playbook ends before the role runs, so no namespace, workload, or
  configuration is created; and
- the Keycloak realm template omits the `xnat` client **and** the `xnat-access`
  role.

When it is `true`, both the deployment and its Keycloak wiring are created
together. There is exactly one switch; there is no half-on state.

**XNAT-related secrets are required only when the feature is enabled.**
`keycloak_xnat_client_secret` and `xnat_postgres_password` are referenced only
inside `enable_xnat`-guarded blocks (the realm template's `xnat` client block
and the XNAT role's deploy-time asserts), so an operator who never enables XNAT
never has to set them.

#### Disabling XNAT is a destructive operation (accepted)

Flipping `enable_xnat` from `true` to `false` deletes the `xnat` Keycloak client
on the next auth deploy (keycloak-config-cli reconciles the realm to match the
template). This **orphans any XNAT users provisioned through that client**. We
accept this consequence: XNAT is an optional feature, and turning it off is a
deliberate teardown action, not a routine toggle.

As shipped, `enable_xnat: false` *skips* the play — an already-deployed XNAT
keeps running until manually removed. Active teardown is a deliberate
follow-up: `enable_xnat: false` would tear down the XNAT workload (deployment /
service) while **preserving the namespace and its PVCs** so imaging data and
its backing PVs survive. (Deleting the namespace would take the PVCs — and the
orphaned PVs — with it, which is what we want to avoid.) Until that lands,
removing the workload is a manual step.

### 2. Non-interactive first boot via `prefs-init.ini`

XNAT's interactive setup wizard is bypassed by mounting a templated
`prefs-init.ini` (from the Ansible-created `xnat-prefs-init` Secret) at
`/data/xnat/home/config/prefs-init.ini`. It carries `initialized=true` plus the
site URL, admin email, the admin account password (§4), enabled auth providers,
and notification/SMTP settings, so a fresh deployment comes up fully configured
with no human at the console.

`prefs-init.ini` is a **first-boot seed**: once a preference exists in the
database, the value in `prefs-init.ini` is ignored on subsequent boots.
Day-2 changes are therefore made through the admin UI or REST API, not by
editing this file.

> **Future improvement (not v1):** XNAT also supports `prefs-override.ini` in
> the same `config/` directory, which *re-applies on every restart* regardless
> of whether the preference already exists. Promoting values we never want to
> drift (e.g. `siteUrl`, enabled providers) into an override file would make
> them enforced-on-boot. Integrating that into the role is more involved; it is
> noted here as a candidate enhancement, not part of the initial deployment.

### 3. SSO-only login surface

The site is seeded with `enabledProviders=['keycloak']`, dropping the built-in
`localdb` provider from the login page so users see only the "Sign in with
Scout" button. Provider *discovery* (the openid-auth plugin standing up the
`/openid-login` endpoint) and provider *visibility* (what the login page
offers) are independent in XNAT; this setting controls the latter.

> **Future direction:** replacing the single SSO button with an automatic
> redirect to Keycloak (skipping the XNAT login page entirely) is a candidate
> enhancement, not part of this deployment.

### 4. No default-credentialed admin account

XNAT seeds a default `admin:admin` account on first boot. Leaving that account
in place on any deployed XNAT is unacceptable, so the first-boot `prefs-init.ini`
also carries a `[system] defaultAdminPassword`, sourced from the required
`xnat_admin_password` inventory variable, which sets the `admin` account's
password during the same first-boot seed that skips the setup wizard. The
default `admin:admin` credentials therefore never survive a fresh deployment.

`xnat_admin_password` is **required when `enable_xnat` is true** — the role
asserts it is set (alongside `keycloak_xnat_client_secret` and
`xnat_postgres_password`) and fails the deploy if it is empty, so an XNAT can
never come up on the default password. It must be a strong, vault-encrypted
secret, and like every other first-boot preference it seeds a virgin instance
only: rotate it afterward through the admin UI, not by editing this file.

This replaces the earlier plan of a post-deploy job that logged in as
`admin:admin` and re-credentialed the account over the REST API — the
`defaultAdminPassword` seed does the same thing in-band at first boot, with no
extra workload and no window during which the default password is live.

### 5. Authentication: standard Scout edge gate + app-level OIDC client

XNAT follows the **standard Scout authentication pattern** (per ADR 0003 and
ADR 0012). Its Traefik ingress applies, in order:

- `oauth2-proxy-error` and `oauth2-proxy-auth` middlewares — the oauth2-proxy
  `ForwardAuth` approval gate that requires the user to be an approved
  `scout-user` before any request reaches XNAT; and
- the `security-headers-sameorigin` middleware — a cluster-level variant of the
  Scout-wide `security-headers` middleware (ADR 0012) that relaxes only the
  framing directives (`frame-ancestors 'self'` / `X-Frame-Options: SAMEORIGIN`
  instead of `'none'`/`DENY`). XNAT's own UI and plugin dashboards (e.g. iframe
  panels) frame same-origin pages, which the global headers would block; and
  because stacked CSP middlewares only *tighten* (browsers enforce the
  intersection), an additive middleware can't relax framing — the ingress has
  to reference a replacement variant instead of the global one.

Behind that gate, the `xnat-openid-auth-plugin` runs its own OIDC
authorization-code flow against a confidential `xnat` Keycloak client (client
secret, `/openid-login` redirect URI, PKCE S256, a groups mapper, and the
`xnat-access` client role mapped to the `scout-user` group). Structurally this
resembles the two-layer shape Scout uses for Grafana, Superset, and JupyterHub
— but with one important difference: **the edge gate is the only enforced
authorization layer for XNAT.** The off-the-shelf openid plugin (1.5.0) has no
role/claim-restriction property (only email-domain filtering), so it cannot
consume the `xnat-access` role, and with `forceUserCreate` any user who passes
oauth2-proxy gets an XNAT account auto-created on first login. Grafana and
Superset, by contrast, actually evaluate their client roles. `xnat-access`
is therefore provisioned but **unenforced** — kept for a future plugin-side
role check (a candidate upstream contribution); removing a user from it does
NOT revoke XNAT access today. `/openid-login` is an application callback
behind the gate, not a public path.

### 6. Single-node deployment posture

XNAT is deployed for a single-node target:

- `replicaCount: 1`,
- `redis.enabled: false` (no distributed cache), and
- `activemq.broker.enabled: false` (no distributed messaging).

These distributed subsystems are unnecessary for a single replica and are left
off to reduce moving parts. **This posture must be revisited before any HA /
multi-node deployment**, which would require multiple replicas, shared
ReadWriteMany storage, an external Redis and ActiveMQ, and re-tuned probes.

### 7. Storage: dynamically provisioned PVCs via `xnat_storage_class`

All XNAT volumes and the PostgreSQL cluster use dynamically provisioned PVCs
whose storage class comes from the `xnat_storage_class` inventory variable
(default empty; `xnat_postgres_storage_class` can move the database elsewhere). When empty, the chart omits the `storageClass` field and the
cluster's default class is used — which on Scout's K3s is `local-path`. This
matches the existing Scout convention (`minio_storage_class`,
`postgres_storage_class`, `jupyterhub_storage_class` all default to empty; see
ADR 0004).

A `local-path`-style storage class implies XNAT pods are effectively pinned to
the node where their PVs were first provisioned. This is accepted for the
single-node posture above and is part of what must be reconsidered for HA.

### 8. PostgreSQL: a separate CloudNativePG cluster owned by the role

XNAT's database is a CloudNativePG cluster the role creates itself
(`xnat-postgres`, outside the Helm release), and the chart's bundled cluster is
off (`cnpg.cluster.enabled: false`). The chart documents its bundled database as
for development and testing only. Owning the cluster lets Scout size it, run it
on Scout's pinned Postgres image (XNAT 1.10 is validated on PostgreSQL 16–18; the
chart defaults to 15), and keep a Helm uninstall from deleting it.

It is a separate cluster rather than a database on Scout's shared one. Postgres
can cap XNAT's connections per role, but not its share of memory, CPU or disk
I/O, and a shared cluster would tie XNAT to Scout's Postgres version and
restarts. XNAT's sizing needs are also unknown until it runs with real data, so
it is sized and watched on its own. Keeping it in the `xnat` namespace also
keeps all XNAT state together.

Moving an XNAT that used the bundled database onto this cluster means wiping
it; at the time every Scout XNAT was a development or test install.

### 9. Outbound mail via Scout's shared relay

XNAT's notification mail is pointed at Scout's shared relay (MailHog in
development, the organization relay in production) via the `[notifications]`
block in `prefs-init.ini`, rather than running a per-XNAT mail server. This
reuses existing Scout mail infrastructure instead of standing up another SMTP
path. The chart's bundled Postfix subchart is left disabled
(`mail.enabled: false`), so no per-XNAT mail server runs.

### 10. Image source: GHCR only, non-root

Scout pulls the XNAT image from GHCR only — `ghcr.io/nrgxnat/xnat`
(`xnat_image_repository`), the monorepo publishing lane that supersedes
`ghcr.io/nrgxnat/xnat-web`. The legacy Docker Hub `xnatworks/xnat-web` images are
**not** used.

The reason is more than registry hygiene: the Docker Hub images are built
`USER 0` and bake `/data/xnat/home` root-owned, whereas the GHCR images are built
`USER 1000:1000` with that tree chowned to `1000:1000` and group-writable
(`chmod -R g=u`), matching the chart's hardened `runAsUser: 1000` /
`fsGroup: 1000` default. Against a root-USER image, the chart's `home-init` could
not write the rendered `xnat-conf.properties` into the image's own config
directory, so XNAT silently fell back to the image's baked default — which points
at a database host that does not exist in the release namespace. Tomcat still
bound `:8080`, so the pod passed its probes and served 404 with a dead webapp
context. A `capabilities: add: ['DAC_OVERRIDE']` workaround was tried and removed:
`capabilities.add` is inert for a non-root uid (Kubernetes populates only the
bounding set; effective caps for a non-root process require ambient caps, which
Kubernetes does not expose). The chart-side half of this was fixed separately by
having `home-init` write into the mounted `xnat-home` volume — which it creates as
the runtime uid — instead of the image's directory, and by running under `set -e`
so a failed config write fails the pod instead of booting a misconfigured XNAT.

Consequence for pinning: `xnat_image_tag` must override the chart's `image.tag`,
because the chart's `appVersion` (1.9.3.7) is a 1.9 image while Scout's plugin set
is built against 1.10. The current pin, `1.10.1-SNAPSHOT`, is the only 1.10 tag
published to GHCR; it is a temporary pre-release pin that Renovate cannot monitor
and should be repointed at a 1.10 release tag once one exists.

## Consequences

### Positive

- One flag (`enable_xnat`) cleanly turns the entire feature — workload and auth
  wiring — on or off, and XNAT secrets are only needed when it is on.
- First boot is non-interactive and reproducible from inventory; no manual
  setup-wizard step, and no deployment ever ships with the default `admin:admin`
  credentials.
- XNAT inherits Scout's existing approval gate, security headers, storage
  convention, and database operator, so it behaves like the rest of the
  platform and reuses existing infrastructure.

### Negative / Accepted trade-offs

- Disabling XNAT is destructive to its Keycloak client and orphans provisioned
  users (accepted).
- The single-node posture (single replica, no Redis/ActiveMQ, node-pinned
  storage) is not HA and must be re-architected before a multi-node deployment.
- Day-2 preference changes bypass `prefs-init.ini` and must go through the UI or
  API until/unless `prefs-override.ini` is adopted.

### Operational

- **Admin credentials**: `xnat_admin_password` is required and seeds the `admin`
  account at first boot (§4), so the default `admin:admin` never survives a fresh
  deployment. Set it to a strong, vault-encrypted value and rotate it through the
  admin UI thereafter.
- **First-boot timing**: XNAT's first boot runs Hibernate schema DDL and can
  take several minutes; the deployment waits accordingly (probe/timeout tuning
  is an implementation detail, not a decision recorded here).
- **Mail**: the chart's bundled Postfix subchart is disabled
  (`mail.enabled: false`); XNAT routes notification mail through Scout's shared
  relay.

## Related

- **ADR 0003**: OAuth2 Proxy as Authentication Middleware — the edge approval
  gate XNAT sits behind.
- **ADR 0004**: Storage Provisioning Approach — the dynamic-provisioning /
  storage-class convention XNAT follows.
- **ADR 0011**: Deployment Portability via Layered Architecture — feature flags
  and the service-mode variable pattern.
- **ADR 0012**: Security Scan Response and Hardening — the global
  security-headers middleware applied to XNAT's ingress.
- **ADR 0025**: In-App User Administration — the Scout user-approval model that
  produces the `scout-user` membership XNAT's edge gate checks.
- **ADR 0027**: XNAT Plugin Delivery — how the openid-auth and other plugins are
  installed.
