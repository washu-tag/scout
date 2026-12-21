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
  - [The Upstream Identity Provider](#the-upstream-identity-provider)
  - [Edge Cases and Failures](#edge-cases-and-failures)
  - [Not Covered](#not-covered)
- [Roles & Permissions](#roles--permissions)
  - [Groups](#groups)
  - [User Approval Workflow](#user-approval-workflow)
- [Configuration](#configuration)
  - [Inventory Variables](#inventory-variables)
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

The **launchpad** is Scout's home page: a Next.js app on the root host `{server_hostname}` that shows each Scout app in a frame beside a rail (the launchpad's left-hand menu). The rail's account menu has the **Sign out** button. Below, `<launchpad host>` is the launchpad's host, `{server_hostname}`. The **shell** is the launchpad's page script in the browser (the React component `launchpad/src/components/shell/ShellClient.tsx`); the shell runs Sign out. "Sign out" in plain text below means everything that one click on the **Sign out** button starts.

One click on **Sign out** ends four logins, in three steps: the app login of each Scout app that has a sign-out recipe, the Keycloak login, the launchpad login, and the shared login. The next section defines the four logins; the section [Recipes per App](#recipes-per-app) lists the recipes. App names below are the launchpad's chip titles; the table in [Recipes per App](#recipes-per-app) names the program behind each one (for example Analytics is Superset, the Orchestrator is the Temporal UI, Lake is the MinIO console). On AWS, the shared login (defined in the next section) ends on fewer hosts: step 2 ends the shared login on the launchpad's host, step 1 ends the shared login on the hosts of Analytics and Report Viewer, and on every other app host the shared login stays for a limited time (see [Not Covered](#not-covered)).

**Lanes, modes and the edge.** Scout deploys in two ways: the **Ansible lane** (on-prem only) and the **artifact lane** (the folder `deploy/`, applied by Flux). The artifact lane runs in one of two **modes** (ADR 0035, `docs/internal/adr/0035-deploy-base-service-mode.md`): `on-prem` or `aws`. The **edge** is the program in front of the app hosts that checks the shared login before a request reaches an app: Traefik with oauth2-proxy in the Ansible lane and in mode `on-prem`, and an AWS Application Load Balancer ("the load balancer" below) in mode `aws`. Below, "on-prem" means the Ansible lane and mode `on-prem`, and "AWS" means mode `aws`.

**Settings.** The launchpad's code is the same on every site, lane and mode, and no setting turns Sign out on or off. Three launchpad Helm values concern Sign out:

- `auth.signOutEdge` (`on-prem` or `aws`) tells the launchpad which edge is in front of the apps.
- `auth.signOutHosts` names extra app hosts to sign out of (see [Step 1](#step-1-app-logins)).
- `signoutRoute.enabled` deploys the on-prem Traefik route that sends `/_scout/signout` on each app host to the launchpad (see "Serving the sign-out page" below). The Ansible lane (`ansible/roles/launchpad/tasks/deploy.yaml`) and mode `on-prem` (`deploy/base/launchpad/edge.yaml`) set the value to `true`. Mode `aws` keeps the chart default `false`, because there the load balancer serves the path.

### Logins That Sign Out Ends

A **login** is what a program keeps so that it knows who the user is on later requests. Sign out ends four kinds:

| Login | Where it lives |
|---|---|
| **App login** | The login that one Scout app keeps for itself: a cookie, a server-side session, or a token in the browser's storage on the app's host. Most apps sign the user in through a Keycloak client of their own. Report Viewer has no Keycloak client: Report Viewer reads the user from the shared login (on-prem the ID token that oauth2-proxy passes on, on AWS the access token that the load balancer passes on). |
| **Keycloak login** | Keycloak's own SSO session. While the Keycloak login lives, the launchpad and every app sign the user in again without a password. |
| **Launchpad login** | The launchpad's next-auth session cookie, which holds a Keycloak refresh token (next-auth is the launchpad's sign-in library; the cookie is encrypted by next-auth). |
| **Shared login** | The login that the edge checks before each request to an app host. On-prem: oauth2-proxy's cookie, one cookie on the parent domain `{server_hostname}` for all hosts, checked by Traefik's forwardAuth middleware (a Traefik feature that asks oauth2-proxy about each request). On AWS: the load balancer's OIDC login, made with the Keycloak client `oauth2-proxy` (the AWS load balancer reuses that client; no oauth2-proxy program runs on AWS), and kept in the cookies `AWSELBAuthSessionCookie-0` to `-3`. On AWS each host has its own copy of these cookies, so ending the shared login on one host does not end the shared login on another host. |

An **app host** is `<label>.{server_hostname}`; `<label>` is the **host label**, the first part of the host name. App hosts and the launchpad's host are same-site, so the requests of a frame on an app host carry the cookies that are set on the parent domain `{server_hostname}`.

No Keycloak client has a front-channel or back-channel logout URL (the two Keycloak client settings through which Keycloak tells an app that a user logged out), so no app learns from Keycloak that a user signed out. Only a page on the app's own host can remove the app login from the browser. The launchpad page's Content Security Policy (`launchpad/src/lib/csp.ts`) allows frames of `https://*.{server_hostname}` but allows `fetch` only to the launchpad's own host, so the launchpad's page cannot call an app's logout directly. Sign out therefore runs a small page of the launchpad on each app host, inside a hidden frame of the launchpad.

### The Three Steps

1. **App logins.** At the click, the shell creates hidden **sign-out frames**, one per app host that has a recipe. Each sign-out frame loads the **sign-out page** `/_scout/signout` on its host. The sign-out page calls the app's own logout, removes the host's browser storage, checks the result (item 7 of "What the sign-out page does on its host" below gives the condition per recipe), and answers the shell with the result.
2. **Keycloak login and launchpad login.** The shell calls the launchpad's REST endpoint `POST /api/signout`. The launchpad's server ends the Keycloak login with the refresh token of the launchpad login and deletes the launchpad login's cookies.
3. **Shared login.** The shell calls `location.replace(<end address>)`. The **end address** is Keycloak's logout address; after Keycloak's logout, Keycloak redirects the browser or shows Keycloak's own signed-out page, as [Step 3](#step-3-shared-login-and-the-end-address) describes for each lane and mode.

The steps run in this order. Step 2 starts only after every sign-out frame of step 1 has answered or run out of time, and step 3 starts only after step 2 has answered or run out of time. Within step 1 every sign-out frame works at the same time, except the sign-out frame of the Notebooks hub, which gets its start message only after the sign-out frames of the user's notebook servers have answered (see [Timings](#timings)). While step 1 runs, the shared login must still be valid, because each request of the sign-out page passes the edge's check of the shared login. The shell calls `location.replace` at most 5 s after the click, or at most 17 s when the host list has a Notebooks entry (see [Timings](#timings)).

Two results of Sign out are visible to the user. Sign out removes all browser storage of each app host, so text that the user typed in an app and the app kept only in the browser is lost; the launchpad shows no warning before Sign out. Sign out also stops the user's notebook servers, because JupyterHub's setting `hub.shutdownOnLogout` is `true` (Scout's Ansible template `ansible/roles/jupyter/templates/values.yaml.j2` sets the value).

### Step 1: App Logins

**Chips and recipes.** A **chip** is one entry of the launchpad catalog: one tile that opens one app (the catalog guide is `docs/source/customize/launchpad-chips.md`). A **recipe** is the launchpad's own description of one app's logout: the logout call's method and path, the probe's path and the probe's signed-out answer (or no probe), and the flag `deletesLoadBalancerCookies`. A **probe** is a request whose answer shows whether the app still knows the user. The chip field `signOut` names a recipe. The recipes live in `launchpad/src/lib/signout/recipes.ts`. The Helm value `auth.signOutEdge` (`on-prem` or `aws`, default `on-prem`; any other value stops the Helm render) picks the AWS form of the Analytics recipe `superset`. The `report-viewer` recipe has one form, which works on AWS only.

**Host list.** The launchpad's server builds the **host list** (`launchpad/src/lib/signout/hosts.ts`) and gives the host list to the shell as a prop from the layout file `launchpad/src/app/(shell)/layout.tsx`. The host list holds entries `{host, recipe}`, one for each of these:

- each chip that has a valid `link.subdomain` and a valid `signOut` value and whose field `enabled` is not `false`. The entry's host is the chip's `link.subdomain` on `{server_hostname}`. The chip's `audience`, `users` and `roles` do not matter: a chip that the user cannot see still gets a sign-out frame. A chip that the catalog validation skips (for example for an invalid `audience`, `users` or `roles`) still gets its sign-out frame, so a typo in a chip's other fields does not leave that app signed in.
- each item of the Helm value `auth.signOutHosts` (the environment variable `SCOUT_SIGNOUT_HOSTS` of the launchpad, a list of `{label, signOut}`, empty by default). The entry's host is `<label>.{server_hostname}`.

When two entries name the same host, the shell gets only the first one; chip entries come before `auth.signOutHosts` entries.

What the launchpad does with a wrong value:

- A chip's `signOut` value that names no recipe: the chip stays, without the field and without a sign-out frame, and the catalog diagnostics (the launchpad's list of catalog problems, shown to launchpad admins on the page and in the launchpad's log) get the entry `invalid signOut (...); default used` (the field has no default value: "default used" here means that the chip has no `signOut`).
- `signOut` on a chip whose link is a `path` or `url`: the chip stays, without the field and without a sign-out frame, and the catalog diagnostics get the entry `signOut needs link.subdomain; ignored`.
- A chip without `signOut`: no sign-out frame and no diagnostic.
- An `auth.signOutHosts` item with a label that is not a host label, or with a `signOut` value that names no recipe: no sign-out frame for that item. The Helm chart passes the value to the launchpad as JSON in `SCOUT_SIGNOUT_HOSTS`; when that JSON is not a list, no item gets a sign-out frame. Each problem is a catalog diagnostic with the source `SCOUT_SIGNOUT_HOSTS` and the item's label as subject (`SCOUT_SIGNOUT_HOSTS[<index>]` when the label is not text): launchpad admins see it in the catalog problem panel on the page, and the launchpad's log shows it, like every catalog diagnostic, as a line `[catalog] SCOUT_SIGNOUT_HOSTS (<label>): ...` each time the launchpad reads the catalog again.

**Server list.** Notebooks user servers can run on hosts of their own (on-prem `<name>.jupyter.{server_hostname}`, where `<name>` is the JupyterHub user name). When an app frame on the Notebooks hub's host (an app frame is a frame that shows an app, not a sign-out frame) reports the message `scout:location` with a path under `/user/<name>/`, the shell stores that app frame's origin and path prefix in the **server list**, the `localStorage` key `scout:signout-servers` on the launchpad's host. Each server-list entry gets a sign-out frame on the stored origin; the shell never builds an origin from a host name or a user name. An entry leaves the server list only when its sign-out frame confirms; an entry whose sign-out frame does not confirm stays, and the next Sign out tries the entry again.

**Sign-out frames.** At the click, the shell covers the page with "Signing out…", removes every app frame from the launchpad's tab, and then creates one hidden sign-out frame `https://<host>/_scout/signout` per host-list entry and one per server-list entry. A server-list entry gets its own sign-out frame also when another sign-out frame loads the same origin. Every sign-out frame has `sandbox="allow-scripts allow-same-origin"`, whatever the chip's own `sandbox` field says.

**Serving the sign-out page.** The launchpad serves the sign-out page `/_scout/signout` and its script `/_scout/signout.js` with `Cache-Control: no-store`. The launchpad's handlers for these two paths have no login check and never answer 401. The sign-out page is the same HTML on every host and in every mode, at most 1,024 characters so that the same HTML fits an AWS load balancer's `fixed-response` rule, and loads its script from `https://<launchpad host>/_scout/signout.js`. When the launchpad serves the sign-out page, the launchpad sends `Content-Security-Policy: default-src 'none'; script-src https://<launchpad host>; connect-src 'self'; frame-ancestors https://<launchpad host>` and no `X-Frame-Options` (`launchpad/src/lib/signout/page.ts`, `launchpad/next.config.ts`); every other launchpad page keeps `X-Frame-Options: DENY`. A request for `/_scout/signout` on an app host reaches the sign-out page in one of two ways:

- **On-prem**: the Traefik `IngressRoute` `launchpad-signout` (`helm/launchpad/templates/signout-route.yaml`, deployed when `signoutRoute.enabled` is `true`) in the launchpad's namespace sends `GET /_scout/signout` (exact path) to the launchpad. The IngressRoute matches every single-label host under `{server_hostname}` (one DNS label before `{server_hostname}`) and every `<name>.jupyter.{server_hostname}` host, except Keycloak's host and oauth2-proxy's host, which keep their own routes. The IngressRoute has a priority above 10000 (Helm value `signoutRoute.priority`, default 10001), so the IngressRoute wins over each app's own route and over the `open-in-launchpad` route of priority 10000, both for the sign-out frame's page load and for the `fetch` requests of the sign-out page's script. A request first passes the Middleware `launchpad-signout-auth` (Traefik forwardAuth to oauth2-proxy at the Helm value `signoutRoute.authAddress`), so a request without a shared login gets a plain 401. Then the Middleware `launchpad-signout-strip-cookie` removes the `Cookie` header, so the launchpad receives no cookie of the app host. The IngressRoute has no `oauth2-proxy-error` (see [The 401 Rule](#the-401-rule)). The other Helm values of the IngressRoute are `signoutRoute.host` (the launchpad's host; empty means the first `ingress.hosts` entry) and `signoutRoute.priority`.
- **AWS**: the load balancer answers `/_scout/signout` itself with a `fixed-response` rule (`text/html`, the sign-out page). Scout's own AWS Ingresses for Analytics (`superset-alb`) and the Orchestrator (`temporal-alb`) carry the rule. A site adds the same rule to each app Ingress that the site deploys itself (`deploy/README.md`, section "Sign-out page rule on aws app Ingresses"). The load balancer's OIDC check also guards a `fixed-response` rule, so the sign-out page loads only while the host's shared login is valid. The page in the rule is a copy of the HTML that the launchpad serves; no Content-Security-Policy header comes with that copy in the rule, because a `fixed-response` rule sends no custom headers. The unit test "AWS rules carry the page" (`launchpad/src/lib/signout/page.test.ts`) fails when a rule's copy differs from the HTML that `page.ts` builds.

**Messages.** The shell and each sign-out frame talk with `postMessage`:

1. The script `signout.js` takes the launchpad's origin from the script's own address (`document.currentScript.src`). The script does nothing when the sign-out page is not in a frame (`window.parent === window`). Otherwise the script removes the query and the fragment from the sign-out page's address with `history.replaceState`, and posts `{ type: 'scout:signout-ready' }` to `window.parent`, with the launchpad's origin as target, never `*`.
2. The shell gives each sign-out frame its own nonce (`crypto.randomUUID()`), accepts `scout:signout-ready` only from that sign-out frame's window and that host's origin, and posts the start message `{ type: 'scout:sign-out', nonce, recipe }` only to that window and origin. The Notebooks hub's sign-out frame gets the start message later (see [Timings](#timings)).
3. The script acts only on one `scout:sign-out` message with a nonce, whose `event.origin` is the launchpad's origin and whose `event.source` is `window.parent`.
4. The script answers `{ type: 'scout:signed-out', nonce, ok }` to the launchpad's origin. The shell accepts one answer per sign-out frame, from the same window and origin, with the same nonce, and ignores a second answer.

**What the sign-out page does on its host**, after the start message, in this order:

1. **Path check.** The script accepts the recipe's paths only when each path starts with one `/` and holds no `//` and no `\`. When a path fails the check, the script sends no request and answers `ok: false`. Every request uses `fetch(path, { redirect: 'manual', credentials: 'same-origin' })`, so the script never follows a redirect. A **redirect** below means a `fetch` answer of type `opaqueredirect`.
2. **First check:** `GET /_scout/signout`.
3. **Logout call:** the recipe's logout request.
4. **Removal:** the script removes `localStorage`, `sessionStorage`, every IndexedDB database, every Cache Storage entry and every service-worker registration of the host, and expires each cookie that `document.cookie` shows, with `Path=/` and no `Domain` attribute, and on an `https` page with `Secure` too (without `Secure` a browser keeps a `__Secure-` or `__Host-` cookie). The script then reads `document.cookie` again and logs how many cookies are left; a `__Host-` cookie left counts as a failed removal, because a `__Host-` cookie never belongs to a parent domain. A browser that cannot list its IndexedDB databases (`indexedDB.databases()` is missing, as in Firefox before 126) gets the log line `indexedDB unlisted` and a failed removal; the other removals still run. Because the script never sets a `Domain` attribute, a cookie of the parent domain stays; on-prem the shared-login cookie is such a cookie, and step 3 ends the shared-login cookie. `document.cookie` does not show `HttpOnly` cookies; the app's own logout call is what ends an `HttpOnly` login cookie.
5. **Probe:** the recipe's probe, if the recipe has one.
6. **Second check:** `GET /_scout/signout` again.
7. **Result.** A sign-out frame **confirms** when its answer has `ok: true`. `ok` is `true` only when the condition below holds and no removal of item 4 threw an error:
   - A recipe with `deletesLoadBalancerCookies` (Analytics and Report Viewer on AWS): the first check answered 200 and the second check a redirect, which shows that the load balancer no longer lets this host's requests through.
   - A recipe with a probe: the second check answered 200 (the shared login still lets requests through) and the probe gave the recipe's signed-out answer.
   - A recipe without a probe and without `deletesLoadBalancerCookies` (the Orchestrator's): the second check answered 200 and the logout call got any HTTP answer.

The script logs each step's HTTP status to the browser console of the sign-out frame as `[scout-signout-frame] <step> <status>`, never a response body. The shell logs one console line per sign-out frame: `[scout-signout] <host> <result> <ms>`, where `<ms>` is the time since the click in milliseconds and `<result>` is one of:

- `confirmed`: the sign-out frame answered `ok: true`.
- `not-confirmed`: the sign-out frame answered `ok: false`: the sign-out page ran, but the logout could not be shown to have worked.
- `no-answer`: no answer in time; the sign-out page did not load on that host (for example no rule for `/_scout/signout`, or the app host is down) or did not finish.

**The Orchestrator's weaker confirmation.** The Orchestrator (Temporal UI) has no known probe. The `temporal-ui` recipe therefore has no probe: the sign-out frame confirms when the logout call `GET /auth/logout` got an HTTP answer and the removal of item 4 threw no error. The removal deletes all of the host's `localStorage`, which holds Temporal UI's stored login (the `localStorage` key `AuthUser`). The confirmation shows that the browser holds no Orchestrator login any more; the confirmation does not show that the Orchestrator's server ended its own session.

### Recipes per App

Each value of the chip field `signOut` names one recipe. "200 → redirect" means the probe answers 200 while the user is signed in and a redirect once the user is signed out.

| App | `signOut` | Logout call | Probe: signed in → signed out |
|---|---|---|---|
| Chat (Open WebUI) | `open-webui` | `POST /api/v1/auths/signout` | `GET /api/v1/auths/`: 200 → 401. Chat's `/api/` route has no `oauth2-proxy-error`. |
| Analytics (Superset), on-prem | `superset` | `GET /logout/` | `GET /superset/welcome/`: 200 → redirect |
| Analytics (Superset), AWS | `superset` | `GET /logout/`; on AWS Superset's logout also expires the host's `AWSELBAuthSessionCookie-0..3` (Superset setting `SCOUT_LOGOUT_EXPIRE_COOKIES`, set in `deploy/base/superset/server/edge.yaml`) | none: the load-balancer condition (`deletesLoadBalancerCookies`) |
| Monitor (Grafana) | `grafana` | `GET /logout` | `GET /`: 200 → redirect |
| Orchestrator (Temporal UI) | `temporal-ui` | `GET /auth/logout` | none: the weaker confirmation above |
| XNAT | `xnat` | `GET /app/action/LogoutUser` | `GET /app/template/Index.vm`: 200 → redirect. Signed out, XNAT's page and API addresses answer redirects, never 401. |
| Notebooks hub (JupyterHub) | `jupyterhub` | `GET /hub/logout`, which stops the user's servers | `GET /hub/home`: 200 → redirect |
| Notebooks user server | none: from the server list | `GET <prefix>logout` on the server's stored origin, prefix `/user/<name>/` | `GET <prefix>tree`: 200 → redirect |
| Data Explorer | `data-explorer` | `POST /auth/logout`: Data Explorer deletes its cookie `data_explorer_session` and its server-side cached token, refuses a request whose `Sec-Fetch-Site` is present and not `same-origin`, and answers 204 also with nobody signed in | `GET /api/me`: 200 → 440 (Data Explorer's own "sign in again" status) |
| Report Viewer, AWS only | `report-viewer`, only through `auth.signOutHosts` | `POST /_scout/expire-edge`: Report Viewer expires its host's `AWSELBAuthSessionCookie-0..3` and answers 204 when Report Viewer's setting `forwarded_token_header` is set (AWS), and 404 when that setting is empty (on-prem) | none: the load-balancer condition (`deletesLoadBalancerCookies`) |
| Lake (MinIO console) | `minio` | `POST /api/v1/logout` | `GET /api/v1/session`: 200 → 401, whether the console login came from Keycloak or from a user name and password. Lake's `/api/` route has no `oauth2-proxy-error`. |

Scout's own chips set `signOut` in both lanes: Analytics `superset`, Notebooks `jupyterhub`, Monitor `grafana`, Chat `open-webui`, the Orchestrator `temporal-ui`, XNAT `xnat`, Data Explorer `data-explorer`, Lake `minio`. Report Viewer has no chip of its own, so Report Viewer gets a sign-out frame only through `auth.signOutHosts`, and an AWS site adds the item `{label: report-viewer, signOut: report-viewer}` itself. On-prem Report Viewer needs no sign-out frame: Report Viewer reads the user from the shared login, and step 3 ends the shared login. An on-prem site that still lists Report Viewer in `auth.signOutHosts` gets a sign-out frame whose logout call answers 404 and that never confirms (`not-confirmed`); the rest of Sign out runs as usual.

This design does not change the apps' own Sign out menus or the addresses those menus go to. Each app's own Sign out menu still ends that app's login; what else the menu ends differs per app and is outside this section.

### The 401 Rule

**Rule: no request of the sign-out page may reach a route where a 401 answer passes through the `oauth2-proxy-error` middleware.** `oauth2-proxy-error` (the on-prem Traefik middleware of [Middleware Stack](#middleware-stack)) turns a 401 into oauth2-proxy's sign-in page, and serving that sign-in page deletes the shared-login cookie. A request of one sign-out frame that met `oauth2-proxy-error` would end the shared login in the middle of step 1. Every sign-out frame that sends its second check after that moment would then not confirm, because the second check needs a valid shared login.

Every request of the sign-out page on-prem follows the rule, except one request not yet measured (the last item):

- `/_scout/signout` goes through the IngressRoute `launchpad-signout`, which has forwardAuth only, no `oauth2-proxy-error`.
- `/_scout/signout.js` loads from the launchpad's host with the still-valid shared login, and the launchpad's handler never answers 401.
- The probes answer redirects, 440 (Data Explorer) or 401 on a route without `oauth2-proxy-error` (Chat's and Lake's `/api/` routes).
- The logout calls of Superset, Grafana, XNAT, JupyterHub and the user servers answer redirects; Data Explorer's logout call answers 204; Chat's and Lake's logout calls go to their `/api/` routes without `oauth2-proxy-error`. The answer of the Orchestrator's logout call `GET /auth/logout` has not been measured; a 401 there would break the rule.

A new recipe must keep the rule: a logout call or probe that can answer 401 needs a route without `oauth2-proxy-error`.

### Step 2: Keycloak Login

The shell calls `POST /api/signout` only after every sign-out frame, the hub's included, has answered or run out of time. The shell sends no other request to the launchpad's host between that call and `location.replace`.

The route `launchpad/src/app/api/signout/route.ts` on the launchpad's server:

1. Answers 403 unless the request comes from the launchpad's own origin: when the header `Sec-Fetch-Site` is present, the header must be `same-origin`; when `Sec-Fetch-Site` is absent, the header `Origin` must be the launchpad's origin (a request with neither header gets 403).
2. When the launchpad login holds a refresh token, calls Keycloak's OIDC logout endpoint with that refresh token (Keycloak's logout with a refresh token, as the Keycloak client `launchpad`), with a time-out of 1.5 s.
3. Answers `{ redirectUrl: <end address>, keycloak }`, where `keycloak` is `ended` for a 2xx answer from Keycloak, `not-ended` for any other status, a network error or the time-out, and `no-login` when the launchpad login holds no refresh token.
4. Whatever Keycloak answered, deletes the next-auth session cookie (and its chunks: next-auth splits a large cookie into several cookies), the next-auth CSRF and callback cookies, and the launchpad host's `AWSELBAuthSessionCookie-0..3`. The answer carries `Cache-Control: no-store`.
5. Logs one line `signout keycloak=<ended|not-ended|no-login> status=<n>`, never a token.

The route also accepts the request of a launchpad tab loaded before the upgrade to the Scout release with sign-out frames (a `POST` without body and without `Content-Type`) and keeps the answer field `redirectUrl`, so such a tab still reaches the end address. Such a tab calls next-auth's `signOut` before `POST /api/signout`; next-auth's `events.signOut` handler (`launchpad/src/lib/auth.ts`) ends the Keycloak login with the refresh token held in the next-auth session, with the same 1.5 s time-out.

**Keycloak's confirmation page.** The end address names a `client_id` but carries no `id_token_hint`. Keycloak shows its page "Do you want to log out?" for every logout request without `id_token_hint`, even when the Keycloak login has already ended: an AWS site logged `signout keycloak=ended status=204` and the page appeared all the same, and a request without cookies gets the page too. The page therefore appears on every Sign out where the end address goes through Keycloak's logout (every lane and mode). By then step 2 has normally ended the Keycloak login, so the click on **Logout** changes nothing. When step 2 did not end the login (it answered `not-ended`, which does not prove that the login lives, because after a time-out Keycloak may have ended it all the same; or the launchpad answered with a 5xx; or it gave no answer within the shell's 3 s), the click on **Logout** ends that Keycloak login. Passing `id_token_hint` in the end address would remove the page; that is a follow-up, not part of this design.

### Step 3: Shared Login and the End Address

The shell waits at most 3 s for the answer of `POST /api/signout`. The shell then calls `location.replace` with the `redirectUrl` of the answer, or, when no usable answer came (an error status or no answer), with the end address that the launchpad's server gave the shell as a prop when the page loaded. The shell never goes to `/` and does not call next-auth's `signOut`.

The end address is the launchpad's Helm value `auth.oauth2ProxySignOutUrl`, which holds Keycloak's logout address despite the value's name:

| Lane and mode | End address | Where the browser ends |
|---|---|---|
| Ansible lane | the Ansible variable `launchpad_signout_url`: Keycloak's logout address with `client_id=launchpad` and `post_logout_redirect_uri` set to oauth2-proxy's `/oauth2/sign_out` address (that address alone is the Ansible variable `oauth2_proxy_signout_url`) | oauth2-proxy's `/oauth2/sign_out` deletes the shared-login cookie, which ends the shared login on every host; the browser ends on oauth2-proxy's sign-in page with its sign-in button |
| Artifact lane, mode `on-prem` | the same address, in the ConfigMap `launchpad-edge-on-prem` (`deploy/base/launchpad/edge.yaml`) | the same as the Ansible lane |
| Artifact lane, mode `aws` | Keycloak's logout address with `client_id=oauth2-proxy` (the Keycloak client of the load balancer) and no `post_logout_redirect_uri`, in the ConfigMap `launchpad-edge-aws` (`deploy/base/launchpad/edge.yaml`) | Keycloak's signed-out page; no new sign-in starts |

The realm's `launchpad` client lists oauth2-proxy's `/oauth2/sign_out` in its client attribute `post.logout.redirect.uris` (`helm/keycloak-config-cli/files/scout-realm.json`), so Keycloak accepts the on-prem end address.

On AWS each host keeps its own load-balancer cookies. The answer of step 2 deletes the launchpad host's load-balancer cookies, so the launchpad's host asks for a sign-in at once. In step 1 the Analytics and Report Viewer recipes delete their own hosts' load-balancer cookies. The load-balancer cookies of every other app host stay; see the first row of [Not Covered](#not-covered) for how long.

**Back button.** Every launchpad page sends `Cache-Control: no-store`, and on a `pageshow` event with `persisted` (a page restored from the browser's back-forward cache) the launchpad reloads, so Back after Sign out shows no launchpad page of the signed-out user.

### Timings

All times count from the click. The shell creates every sign-out frame at the click. Each sign-out frame loads the sign-out page and sends `scout:signout-ready`; the shell then sends that sign-out frame its start message `scout:sign-out`, except the hub's sign-out frame (below). The values are constants in `launchpad/src/lib/signout/timings.ts`.

| Timing | Value |
|---|---|
| `scout:signout-ready` and the answer `scout:signed-out`, every sign-out frame but the hub's (user-server frames included) | both within 2 s of the click |
| `scout:signout-ready` of the hub's sign-out frame | within 2 s of the click |
| Start message of the hub's sign-out frame | when every user-server frame has a result, at 2 s at the latest |
| Answer of the hub's sign-out frame | within 12 s of its start message (JupyterHub stops the user's servers first, which may take up to 10 s) |
| Launchpad server's Keycloak time-out (step 2) | 1.5 s: a Keycloak call without an answer by then gives `not-ended` |
| Shell's wait for the answer of step 2 | 3 s: covers a launchpad that does not answer at all |
| `location.replace` called | at most 2 + 3 = 5 s after the click; with a Notebooks entry in the host list at most 2 + 12 + 3 = 17 s |

A sign-out frame without `scout:signout-ready` or without an answer in time counts as `no-answer`, and the shell goes on. The shell waits longer than the server's Keycloak time-out, so the answer of step 2 and its cookie deletions reach the browser before `location.replace`.

### The Upstream Identity Provider

Keycloak can sign users in through an **upstream identity provider**, an outside sign-in service such as GitHub or Microsoft Entra ID. The setting `keycloak_default_provider` (an Ansible variable with the default `github`; in the artifact lane a required site value) names the provider that Keycloak sends every sign-in to; with the value `''`, Keycloak shows its own sign-in page, where the user can still pick a provider.

Sign out cannot end the user's login at the provider. While the provider's login lives in the browser, a later sign-in through that provider in the same browser may finish without a password. This matters on a shared computer. Users see no notice about this: Keycloak's signed-out page says only "You are signed out." and oauth2-proxy's sign-in page says nothing about it. Tell the users of a shared computer to sign out of the provider (GitHub, Entra ID) too, or set `keycloak_default_provider: ''`. With that value Keycloak shows its sign-in page first at the next sign-in, but the provider's own login still lives. The section [Inventory Variables](#inventory-variables) describes the setting. The launchpad chip guide (`docs/source/customize/launchpad-chips.md`) repeats this.

### Edge Cases and Failures

| Case | What happens |
|---|---|
| A sign-out frame never sends `scout:signout-ready`, or never answers (app down, slow, or no sign-out page on that host) | After its time the sign-out frame counts as `no-answer`, and the shell goes on. The app keeps the user's app login until the app's own limit (see [Not Covered](#not-covered)). |
| A sign-out frame answers `ok: false` | The console line says `not-confirmed`; the shell goes on. |
| The Notebooks hub never answers | The shell starts step 2 at most 12 s after the hub frame's start message. |
| A server-list entry's sign-out frame does not confirm | The entry stays in the server list, and the next Sign out loads a sign-out frame for the entry again. |
| A message from another window, another origin, or with a wrong nonce, or a second answer of one sign-out frame | The shell ignores the message. The script ignores a start message that is not from `window.parent` and the launchpad's origin. |
| A recipe path that does not start with one `/`, or holds `//` or `\` | The script sends no request and answers `ok: false`. |
| The sign-out page opened outside a frame | The script does nothing. |
| An unknown `signOut` value on a chip, or `signOut` on a chip without `link.subdomain` | The chip stays without the field; a catalog diagnostic names the chip id; no sign-out frame. |
| An `auth.signOutHosts` item with a bad label or an unknown value | A catalog diagnostic names the item's label (shown to launchpad admins on the page and in the launchpad's log as `[catalog] SCOUT_SIGNOUT_HOSTS (<label>): ...`); no sign-out frame for the item. |
| A chip that the catalog validation skips (for example for an invalid `audience`, `users` or `roles`) | The chip still gets its sign-out frame when its `link.subdomain` and `signOut` are valid and `enabled` is not `false`. |
| Keycloak does not answer step 2 within 1.5 s, or answers an error | `not-ended`; at the end address Keycloak shows "Do you want to log out?" (as on every Sign out), and the user's click on **Logout** ends a Keycloak login that still lives. |
| The launchpad does not answer `POST /api/signout` within 3 s, or answers 5xx | The shell calls `location.replace` with the end address from the page's prop; Keycloak shows "Do you want to log out?" and the click on **Logout** ends a Keycloak login that still lives. |
| A cross-site request to `POST /api/signout` | 403; nothing ends. |
| A launchpad tab loaded before the upgrade | next-auth's `events.signOut` ends the Keycloak login; the route keeps `redirectUrl`, so the tab reaches the end address. Step 1 does not run in such a tab. |
| A request of the sign-out page without a shared login (on-prem) | The IngressRoute `launchpad-signout` answers a plain 401; the shared login stays as the shared login was. |
| On-prem, a site lists Report Viewer in `auth.signOutHosts` | Report Viewer's logout call answers 404 and the sign-out frame never confirms; the other steps run. |
| An app in another tab writes its login back after the removal | Possible while that tab stays open; see [Not Covered](#not-covered). |
| The user presses Back after Sign out | The launchpad reloads instead of showing a cached page. |
| Rollback to an earlier Scout release | The earlier release has no sign-out page. AWS `fixed-response` rules may stay: the sign-out page does nothing without the shell's start message. |

### Not Covered

| Case | Reason and limit |
|---|---|
| Every Sign out on AWS: the load-balancer cookies of app hosts other than Analytics and Report Viewer | The cookies keep the shared login on those hosts. The realm's access-token lifespan is 300 s (`accessTokenLifespan` in `scout-realm.json`); whether the load balancer checks the login with Keycloak again after 300 s has not been verified. If the load balancer does not, the cookies last up to the load balancer's session time-out, 28,800 s (8 hours; the Ingress annotation `alb.ingress.kubernetes.io/auth-session-timeout`). For an app with its own app login, the load-balancer cookie only lets requests through: the app login has ended in step 1 or, if not, lasts until the app's own limit (next row). Report Viewer reads the user from the load-balancer login, so Report Viewer's recipe deletes the load-balancer cookies of Report Viewer's host. |
| An app that is down, or does not answer in time | The app may keep the user's app login until the app's own limit. Analytics, Monitor, Chat and XNAT: up to 8 hours, because Scout sets the limit of their own app logins to 28,800 s (the Ansible variable `keycloak_token_lifespan`). The Orchestrator and Lake: up to 8 hours, the access-token lifespan of their Keycloak clients (client attribute `access.token.lifespan` in `scout-realm.json`, which Scout sets to the realm's SSO session length, 28,800 s by default). The Notebooks hub: about 60 s (JupyterHub setting `auth_refresh_age`), with the user's servers still running. Data Explorer: until its access token expires, up to the realm's access-token lifespan `accessTokenLifespan`, 300 s by default. |
| A tab closed or crashed during Sign out | The steps that had not run do not run. Before step 2: the Keycloak login lives on, as in the row "Leaving the computer without Sign out". After step 2 on-prem: Report Viewer still accepts the user until oauth2-proxy next refreshes its cookie with Keycloak (oauth2-proxy setting `cookie_refresh`, 240 s) and the refresh fails. On AWS the row "Every Sign out on AWS" applies. |
| Leaving the computer without Sign out | The user's Keycloak login and app logins stay for up to 8 hours (the realm settings `ssoSessionIdleTimeout` and `ssoSessionMaxLifespan`, both 28,800 s by default). |
| The apps' own Sign out menus | Unchanged by this design; each one ends that app's login. |
| An AWS site without the sign-out page rule on an app host | Step 1 does not reach that host: the shell still creates the sign-out frame, but the sign-out frame gets no sign-out page and counts as `no-answer`; that app keeps the user's app login as in the second row. Steps 2 and 3 still run; Keycloak's confirmation page appears as on every Sign out. |
| The upstream identity provider | Scout cannot end the provider's login; see [The Upstream Identity Provider](#the-upstream-identity-provider). Users see no notice. |
| Apps that are not Scout apps, and chips without `signOut` (Pluggable Apps, which a site installs into Scout, and a site's own apps) | No recipe, so no sign-out frame; the app login lasts until the app's own limit. |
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
