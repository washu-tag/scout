# Scout Authentication & Authorization

This document provides technical details about Scout's authentication and authorization system.

## Table of Contents

- [Architecture Overview](#architecture-overview)
  - [Authentication Flow](#authentication-flow)
  - [Subdomain Routing](#subdomain-routing)
  - [Middleware Stack](#middleware-stack)
  - [App Logins](#app-logins)
- [Components](#components)
  - [Keycloak](#keycloak)
  - [OAuth2 Proxy](#oauth2-proxy)
- [Service Integrations](#service-integrations)
- [Roles & Permissions](#roles--permissions)
  - [Groups](#groups)
  - [User Approval Workflow](#user-approval-workflow)
- [Configuration](#configuration)
  - [Required Inventory Variables](#required-inventory-variables)
  - [Optional Configuration](#optional-configuration)
  - [Post-Deployment Configuration](#post-deployment-configuration)
- [Testing](#testing)
  - [Curl Tests](#curl-tests)
  - [Playwright Browser Tests](#playwright-browser-tests)

## Architecture Overview

Scout's authentication system uses a multi-layered approach combining Keycloak (identity provider), OAuth2 Proxy (authentication middleware), and service-specific OAuth/OIDC integrations.

![Scout Auth Architecture](scout_auth_diagram.png)

### Authentication Flow

**First-time authentication:**

1. **User Access**: User requests a Scout service through Traefik ingress
2. **OAuth2 Proxy Check**: Traefik middleware redirects unauthenticated requests to OAuth2 Proxy
3. **Keycloak Authentication**: OAuth2 Proxy redirects to Keycloak for login
4. **Identity Provider**: Keycloak authenticates against configured institutional identity provider
5. **User Registration Check**: OAuth2 Proxy verifies user has the `oauth2-proxy-user` role (inherited from `scout-user` group)
6. **Service Access**: OAuth2 Proxy forwards the request to the target service
7. **Service Authentication**: Service validates user identity and roles with Keycloak OAuth/OIDC

**Subsequent requests:**

For authenticated users in the `scout-user` group, OAuth2 Proxy validates its session cookie and forwards the request. Each service then validates its own session cookie/token internally without needing to re-authenticate with Keycloak.

### Subdomain Routing

Scout services are accessed via subdomains. Each ingress is configured in Traefik and protected by OAuth2 Proxy middleware:

| Subdomain | Service | Protected by OAuth2 Proxy |
|-----------|---------|----------------------------|
| `{server_hostname}` | Launchpad | Yes |
| `superset.{server_hostname}` | Superset analytics | Yes |
| `jupyter.{server_hostname}` | JupyterHub notebooks | Yes |
| `grafana.{server_hostname}` | Grafana monitoring | Yes |
| `temporal.{server_hostname}` | Temporal workflow UI | Yes |
| `minio.{server_hostname}` | MinIO console | Yes |
| `chat.{server_hostname}` | Open WebUI (optional) | Yes |
| `auth.{server_hostname}` | OAuth2 Proxy | No* |
| `keycloak.{server_hostname}` | Keycloak admin console | No* |
| `*.{server_hostname}` | Catch-all | Yes (Redirect to Launchpad) |

*OAuth2 Proxy and Keycloak endpoints must remain publicly accessible for authentication and OAuth/OIDC flows.

### Middleware Stack

Traefik middlewares enforce authentication:
1. **oauth2-proxy-auth**: Forwards auth requests to OAuth2 Proxy for validation
2. **oauth2-proxy-error**: Redirects 401 errors to OAuth2 Proxy sign-in

Applied to services via ingress annotations:
```yaml
traefik.ingress.kubernetes.io/router.middlewares: >
  kube-system-oauth2-proxy-error@kubernetescrd,
  kube-system-oauth2-proxy-auth@kubernetescrd
```

Add this middleware stack to any new service ingress to enable authentication with OAuth2 Proxy.

`oauth2-proxy-error` rewrites every 401 on the route, including the service's own, and serving that sign-in page deletes the user's oauth2-proxy session, logging them out of all of Scout. If a service's frontend handles its own 401s, put those API paths on a separate Ingress with `oauth2-proxy-auth` only:

- MinIO console: `/api/` (the UI reads the JSON 401 to detect a lapsed login)
- Grafana: `/api/`, `/apis/`; Superset: `/api/`, `/superset/explore_json/`, `/datasource/`, `/tabstateview/`, `/tableschemaview/`; Temporal: `/api/`, `/auth/refresh` (an app page that is still open after its app login ended keeps sending requests, which must not end the Scout sign-in)
- Open WebUI: `/api/`, `/ollama/`, `/openai/`, `/cache/` (the UI re-runs the OAuth login when its JWT is rejected)

### App Logins

Each app keeps a login of its own in the browser, which can outlive the Scout sign-in (OAuth2 Proxy and Keycloak). The launchpad clears the app logins after its own sign-in when the browser's user has changed, and before it opens a host that it has not cleared for the user (ADR 0051). It does not clear before the sign-in, at Sign out, or when the same user signs in again. A failed clear ends the Scout sign-in, and the page names the hosts; when the launchpad could not tell what to clear, or could not clear a host that has no tile and that the user opens for the first time, the sign-in stays and the page offers a retry. At Sign out the launchpad's server ends the Keycloak session itself. [App Logins on a Shared Browser](../source/operate/inventory.md#app-logins-on-a-shared-browser) says what clearing does not protect against.

To clear an app's login, the launchpad page sends a request to the clear route, the path `/.scout/clear-login` on the app's own host. Traefik sends this path to the launchpad on every host under `server_hostname`, also on every user's notebook host (`<username>.jupyter.{server_hostname}`); the launchpad answers 404 on the hosts of Keycloak and OAuth2 Proxy. The clear route has no middleware: the launchpad accepts a `POST` there only with its own `Origin`, and an answer only expires cookies in the browser that asks. The launchpad chart renders it as an IngressRoute (`clearLoginRoute` in `helm/launchpad/values.yaml`). Its priority is above that of the `open-in-launchpad` IngressRoute, which redirects page loads of an app's host to the launchpad.

A new service needs no launchpad setting when its host is directly under `server_hostname` and its login cookies have `Path=/` and no `Domain` other than the service's own host; the launchpad clears a host without a tile when it opens that host. One case needs a value of the launchpad chart: a login cookie with a `Path` other than `/` and no `Domain` goes into `auth.appCookies` (Ansible: `launchpad_app_cookies`). The launchpad cannot clear any other login cookie, such as one with `Domain={server_hostname}`. JupyterHub runs with `cookie_host_prefix_enabled` (on aws only while the site clears app logins), which gives every login cookie of the hub and of a notebook server the path `/`.

## Components

### Keycloak

**Role**: Centralized identity and access management

**Key Features**:
- Single Sign-On (SSO) across all Scout services
- Integration with external institutional identity providers
- Role-based access control (RBAC)
- User approval workflow via email notifications
- Custom Scout realm configuration

**Deployment Details**:
- Uses Keycloak Operator for Kubernetes deployment
- PostgreSQL backend for persistence
- Custom Scout email event listener for user approval notifications
- [Keycloak Config CLI](https://github.com/adorsys/keycloak-config-cli) for realm import and configuration

### OAuth2 Proxy

**Role**: Authentication middleware and user registration gatekeeper

**Key Features**:
- Checks if users have been approved (added to `scout-user` group in Keycloak)
- Redirects unauthenticated users to Keycloak sign-in
- Redirects unauthorized users to pending approval page

## Service Integrations

Scout uses two layers of authentication. **OAuth2 Proxy** acts as a gatekeeper at the Traefik ingress layer ensuring only approved users (those in the `scout-user` group) can reach any service. Behind that gate, **each service maintains its own Keycloak OAuth/OIDC client** to establish the user's identity and roles within that service.

This double authentication exists because most services need more than a pass/fail access check, needing to know _who_ the user is and what roles they have. Ideally services would read this from headers set by OAuth2 Proxy, but most services require their own OAuth client to populate their internal user and role models. The result is that a user authenticates with Keycloak twice on first access to a service: once through OAuth2 Proxy (ingress), and once through the service's own OAuth flow.

## Roles & Permissions

### Groups and Client Roles

Keycloak groups automatically assign client-specific roles for each service:

**`scout-admin` group assigns these client roles**:
- OAuth2 Proxy: `oauth2-proxy-user` (required for any Scout access)
- Launchpad: `launchpad-admin` (admin view with all services)
- JupyterHub: `jupyterhub-admin`
- Superset: `superset_admin`
- Grafana: `grafana-admin`
- Temporal: `temporal-system:admin`, `default:admin`
- Open WebUI: `open-webui-admin` (if enabled)
- Keycloak: `realm-admin` (realm management permissions)

**`scout-user` group assigns these client roles**:
- OAuth2 Proxy: `oauth2-proxy-user` (required for any Scout access)
- Launchpad: `launchpad-user` (standard user view)
- JupyterHub: `jupyterhub-user`
- Superset: `superset_gamma`, `superset_sql_lab`
- Open WebUI: `open-webui-user` (if enabled)

**Authentication Flow**:
1. User authenticates via OAuth2 Proxy → checks for `oauth2-proxy-user` client role
2. User accesses specific service → service checks for its own client roles
3. Each client's own roles are mapped to the `groups` claim in its JWT by a per-client
   role mapper, pinned to that client and scoped by its `clientScopeMappings` entry

**Note**: Scout uses Keycloak groups to assign client roles. Always add users to the `scout-user` group for standard access, and to the `scout-admin` group for elevated admin access instead of assigning client roles directly.

### User Approval Workflow

New users must be approved by an admin before accessing Scout services:

1. **New User Login**: User authenticates via institutional identity provider
2. **Account Creation**: Keycloak creates user account
3. **Pending State**: User has no roles assigned and cannot access services
4. **Admin Notification**: Email sent to admins (via custom event listener)
5. **Admin Action**: Admin assigns user to `scout-user` (and optionally the `scout-admin`) group
6. **Access Granted**: User receives email notification and can access services

See [Post-Deployment Configuration](#post-deployment-configuration) for first-time bootstrap steps.

## Configuration

### Inventory Variables

All secrets must be defined in your inventory file and should be vault-encrypted for production deployments.

**Keycloak Admin Console Credentials**:
```yaml
keycloak_bootstrap_admin_user: admin
keycloak_bootstrap_admin_password: $(openssl rand -hex 16 | ansible-vault encrypt_string --vault-password-file vault/pwd.sh)
keycloak_postgres_password: $(openssl rand -hex 32 | ansible-vault encrypt_string --vault-password-file vault/pwd.sh)
```

**Keycloak Identity Provider**:
Select and configure an identity provider for Keycloak to authenticate against. Scout currently provides configuration support for GitHub and Microsoft.

```yaml
# GitHub
keycloak_default_provider: github
keycloak_gh_client_id: 'your-github-client-id'
keycloak_gh_client_secret: 'your-github-client-secret'

# Microsoft
keycloak_default_provider: microsoft
keycloak_microsoft_client_id: 'your-microsoft-client-id'
keycloak_microsoft_client_secret: 'your-microsoft-secret'
keycloak_microsoft_tenant_id: 'your-tenant-id'
```

For development deployments, you can create a new OAuth app in in Github for Keycloak to use:
https://github.com/organizations/your-org-here/settings/applications

`keycloak_default_provider` names the IdP that Keycloak redirects every login to. Set it to `''` to turn the redirect off. The Keycloak login page then lists every enabled IdP, and an app can still pick one with `kc_idp_hint`. Use it when brokering more than one IdP. It also lets a sign-out stick: with the redirect on, an upstream IdP that keeps its own session (GitHub, Entra ID) signs the user straight back in.

Other Keycloak-supported identity providers can be added in the future. Each provider has different required configuration fields (e.g., Microsoft requires a `tenant_id` beyond the standard `client_id` and `client_secret`), so adding new providers could require additional inventory variables.

**Additional OIDC identity providers (GitOps deploy)**:
The realm chart imports every document under its `config` value, so a site can broker another OIDC IdP without changing the realm. Put an `inline` document in the optional `keycloak-config-cli-site-values` ConfigMap (see [deploy/README.md](../../deploy/README.md)):

```yaml
apiVersion: v1
kind: ConfigMap
metadata:
  name: keycloak-config-cli-site-values
  namespace: scout-core # the site's keycloak namespace
  labels:
    reconcile.fluxcd.io/watch: Enabled
data:
  values.yaml: |
    config:
      site-idp-partner:
        inline:
          realm: scout
          identityProviders:
            - alias: partner
              displayName: Partner SSO
              providerId: oidc
              enabled: true
              trustEmail: true
              config:
                clientId: $(env:partner_client_id)
                clientSecret: $(env:partner_client_secret)
                clientAuthMethod: client_secret_basic
                issuer: https://idp.example.org
                authorizationUrl: https://idp.example.org/authorize
                tokenUrl: https://idp.example.org/token
                jwksUrl: https://idp.example.org/jwks
                useJwksUrl: 'true'
                validateSignature: 'true'
                defaultScope: openid email profile
                pkceEnabled: 'true'
                pkceMethod: S256
                syncMode: IMPORT
          identityProviderMappers:
            - name: username-from-sub
              identityProviderAlias: partner
              identityProviderMapper: oidc-username-idp-mapper
              config:
                template: partner-${CLAIM.sub}
                target: LOCAL
                syncMode: INHERIT
```

- Add the credential keys the document names (`partner_client_id`, `partner_client_secret`) to the optional `keycloak-client-secrets-site` Secret in the same namespace before the import runs. On-prem, `keycloak-client-secrets` is rendered from `scout-secret-values` and drops any key it doesn't template; a cloud site that materializes `keycloak-client-secrets` itself may add the keys there instead. config-cli fails the whole realm import on an unresolved `$(env:...)`. With the `reconcile.fluxcd.io/watch` label the import re-runs as soon as the ConfigMap changes, which can beat an ExternalSecret writing the new keys in the same change; add the keys first or skip the label.
- A site document is only safe while the chart keeps every `managed.*` setting at `no-delete` (the default here). config-cli keeps one remote state per realm, so with `full` a partial document (for example one client) would delete every entity of that type it does not list.
- Set `keycloak_default_provider: ''` so the new IdP's button is reachable. The ConfigMap can't override it, because the HelmRelease's own `values` win on overlap.
- To keep same-email users from different IdPs as separate accounts, rather than offering to link them, also set `duplicateEmailsAllowed: true` at the top of the document, with `loginWithEmailAllowed: false` (an email no longer names one user).
- A Flux Kustomization with `postBuild` substitution rewrites `${CLAIM.sub}` (and fails on the dotted name). Apply the ConfigMap from one without `postBuild`, or escape it as `$${CLAIM.sub}`.
- Users who sign in through the new IdP go through the same [approval workflow](#user-approval-workflow) as any other new user.

**Keycloak Client Secrets** (one for each Scout service):
```yaml
keycloak_oauth2_proxy_client_secret: $(openssl rand -hex 16 | ansible-vault encrypt_string --vault-password-file vault/pwd.sh)
keycloak_superset_client_secret: $(openssl rand -hex 16 | ansible-vault encrypt_string --vault-password-file vault/pwd.sh)
keycloak_jupyterhub_client_secret: $(openssl rand -hex 16 | ansible-vault encrypt_string --vault-password-file vault/pwd.sh)
keycloak_grafana_client_secret: $(openssl rand -hex 16 | ansible-vault encrypt_string --vault-password-file vault/pwd.sh)
keycloak_temporal_client_secret: $(openssl rand -hex 16 | ansible-vault encrypt_string --vault-password-file vault/pwd.sh)
keycloak_minio_client_secret: $(openssl rand -hex 16 | ansible-vault encrypt_string --vault-password-file vault/pwd.sh)
keycloak_launchpad_client_secret: $(openssl rand -hex 16 | ansible-vault encrypt_string --vault-password-file vault/pwd.sh)
```

**OAuth2 Proxy Secrets**:
```yaml
oauth2_proxy_cookie_secret: $(openssl rand -hex 16 | ansible-vault encrypt_string --vault-password-file vault/pwd.sh)
oauth2_proxy_redis_password: $(openssl rand -hex 16 | ansible-vault encrypt_string --vault-password-file vault/pwd.sh)
```

**Launchpad NextAuth Cookie Secret**:
```yaml
launchpad_nextauth_secret: $(openssl rand -hex 32 | ansible-vault encrypt_string --vault-password-file vault/pwd.sh)
```

**SMTP for Email Notifications**:
For production deployments, configure SMTP settings for Keycloak to send email notifications:
```yaml
keycloak_smtp_host: 'smtp.example.com'
keycloak_smtp_port: '587'
keycloak_smtp_from: 'scout@example.com'
keycloak_smtp_from_display_name: 'Scout'
keycloak_smtp_auth: 'true'
keycloak_smtp_ssl: 'false'
keycloak_smtp_starttls: 'true'
```

In development environments, omit these settings to use the defaults configured for MailHog and run `make install-mailhog`.

### Post-Deployment Configuration

**1. Login to Scout**:
- Access Launchpad at `https://{server_hostname}` and login through your institutional identity provider
- This will create your Keycloak user account

**2. Access Keycloak Admin Realm Console**:
- Access the Keycloak admin console at `https://keycloak.{server_hostname}`
- Login with `keycloak_bootstrap_admin_user` and `keycloak_bootstrap_admin_password`

**3. Enable Scout Realm Admin Users**:
- Navigate to "Scout" realm
- Add your user to `scout-user` **group** for standard access (required for all users)
- Add your user to `scout-admin` **group** for elevated admin access
- Logout of the Keycloak admin console

**4. Login to Scout**:
- Return to Launchpad at `https://{server_hostname}` and login again through your institutional identity provider
- You should now have access to all Scout services
- Admin services will appear on the Launchpad only if you were added to the `scout-admin` group

## Testing

Located in [tests/auth](../../tests/auth), Playwright browser tests and curl-based endpoint tests verify OAuth2 Proxy + Keycloak authorization across all Scout services.

### Prerequisites

- Network access to a running Scout deployment
- `curl` (for curl tests)
- Node.js 18+ and npm (for Playwright tests)
- Keycloak admin credentials (for Playwright tests)

### Curl Tests

Verifies all protected endpoints reject unauthenticated requests (no cookies, no tokens) and that Keycloak/OAuth2 Proxy endpoints remain accessible.

#### Usage

```bash
./auth-curl-tests.sh scout.example.com
./auth-curl-tests.sh scout.example.com --timeout 15
```

#### Options

| Argument / Flag | Required | Default | Description |
|---|---|---|---|
| `<hostname>` | Yes | — | Scout base hostname (first positional argument) |
| `--timeout` | No | `10` | curl timeout in seconds |
| `--help` | No | — | Show usage |

#### Adding Tests

Edit the `TESTS` array in `auth-curl-tests.sh` and add a line with 5 space-separated fields:

```bash
subdomain METHOD /path expected_status "Description"
```

- Use empty string `""` for the root hostname (Launchpad)
- `401` — protected endpoint, must reject with exact status code
- `200` — unprotected endpoint, must be directly accessible

#### Exit Codes

| Code | Meaning |
|---|---|
| `0` | All tests passed |
| `1` | One or more tests failed |
| `2` | Configuration error (e.g., malformed test definitions) |

### Playwright Browser Tests

Drives Chromium through the full OAuth2 Proxy → Keycloak sign-in flow, authenticates as ephemeral Keycloak test users, and verifies authorization behavior.

#### Configuration

```bash
cd tests/auth
cp .env.example .env
# Edit .env — set SCOUT_HOSTNAME and KEYCLOAK_ADMIN_PASSWORD, and AUTH_TEST_SUBDOMAINS to the site's apps
npm install
```

| Variable | Required | Description |
|---|---|---|
| `SCOUT_HOSTNAME` | Yes | Scout base hostname (e.g., `scout.example.com`) |
| `KEYCLOAK_ADMIN_USER` | No | Keycloak admin username (default: `admin`) |
| `KEYCLOAK_ADMIN_PASSWORD` | Yes | Keycloak admin password |
| `WORKERS` | No | Parallel Playwright workers (default: `1`) |
| `AUTH_TEST_SUBDOMAINS` | For two specs | The apps this site runs, comma-separated (e.g., `superset,jupyter,grafana,temporal`). Unset, the two-users and browser-restart specs fail at the start, and the other specs test every app. |
| `TEST_USER_PASSWORD` | Yes | Shared password for ephemeral test users |
| `UNAUTHORIZED_USER_*` | No | Username, email, first/last name for the unauthorized test user (all have defaults). Username and email must be unique across the Keycloak realm. |
| `AUTHORIZED_USER_*` | No | Username, email, first/last name for the authorized test user (all have defaults). Username and email must be unique across the Keycloak realm. |

#### Running Tests — Command Line

```bash
npm test                                           # run all tests
npm run test:headed                                # run with visible browser
npm run test:debug                                 # debug mode
npm run test:unauthorized                          # run Unauthorized suite only
npm run test:authorized                            # run Authorized Non-Admin suite only
npm run report                                     # view HTML report after run
npm run trace -- <trace.zip>                       # inspect a test trace
```

Failed tests record a [Playwright trace](https://playwright.dev/docs/trace-viewer-intro) that captures DOM snapshots, network requests, and console logs for each action.

#### Running Tests — VS Code Playwright Extension

Install the [Playwright Test for VS Code](https://playwright.dev/docs/getting-started-vscode) extension and add `tests/auth` to the VS Code project workspace. Create `.env` from `.env.example` and fill in credentials before running tests.

#### Test Suites

**Unauthorized User** — signs in as a user with no `scout-user` group membership. All protected services/paths return 403 (Access Pending).

**Authorized Non-Admin User** — signs in as a user in `scout-user` group (no admin roles) and verifies restrictions on admin-only pages.

**Two users in one browser** (`app-login-follows-sign-in.spec.ts`) — a second user signs in after the first one signed out, let the sign-in expire or restarted the browser, and every app must show the second user. The spec creates its own users: `app-login-admin` and `app-login-next`, both members of `scout-admin`, and `app-login-member`. The spec removes the users' passwords and groups when it ends, and the global setup and teardown remove them too, so users that a killed run left enabled stay enabled only until the next run of any spec starts. Their password is a random one of each run. A failed notebook test leaves the notebook server of `app-login-admin` running. From the machine that runs the browser, the host of every launchpad tile must resolve, also the host of a tile whose app is not installed, and so must each user's notebook host (`<username>.jupyter.<hostname>`): the launchpad ends the sign-in when it cannot clear a host. The tests of this spec run in one worker also when `WORKERS` is above 1.

#### Test Infrastructure

**Global Setup** (`setup/global-setup.ts`):

1. Connects to the Keycloak Admin API using admin credentials
2. Disables the identity-provider-redirector in the browser authentication flow so tests can use the Keycloak username/password form directly (instead of auto-redirecting to GitHub/Microsoft)
3. Cleans up stale state from any previous failed teardown by looking up test users by username and stripping their credentials and group memberships
4. Creates 2 ephemeral users — one with no groups (unauthorized), one in `scout-user` (authorized non-admin)

**Global Teardown** (`setup/global-teardown.ts`):

1. Re-enables the identity-provider-redirector (restores production auto-redirect behavior)
2. Looks up test users by username (from env vars) and strips their credentials and group memberships
3. Users are **kept** (not deleted) to avoid conflicts with user records in downstream services (see [Why users are not deleted](#why-test-users-are-not-deleted) below)

**Helpers**:

- `helpers/scout-auth.ts` — `signInToScout()`: automates the full OAuth2 Proxy → Keycloak sign-in flow
- `helpers/keycloak-admin.ts` — `KeycloakAdmin` class: Keycloak Admin API client for user CRUD, group management, and IdP redirect toggling

#### Troubleshooting

##### Slow first run

The first time tests run against a deployment, services like Grafana, Superset, JupyterHub, etc. create internal users for the test users on first sign-in. This user provisioning makes the initial run slower than subsequent runs. Test timeouts have been increased to account for this, but if you see timeout failures on a first run that pass on retry, this is could be the cause.

##### IdP auto-redirect disabled after failed teardown

Global setup disables the Keycloak identity-provider-redirector so tests can log in with username/password. If teardown fails or is interrupted, Keycloak will show the username/password login form to all users instead of auto-redirecting to the institutional identity provider (e.g., GitHub, Microsoft).

**To manually re-enable**:
1. Log in to the Keycloak Admin Console (`https://keycloak.<hostname>/admin/scout/console/`)
2. Navigate to **Authentication** → **browser** flow
3. Find the **Identity Provider Redirector** execution
4. Change its requirement from **Disabled** to **Alternative**

##### Stale test users after failed teardown

If teardown fails, ephemeral test users will remain in Keycloak with their passwords and group membership intact. This is a minor security concern since they have known credentials.

**To manually clean up**:
1. Log in to the Keycloak Admin Console
2. Navigate to **Users** in the Scout realm
3. Search for the test usernames (default: `scout-unauthorized-test-user` and `scout-authorized-test-user`)
4. For each user: remove credentials (Credentials tab → delete), remove from groups (Groups tab → leave), or delete the user entirely

##### Why test users are not deleted

When a user signs in through OAuth2 Proxy, several Scout services create their own user records in their own databases (Grafana, Superset, JupyterHub, etc.). Deleting a user from Keycloak does not remove these records, they remain as users in each service.

If a test user is deleted from Keycloak and the tests run again, Keycloak assigns a new UUID to the recreated user. This new UUID conflicts with the existing user records that reference the old UUID. Grafana in particular fails on this mismatch.

To avoid this, teardown strips credentials and group membership but **keeps the Keycloak user** so the UUID remains stable across test runs. If you do need to delete test users from Keycloak, you may also need to remove their user records from downstream services (e.g., Grafana, Superset user management UIs).
