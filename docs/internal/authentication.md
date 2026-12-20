# Scout Authentication & Authorization

This document provides technical details about Scout's authentication and authorization system.

## Table of Contents

- [Architecture Overview](#architecture-overview)
  - [Authentication Flow](#authentication-flow)
  - [Subdomain Routing](#subdomain-routing)
  - [Middleware Stack](#middleware-stack)
- [Components](#components)
  - [Keycloak](#keycloak)
  - [OAuth2 Proxy](#oauth2-proxy)
- [Service Integrations](#service-integrations)
- [Sign Out](#sign-out)
  - [Logins That Sign Out Ends](#logins-that-sign-out-ends)
  - [The Three Steps](#the-three-steps)
  - [Step 1: App Logins](#step-1-app-logins)
  - [Recipes per App](#recipes-per-app)
  - [The 401 Rule](#the-401-rule)
  - [Step 2: Keycloak Login](#step-2-keycloak-login)
  - [Step 3: Shared Login and the End Address](#step-3-shared-login-and-the-end-address)
  - [Timings](#timings)
  - [Notice About the Upstream Identity Provider](#notice-about-the-upstream-identity-provider)
  - [Edge Cases and Failures](#edge-cases-and-failures)
  - [Not Covered](#not-covered)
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
- Open WebUI: `/api/`, `/ollama/`, `/openai/`, `/cache/` (the UI re-runs the OAuth login when its JWT is rejected)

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

## Sign Out

The launchpad is Scout's home page: a Next.js app on the root host `{server_hostname}` that shows each Scout app in a frame and has the **Sign out** button. The launchpad's page script (the React component `ShellClient.tsx`, called "the shell" below) runs Sign out. One click on **Sign out** ends, in three steps, the user's login in every Scout app whose chip names a sign-out recipe (defined below), in Keycloak, and in the shared login check in front of the apps (on AWS only on the launchpad's host; see [Not Covered](#not-covered)). Scout deploys in two ways: the **Ansible lane** (on-prem only) and the **artifact lane** (`deploy/`, applied by Flux), which runs in one of two **modes**, `on-prem` (Traefik and oauth2-proxy in front of the apps) or `aws` (an AWS load balancer in front of the apps; ADR 0035). The code is the same on every site, lane and mode; no site setting turns Sign out on or off. The Helm values named below only tell the launchpad which edge it runs behind and which extra hosts to sign out. Below, `<launchpad host>` is the launchpad's host, `{server_hostname}`.

### Logins That Sign Out Ends

A **login** is what a program keeps to know who the user is. Sign out ends four kinds:

| Login | Where it lives |
|---|---|
| **App login** | The login that one Scout app keeps for itself: a cookie, a server-side session, or a token in the browser's storage on the app's host. Each app signs the user in through its own Keycloak client. |
| **Keycloak login** | Keycloak's own SSO session. While the Keycloak login lives, the launchpad and every app sign the user in again without a password. |
| **Launchpad login** | The launchpad's next-auth session cookie, which holds a Keycloak refresh token (next-auth is the launchpad's sign-in library). |
| **Shared login** | The login check in front of every app host. On-prem: oauth2-proxy's cookie, one cookie for all hosts, checked by Traefik's forwardAuth middleware before each request. On AWS: the load balancer's own OIDC login (as the Keycloak client `oauth2-proxy`), with the cookies `AWSELBAuthSessionCookie-0` to `-3` on each host separately; on AWS the check is shared, the cookies are not. |

An **app host** is `<label>.{server_hostname}`; `<label>` is the **host label**. App hosts and the launchpad's host are same-site, so a frame on an app host can share cookies of the parent domain with the launchpad.

No Keycloak client has a front-channel or back-channel logout URL, so Keycloak tells no app that a user signed out. An app login can only be removed on the app's own host. The launchpad's Content Security Policy allows frames of `https://*.{server_hostname}` but no requests to other hosts (`launchpad/src/lib/csp.ts`), so Sign out runs a small page on each app host, inside a hidden frame of the launchpad.

### The Three Steps

1. **App logins.** At the click, the shell creates one hidden frame per app host. Each frame loads the **sign-out page** `/_scout/signout` on its host. The sign-out page calls the app's own logout, removes the host's browser storage, checks that the app no longer knows the user, and answers the shell.
2. **Keycloak login.** The shell calls the launchpad's REST endpoint `POST /api/signout`. The launchpad's server ends the Keycloak login with the launchpad login's refresh token and deletes the launchpad login's cookies. No Keycloak confirmation page appears.
3. **Shared login.** The shell calls `location.replace(<end address>)`. The **end address** is Keycloak's logout address; after the logout, Keycloak redirects the browser or shows its own signed-out page, as the section [Step 3](#step-3-shared-login-and-the-end-address) describes for each lane and mode.

The order is fixed: every app frame first (the Notebooks hub's frame gets its start message last), then Keycloak, then the shared login. While step 1 runs, the shared login must still be valid, because every request of the sign-out page passes the shared-login check. The shell calls `location.replace` at most 5 s after the click, or at most 17 s when the user has Notebooks (see [Timings](#timings)). Sign out removes every browser storage of each app host, unsaved text included, and stops the user's notebook servers (`hub.shutdownOnLogout: true`, JupyterHub's setting).

### Step 1: App Logins

**Host list.** The launchpad's server builds the host list and gives the host list to the shell as a prop from the layout file `launchpad/src/app/(shell)/layout.tsx`. The host list has one entry `{host, recipe}` per enabled chip whose catalog field `signOut` names a known recipe, whatever the chip's `audience` and `roles`, plus one entry per item of the Helm value `auth.signOutHosts` (a list of `{label, signOut}`, empty by default). A **chip** is one entry of the launchpad catalog: one tile that opens one app (see `docs/source/customize/launchpad-chips.md`). A **recipe** is the launchpad's own description of one app's logout: the logout call's method and path, the probe's path and its signed-out answer (or no probe), and the flag `deletesLoadBalancerCookies`. The host of a chip's entry is the chip's `link.subdomain` as host label on `{server_hostname}`. A **probe** is a request whose answer tells "signed in" from "signed out". The recipes live in `launchpad/src/lib/signout/recipes.ts`; the Helm value `auth.signOutEdge` (`on-prem` or `aws`, default `on-prem`; any other value fails the render) picks the AWS form of the Analytics recipe `superset`. The `report-viewer` recipe always has the AWS form. An unknown `signOut` value adds an entry to the catalog diagnostics and gives no frame. A chip without `signOut` gives no frame.

**Server list.** Notebooks user servers run on hosts of their own (on-prem `<name>.jupyter.{server_hostname}`). `<name>` is the JupyterHub user name. When the visible Notebooks app frame (not a sign-out frame) reports the message `scout:location` with a path under `/user/<name>/`, the shell stores that app frame's origin and path prefix in the **server list**, the `localStorage` key `scout:signout-servers` on the launchpad's host. An entry leaves the server list when its sign-out frame confirms. The shell loads each user-server frame on the stored origin, never on an origin that the shell builds from a host name or a user name.

**Frames.** At the click, the shell covers the page with "Signing out…", removes every app frame from the launchpad's tab, then creates one hidden frame `https://<host>/_scout/signout` with `sandbox="allow-scripts allow-same-origin"` per host-list entry and per server-list entry, also when two frames share one origin.

**Serving the sign-out page.** The launchpad serves the sign-out page `/_scout/signout` and its script `/_scout/signout.js` with `Cache-Control: no-store`; the launchpad's own handlers for these two paths have no login check and never answer 401. The sign-out page is the same HTML on every host and in every mode, at most 1,024 characters so that the same HTML fits an AWS load balancer's `fixed-response` rule, and loads its script from `https://<launchpad host>/_scout/signout.js`. When the launchpad serves the sign-out page, the launchpad sends `Content-Security-Policy: default-src 'none'; script-src https://<launchpad host>; connect-src 'self'; frame-ancestors https://<launchpad host>` and no `X-Frame-Options`. A request for `/_scout/signout` on an app host reaches the sign-out page this way:

- **On-prem** (Ansible lane and mode `on-prem`): the Traefik `IngressRoute` `launchpad-signout`, in the launchpad's namespace, sends `GET /_scout/signout` (exact path) on every single-label app host and every `*.jupyter.{server_hostname}` host, except Keycloak's and oauth2-proxy's hosts, to the launchpad. The IngressRoute has a priority above 10000 (Helm value `signoutRoute.priority`, default 10001), so the IngressRoute wins over each app's own route for both the frame's load and the script's `fetch`. The IngressRoute passes the Middleware `launchpad-signout-auth` (Traefik forwardAuth to oauth2-proxy, Helm value `signoutRoute.authAddress`), so a request without a shared login gets a plain 401, and then the Middleware `launchpad-signout-strip-cookie`, which removes the `Cookie` header after forwardAuth has checked it, so the launchpad receives no cookie of the app host. The IngressRoute has no `oauth2-proxy-error` (see [The 401 Rule](#the-401-rule)). Helm values: `signoutRoute.enabled`, `signoutRoute.host`, `signoutRoute.priority`, `signoutRoute.authAddress`.
- **AWS** (mode `aws`): the load balancer answers `/_scout/signout` itself with a `fixed-response` rule (`text/html`, the sign-out page). Scout's own AWS Ingresses for Analytics (`superset-alb`) and the Orchestrator (`temporal-alb`) carry the rule. A site adds the same rule to each app Ingress it deploys itself (see `deploy/README.md`). The load balancer's OIDC check also guards a `fixed-response` rule, so the sign-out page only loads while the host's load-balancer login is valid.

**Messages.** The shell and each sign-out frame talk with `postMessage`:

1. The script `signout.js` takes the launchpad's origin from its own address (`document.currentScript.src`). The script does nothing when the page is not in a frame (`window.parent === window`). Otherwise the script removes its own query and fragment and posts `{ type: 'scout:signout-ready' }` to `window.parent`, with the launchpad's origin as target, never `*`.
2. The shell gives each frame its own nonce (`crypto.randomUUID()`), accepts `scout:signout-ready` only from that frame's window and that host's origin, and posts `{ type: 'scout:sign-out', nonce, recipe }` only to that window and origin. The Notebooks hub's frame gets its start message last (see [Timings](#timings)).
3. The script acts only on a `scout:sign-out` message with a nonce, whose `event.origin` is the launchpad's origin and whose `event.source` is `window.parent`.
4. The script answers `{ type: 'scout:signed-out', nonce, ok }` to the launchpad's origin. The shell counts one answer per frame, with the same window, origin and nonce, and ignores a second answer.

**What the sign-out page does on its host**, after the start message:

1. The script accepts a recipe path only when the path starts with one `/` and holds no `//` and no `\`. Every request uses `fetch(path, { redirect: 'manual', credentials: 'same-origin' })`, so the script never follows a redirect. A **redirect** below means a `fetch` answer of type `opaqueredirect`.
2. **First check:** `GET /_scout/signout`.
3. **Logout call:** the recipe's logout request.
4. **Removal:** the script removes `localStorage`, `sessionStorage`, every IndexedDB database, every Cache Storage entry and every service-worker registration of the host, and expires each cookie that `document.cookie` shows, with `Path=/` and no `Domain` attribute. The script never sets a `Domain` attribute, so a cookie of the parent domain stays; on-prem, the shared-login cookie is such a cookie, and step 3 of Sign out ends the shared-login cookie. `document.cookie` does not show `HttpOnly` cookies; the app's own logout call is what ends an `HttpOnly` login cookie.
5. **Second check:** `GET /_scout/signout` again.
6. **Probe:** the recipe's probe, if the recipe has one.
7. **Confirmation.** With `deletesLoadBalancerCookies` (Analytics and Report Viewer on AWS), the sign-out frame confirms only when the first check answered 200 and the second check a redirect: the load balancer no longer passes this host. Otherwise the sign-out frame confirms only when the second check answered 200 (the shared login still passes) and the probe gave its signed-out answer, or, for a recipe without a probe, when the logout call got an HTTP answer. `ok` is `true` only when the confirmation holds and no removal of item 4 threw an error.

The script logs each step's HTTP status to the browser console as `[scout-signout-frame] <step> <status>`, never a body. The shell logs one console line per frame: `[scout-signout] <host> <result> <ms>`, with the result `confirmed`, `not-confirmed` or `no-answer`.

**The Orchestrator's weaker confirmation.** The Orchestrator (Temporal UI) has no known probe. The `temporal-ui` recipe therefore has no probe, and the frame confirms when the logout call `GET /auth/logout` got an HTTP answer and the removal of item 4, which removes all of `localStorage` and so Temporal UI's stored login (the `localStorage` key `AuthUser`), threw no error. That confirmation shows that the browser holds no Orchestrator login any more; the confirmation does not show that the Orchestrator's server ended its own session.

### Recipes per App

Each value of the chip field `signOut` names one recipe. "200 → redirect" means the probe answers 200 while the user is signed in and a redirect once the user is signed out.

| App | `signOut` | Logout call | Probe: signed in → signed out |
|---|---|---|---|
| Chat (Open WebUI) | `open-webui` | `POST /api/v1/auths/signout` | `GET /api/v1/auths/`: 200 → 401. Chat's `/api/` route has no `oauth2-proxy-error`. |
| Analytics (Superset), on-prem | `superset` | `GET /logout/` | `GET /superset/welcome/`: 200 → redirect |
| Analytics (Superset), AWS | `superset` | `GET /logout/`; Superset's logout also expires the host's `AWSELBAuthSessionCookie-0..3` (`SCOUT_LOGOUT_EXPIRE_COOKIES`, `deploy/base/superset/server/edge.yaml`) | none: the load-balancer confirmation (`deletesLoadBalancerCookies`) |
| Monitor (Grafana) | `grafana` | `GET /logout` | `GET /`: 200 → redirect |
| Orchestrator (Temporal UI) | `temporal-ui` | `GET /auth/logout` | none: the weaker confirmation above |
| XNAT | `xnat` | `GET /app/action/LogoutUser` | `GET /app/template/Index.vm`: 200 → redirect. Signed out, XNAT's page and API addresses answer redirects, never 401. |
| Notebooks hub (JupyterHub) | `jupyterhub` | `GET /hub/logout`, which stops the user's servers | `GET /hub/home`: 200 → redirect |
| Notebooks user server | none: from the server list | `GET <prefix>logout` on the server's own origin, prefix `/user/<name>/` | `GET <prefix>tree`: 200 → redirect |
| Data Explorer | `data-explorer` | `POST /auth/logout`: Data Explorer deletes its cookie `data_explorer_session` and its server-side cached token, refuses a request whose `Sec-Fetch-Site` is present and not `same-origin`, and answers 204 also with nobody signed in | `GET /api/me`: 200 → 440 (Data Explorer's own "sign in again" status) |
| Report Viewer, AWS only | `report-viewer`, only through `auth.signOutHosts` | `POST /_scout/expire-edge`: Report Viewer expires its host's `AWSELBAuthSessionCookie-0..3` and answers 204 when its setting `forwarded_token_header` is set (AWS), and 404 when that setting is empty (on-prem) | none: the load-balancer confirmation (`deletesLoadBalancerCookies`) |
| Lake (MinIO console) | `minio` | `POST /api/v1/logout` | `GET /api/v1/session`: 200 → 401, whether the console login came from Keycloak or from a user name and password. Lake's `/api/` route has no `oauth2-proxy-error`. |

Scout's own chips set `signOut` in both lanes: Analytics `superset`, Notebooks `jupyterhub`, Monitor `grafana`, Chat `open-webui`, the Orchestrator `temporal-ui`, XNAT `xnat`, Data Explorer `data-explorer`, Lake `minio`. Report Viewer gets no frame on-prem: Report Viewer takes its user from the shared login's ID token, and step 3 ends the shared login.

The apps' own Sign out menus and logout destinations do not change: an app's own Sign out ends that app's login and, as before, the shared login or the Keycloak login.

### The 401 Rule

**Rule: no request of the sign-out page may reach a route where a 401 passes the `oauth2-proxy-error` middleware.** `oauth2-proxy-error` (the on-prem Traefik middleware of [Middleware Stack](#middleware-stack)) turns a 401 into oauth2-proxy's sign-in page, and serving that sign-in page deletes the shared-login cookie. A sign-out frame whose request met `oauth2-proxy-error` would end the shared login in the middle of step 1. Every frame that starts after that point fails its checks, because the second check of each frame needs a valid shared login.

Every request of the sign-out page on-prem follows the rule:

- `/_scout/signout` goes through the IngressRoute `launchpad-signout`, which has forwardAuth only, no `oauth2-proxy-error`.
- `/_scout/signout.js` loads from the launchpad's host with the still-valid shared login, and the launchpad's handler never answers 401.
- Data Explorer's probe answers 440, not 401; the user-server recipe's requests answer redirects.
- Each recipe's logout call and probe either never answers 401 (Superset, Grafana, XNAT, JupyterHub answer redirects) or goes to a route without `oauth2-proxy-error` (Chat's and Lake's `/api/` routes).

A new recipe must keep the rule: a probe that answers 401 needs a route without `oauth2-proxy-error`.

### Step 2: Keycloak Login

The shell calls `POST /api/signout` only after every frame, the hub's included, answered or passed its time, and sends no other request to the launchpad's host between that call and `location.replace`.

The route `launchpad/src/app/api/signout/route.ts` on the launchpad's server:

1. Answers 403 when the header `Sec-Fetch-Site` is present and not `same-origin`, or is absent and `Origin` is not the launchpad's origin.
2. When the launchpad login holds a refresh token, calls Keycloak's OIDC logout endpoint with that refresh token (the Keycloak refresh-token logout, as the `launchpad` client), with a time-out of 1.5 s.
3. Answers `{ redirectUrl: <end address>, keycloak }`, where `keycloak` is `ended` for a 2xx answer from Keycloak, `not-ended` for any other status, a network error or the time-out, and `no-login` when the launchpad login holds no refresh token.
4. Whatever Keycloak answered, deletes the next-auth session cookie and its chunks, the next-auth CSRF and callback cookies, and the launchpad host's `AWSELBAuthSessionCookie-0..3`, with `Cache-Control: no-store`.
5. Logs one line `signout keycloak=<ended|not-ended|no-login> status=<n>`, never a token.

The route also accepts the request of a launchpad tab loaded before the upgrade (a `POST` without body and without `Content-Type`) and keeps the answer field `redirectUrl`, so such a tab still reaches the end address. Such a tab calls next-auth's `signOut` before `POST /api/signout`; next-auth's `events.signOut` handler (`launchpad/src/lib/auth.ts`) ends the Keycloak login with the token's refresh token, with the same 1.5 s time-out.

**Keycloak's confirmation page.** The end address names a `client_id` but carries no `id_token_hint`. When the Keycloak login still lives at step 3, Keycloak shows its page "Do you want to log out?" and the user must click **Logout**. When step 2 ended the Keycloak login, Keycloak shows no such page. The Keycloak login is still alive at step 3 when step 2 answered `not-ended`, when the launchpad answered with a 5xx, or when the launchpad gave no answer within the shell's 3 s. The end address goes through Keycloak's logout in every lane and mode for that reason: a Keycloak login that step 2 did not end meets the confirmation page, and the user's click ends that Keycloak login.

### Step 3: Shared Login and the End Address

The shell waits at most 3 s for the answer of `POST /api/signout`, then calls `location.replace(<end address>)` whatever the answer (`ended`, `not-ended`, an error status or no answer). The shell never goes to `/` and does not call next-auth's `signOut`.

The end address is the launchpad's Helm value `auth.oauth2ProxySignOutUrl`, which holds Keycloak's logout address despite the value's name:

| Lane and mode | End address | Where the browser ends |
|---|---|---|
| Ansible lane | Ansible variable `launchpad_signout_url`: Keycloak's logout address with `client_id=launchpad` and `post_logout_redirect_uri` set to oauth2-proxy's `/oauth2/sign_out` (Ansible variable `oauth2_proxy_signout_url`) | oauth2-proxy's `/oauth2/sign_out` deletes the shared-login cookie, which ends the shared login on every host; the browser ends on oauth2-proxy's sign-in page with its sign-in button |
| Artifact lane, mode `on-prem` | the same address, in the ConfigMap `launchpad-edge-on-prem` (`deploy/base/launchpad/edge.yaml`) | the same as the Ansible lane |
| Artifact lane, mode `aws` | Keycloak's logout address with `client_id=oauth2-proxy` (the load balancer's Keycloak client) and no `post_logout_redirect_uri`, in the ConfigMap `launchpad-edge-aws` | Keycloak's signed-out page; no new sign-in starts |

The realm's `launchpad` client lists oauth2-proxy's `/oauth2/sign_out` in its client attribute `post.logout.redirect.uris` (`helm/keycloak-config-cli/files/scout-realm.json`), so Keycloak accepts the on-prem end address.

On AWS no load-balancer cookie is shared across hosts. The answer of step 2 deletes the launchpad host's load-balancer cookies, so the launchpad's host asks for a sign-in at once. Each app host's load-balancer cookies stay until the load balancer checks the login again, up to the access-token lifespan of 300 s (realm setting `accessTokenLifespan`); see [Not Covered](#not-covered). The Superset and Report Viewer recipes delete their own hosts' load-balancer cookies in step 1.

**Back button.** Every launchpad page sends `Cache-Control: no-store`, and on a `pageshow` event with `persisted` (a page restored from the browser's back-forward cache) the launchpad reloads, so Back after Sign out shows no launchpad page of the signed-out user.

### Timings

All times count from the click. The shell creates every frame at the click. Each frame loads its page and sends `scout:signout-ready`; the shell then sends the frame its start message `scout:sign-out`, except the hub frame (below). The values are constants in `launchpad/src/lib/signout/timings.ts`.

| Timing | Value |
|---|---|
| `scout:signout-ready`, every frame (hub included) | within 2 s |
| Answer `scout:signed-out`, every frame but the hub's | within 2 s |
| Hub frame's start message | when every user-server frame answered, at 2 s at the latest |
| Hub frame's answer | within 12 s of its start message (JupyterHub stops the user's servers first, which may take up to 10 s) |
| Launchpad server's Keycloak time-out (step 2) | 1.5 s: a Keycloak call without an answer by then gives `not-ended` |
| Shell's wait for the answer of step 2 | 3 s: covers a launchpad that does not answer at all |
| `location.replace` called | at most 2 + 3 = 5 s; with Notebooks at most 2 + 12 + 3 = 17 s |

A frame without `scout:signout-ready` or without an answer in time counts as not confirmed, and the shell goes on. The shell waits longer than the server's Keycloak time-out, so the answer of step 2 and its cookie deletions reach the browser before `location.replace`.

### Notice About the Upstream Identity Provider

Keycloak signs users in through an upstream identity provider (GitHub by default, `keycloak_default_provider`). Scout cannot end the user's login at that provider. While the provider's login lives in the browser, the next sign-in through that provider may sign the browser in as the same provider account without a password. Scout therefore shows the notice **"On a shared computer, also sign out of your provider"** on oauth2-proxy's sign-in page (`sign_in.html`, in the Ansible lane and in mode `on-prem`), on Keycloak's signed-out page (the Scout Keycloak theme's message `successLogout`), in this document, and in the launchpad chip guide (`docs/source/customize/launchpad-chips.md`). On-prem the browser ends on oauth2-proxy's sign-in page; on AWS the browser ends on Keycloak's signed-out page, which starts no new sign-in, so both end pages show the notice.

### Edge Cases and Failures

| Case | What happens |
|---|---|
| A frame never sends `scout:signout-ready`, or never answers (app down, slow, or no sign-out page on that host) | After its time the frame counts as not confirmed (`no-answer` in the console line), and the shell goes on. The frame's app keeps the user's app login until the app's own time limit (see [Not Covered](#not-covered)). |
| A frame answers `ok: false` | The console line says `not-confirmed`; the shell goes on. |
| The Notebooks hub never answers | The shell starts step 2 at most 12 s after the hub frame's start message. |
| A message from another window, another origin, or with a wrong nonce, or a second answer of one frame | The shell ignores the message. The script ignores a start message that is not from `window.parent` and the launchpad's origin. |
| A recipe path that does not start with one `/`, or holds `//` or `\` | The script sends no request for that path. |
| The sign-out page opened outside a frame | The script does nothing. |
| An unknown `signOut` value on a chip or in `auth.signOutHosts` | A catalog diagnostic names the chip id or label; no frame. |
| Keycloak does not answer step 2 within 1.5 s, or answers an error | `not-ended`; the end address shows Keycloak's "Do you want to log out?" and the user clicks **Logout**. |
| The launchpad does not answer `POST /api/signout` within 3 s, or answers 5xx | The shell calls `location.replace` anyway; Keycloak shows "Do you want to log out?". |
| A cross-site request to `POST /api/signout` | 403; nothing ends. |
| A launchpad tab loaded before the upgrade | next-auth's `events.signOut` ends the Keycloak login; the route keeps `redirectUrl`, so the tab reaches the end address. Step 1 does not run in such a tab. |
| A request of the sign-out page without a shared login (on-prem) | The IngressRoute `launchpad-signout` answers a plain 401; the shared login stays as it was. |
| An app in another tab writes its login back after the removal | Possible while that tab stays open; see [Not Covered](#not-covered). |
| The user presses Back after Sign out | The launchpad reloads instead of showing a cached page. |
| Rollback to an earlier Scout release | The earlier release has no sign-out page. AWS `fixed-response` rules may stay: the sign-out page does nothing without the shell's message. |

### Not Covered

| Case | Reason and limit |
|---|---|
| Every Sign out on AWS: the app hosts' load-balancer cookies | Each app host's load-balancer cookies keep the user's load-balancer login for up to 300 s, the realm's access-token lifespan (`scout-realm.json`); that the load balancer checks the login again after that time has not been verified. For an app with its own login, the load-balancer cookie only lets requests through: the app asks Keycloak, whose login has ended. Report Viewer takes its user from the load-balancer cookie, so Report Viewer's recipe deletes that cookie. |
| An app that is down, or does not answer in time | The app may keep the user's app login until the app's own limit: Analytics, Monitor, Chat, XNAT, the Orchestrator and Lake up to 8 hours (28,800 s: the Ansible variable `keycloak_token_lifespan` for the apps' own login limits, and the realm's SSO session limits `ssoSessionIdleTimeout` and `ssoSessionMaxLifespan`); the Notebooks hub about 60 s (`auth_refresh_age`), with the user's servers still running; Data Explorer until its access token expires, up to the realm's access-token lifespan `accessTokenLifespan`, 300 s by default. |
| A tab closed or crashed during Sign out | The steps that had not run do not run. Before step 2: the Keycloak login lives on, as in the row "Leaving the computer without Sign out". After step 2 on-prem: Report Viewer keeps the user for up to 240 s, until oauth2-proxy's cookie refresh (`cookie_refresh`) fails. |
| Leaving the computer without Sign out | The user's Keycloak login and app logins stay for up to 8 hours (`ssoSessionMaxLifespan`). |
| The apps' own Sign out menus | Each one ends only that app's login and, as before, the shared login or the Keycloak login. |
| An AWS site without the sign-out page rule on an app host | Step 1 does not reach that host: the shell still creates the frame, but the frame gets no sign-out page and counts as `no-answer`; that app keeps the user's app login as in the second row. Steps 2 and 3 still run; Keycloak's confirmation page appears only when step 2 did not end the Keycloak login. |
| The upstream identity provider | Scout cannot end the provider's login; the notice above asks the user to sign out there. |
| Apps that are not Scout apps, and chips without `signOut` (Pluggable Apps, a site's own apps) | No recipe, so no frame. |
| Other launchpad tabs and app tabs | Other open tabs show their last page until their next request; an app in another tab may write its login back into the browser's storage. |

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
# Edit .env — set SCOUT_HOSTNAME and KEYCLOAK_ADMIN_PASSWORD at minimum
npm install
```

| Variable | Required | Description |
|---|---|---|
| `SCOUT_HOSTNAME` | Yes | Scout base hostname (e.g., `scout.example.com`) |
| `KEYCLOAK_ADMIN_USER` | No | Keycloak admin username (default: `admin`) |
| `KEYCLOAK_ADMIN_PASSWORD` | Yes | Keycloak admin password |
| `WORKERS` | No | Parallel Playwright workers (default: `1`) |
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
