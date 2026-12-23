# ADR 0051: App Logins Follow the Scout Sign-in

**Date:** 2026-12
**Status:** Proposed
**Decision Owner:** TAG Team
**Supersedes:** the part of ADR 0039 that removed the groups mapper and `X-Auth-Request-Groups`
**Amends:** ADRs 0003, 0012, 0026, 0029, 0035 and 0042, each with a note that names ADR 0051

## Context

A user signs in to Scout once, through Keycloak. The **launchpad** is Scout's start page and shows
most apps inside a frame (ADR 0042). The **edge** checks every browser request: Traefik with
oauth2-proxy on-prem, an Application Load Balancer (ALB) on AWS.

Behind the edge, most apps keep an **app login** of their own. The edge only decides whether a user
may enter. An app also needs to know who the user is and which roles the user has, so the app asks
Keycloak itself and remembers the answer (ADR 0003), usually in a cookie. Each app sets its own lifetime
for its app login, separate from the Scout sign-in. Scout wants one rule for all apps: an app login is
valid only while it matches the current Scout sign-in.

Requirements:

1. An app answers only for the **current sign-in**: the user signed in to Scout in this browser, with
   that user's Keycloak groups. Section Consequences lists the exceptions.
2. After Sign out, or when another user signs in, an app stops answering for the old user at the next
   request.
3. When a Keycloak group changes or the Keycloak session ends, an app follows within 5 minutes. The
   user does not have to sign out and in again. Scout's access tokens have the same delay.
4. When Scout replaces an app login, the user does not have to sign in again, as long as the browser stays
   open and the Keycloak session is alive.
5. For a request that matches the current sign-in, the check adds no Keycloak call, except once a
   minute per Keycloak session and guard replica on AWS.
6. One rule covers every app, on-prem and on AWS, with as few new services as possible.
7. Requirement 1 also holds when a user edits, copies or restores cookies in the browser.

## Decision

On every app request, Scout compares the user and groups that the app login was made for with the
user and groups of the current sign-in. When they differ, Scout discards the app login, and the app
signs the current user in through Keycloak without a password.

### The guard

The **guard** (`app-login-guard`) is one small new service, a proxy between the edge and the apps. The guard does not
sign users in and does not decide roles. The code of the apps does not change.

```
On-prem:  browser → Traefik (oauth2-proxy check) → guard → app
AWS:      browser → ALB (OIDC login)             → guard → app
```

The guard runs in one namespace, `scout-core`. An Ingress can name only a Service in its own
namespace, so each app gets a new Ingress there, and the app's own Ingress is removed. The
guard answers 403 for an app without an entry in the guard's configuration. The ALB keeps TLS, the OIDC login
and the deep-link rules, which open a service's page inside the launchpad (ADR 0042).

The guard trusts the edge's headers. On-prem, a NetworkPolicy therefore lets only Traefik reach the guard. On AWS,
the guard refuses a request without a valid signature of the ALB (`x-amzn-oidc-data`). Health checks and metrics have a
separate port, which serves no app, needs no signature, and admits the load balancer's health check and Prometheus. The apps get no
new NetworkPolicies; an app that already has one admits the guard instead of Traefik. XNAT's bearer-token route
(ADR 0026) does not pass through the guard, because that route drops all cookies.

### Sealed cookies

A **sealed cookie** is an app's cookie that the guard has encrypted together with its **owner**. The owner is the
user who was signed in when the app set the cookie: the Keycloak user ID and a hash of the user's groups. The hash
keeps the cookie small, and the guard only needs to know whether the groups changed. The sealed cookie also names the
app host, so the cookie works only for that app, and holds the cookie's Path and Domain, so the guard can delete the cookie.

```
Grafana answers:   grafana_session = abc123
Browser stores:    grafana_session = <encrypted: abc123, Alice, groups hash, grafana host>
Next request:      the owner matches the current sign-in, so Grafana receives abc123
```

- The guard's configuration has two lists of cookies for each app. The guard seals the **login cookies**. The guard does
  not touch the **unsealed cookies**, because the app does not accept them as a sign-in.
- The second list exists so that the guard can recognize an unknown cookie, for example after an app upgrade. An unknown
  cookie can be a new login cookie, so the guard seals the cookie and raises an alert, until someone adds the cookie to
  one of the lists.
- The guard removes a cookie from the request when the cookie is not listed as unsealed, and is not
  sealed or cannot be decrypted.
- On each app host, the guard also sets an **owner marker**: a sealed cookie that holds no app cookie, only the owner.
  The owner marker covers app logins in browser storage, and gives no access. The owner marker stays in the
  browser for 400 days, because browser storage also outlives the sign-in.
- The guard uses AES-256-GCM, with a list of keys in a Kubernetes Secret and a separate derived key per host and kind
  of cookie. A new key first reaches every replica, and only then seals cookies, so a key change does
  not interrupt open work. On a page load, the guard seals the owner marker again with the newest key. An old key
  stays for reading only. When an old key is removed, a user loses, once, the browser
  storage of each app that the user has not opened since the key change.
  A sealed app cookie is too old for a page load 8 hours after the app login started, and for any other request
  after 16 hours. A user who signs in again shortly before the 8 hours can then still save open work.
- The guard needs no database, because the owner is inside the cookie.

A **page load** is a request for a whole page, also inside a frame. A **background request** is a
request that a page's script sends.

| Case | Page load | Background request, form POST, new WebSocket |
|---|---|---|
| The owner marker and every sealed cookie name the current sign-in | pass | pass |
| The owner marker is missing or cannot be decrypted, or the owner marker or a sealed cookie names another owner, or a sealed app cookie is too old | discard the app login (a single wrong cookie: see below) | 409 |
| AWS: nobody signed in | redirect to the Scout sign-in; 440 inside a launchpad frame | 440 |

When the owner marker names the current sign-in and only one sealed cookie does not, a page load loses just that
cookie, and the app login stays.

409 tells the page that the app login belongs to another user or other groups. 440 tells the page that nobody is
signed in; the launchpad already uses 440 for that.

**Discarding an app login.** The guard sends the page load to the app without the sealed cookies, so
the app starts a new sign-in. In the answer, the guard expires the old sealed cookies and sets a new owner
marker. When the old owner marker names another user, is missing or cannot be decrypted, the guard also clears
the host's browser storage and browser cache (`Clear-Site-Data: "cache", "storage"`). For the same user, after a
group change or after 8 hours, the storage stays, so the user keeps an app's preferences and drafts. The
exception is an app with the rule **check** (below): its login is in the storage, so every discard clears the storage.

**Browser cache.** The guard sets `Cache-Control: no-store` on every page, and on every answer that the app marks
as `private` or sends without a caching rule. Any other answer gets `no-cache`, unless the app marks the answer
as `public` or `immutable`. The browser then asks the guard before showing a stored answer.

**Headers that carry a login.** The guard removes `Authorization` and `x-api-key`, which also stops API
keys that a browser request sends in these headers. An app's entry can change this rule to:

- **check**: the guard verifies the Keycloak token in the header, and answers 409 when the token names
  another user or other groups. The guard removes a header whose token is expired or invalid;
- **pass**: only for a header that the edge itself sets.

**Open connections.** While a WebSocket or a streamed answer is open, the guard checks the current
sign-in every minute, with the cookies from the request that opened the connection. The guard closes the
connection when the user or groups differ, when nobody is signed in, or after 5 minutes without an
answer from oauth2-proxy or Keycloak.

**401 on-prem.** The guard never answers 401, because the `oauth2-proxy-error` middleware then ends the
sign-in for all of Scout. An app that answers 401 to a background request without an app login, such as
Grafana, needs those paths on a route without that middleware, as Chat (Open WebUI) and Lake (the MinIO
console) have today.

### Where the current sign-in comes from

- **On-prem, from oauth2-proxy**, in the headers `X-Auth-Request-User` and `X-Auth-Request-Groups`.
  oauth2-proxy renews both when a request arrives more than 4 minutes after the last renewal. The groups
  need the Keycloak mapper that ADR 0039 removed, for the ID token only. The guard ignores the `role:`
  entries that oauth2-proxy adds. The guard answers 403 when a header is missing. When no group is left, the groups
  are unknown, for example because the mapper is missing: the guard answers 503 and raises an alert, because every
  approved user has at least one group.
- **On AWS, from a new cookie `__Secure-scout-current-user`**, because the ALB keeps a separate login per host. The
  launchpad sets this signed cookie, with the Keycloak user ID and session ID, on every page it serves,
  and deletes the cookie at Sign out. Superset's own logout deletes
  the cookie too, and the guard passes this deletion and the ALB's own cookies unchanged. The guard reads the session and groups from Keycloak with a service
  account (role `view-users`) and caches the answer for 1 minute per Keycloak session. When an owner differs, the guard reads
  Keycloak again before discarding.
- **On AWS, the guard also checks the ALB's user**, because the ALB keeps its own login per host, and Report
  Viewer in mode `aws`, once it has an AWS route, reads the user from the ALB's token (ADR 0029). When the signed header `x-amzn-oidc-data` names another user, a
  page load expires that host's ALB cookies and redirects once, so the ALB signs the current user in. Other
  requests get 409.

**The sign-in ends with the browser.** The Keycloak and launchpad cookies already do.

- The oauth2-proxy setting `cookie_expire` changes from `8h` to `0`, and `__Secure-scout-current-user` also ends with
  the browser. In an open browser, Keycloak still ends the session after 8 hours.
- With `0`, oauth2-proxy stores session records in Valkey without an expiry, so a scheduled job sets a limit
  of 24 hours on each record that has none.
- On-prem, the launchpad compares its own user with `X-Auth-Request-User` on each page load and in its
  session check every minute. When they differ, both sign-ins end and the user signs in again.

### Per app

The guard's configuration holds one entry per app. The entries are in the Scout repository, so every site uses
the same ones. A site sets the hosts and can add entries for its own apps. An exception that a site makes to
an entry needs a reason, and the guard reports the exception in a metric.

The table names the login cookies and the unsealed cookies found so far, in a local sign-in or in the source code. An
app can have no login cookie, one or several. The guard also seals the short-lived cookies that an app uses only during
its sign-in, such as Grafana's `oauth_state`; the table leaves these out. Two checks find a wrong
list. The guard does not start when a cookie is in both lists. An automatic test sends only the unsealed cookies to each
app, and fails when the app accepts them as a sign-in or sets a cookie that is in neither list. An app
without an app login relies on the Scout sign-in alone. The column AWS shows which apps `deploy/base/edge-aws` routes today. An app that gets an
AWS route later uses the same entry.

| App | Login cookies | Unsealed cookies | Extra rule | AWS |
|---|---|---|---|---|
| Analytics (Superset) | `session` | none found | none | yes |
| Orchestrator (Temporal UI) | `refresh` | `_csrf`, and `user0`, `user1`, …, which hand the Keycloak token to the page after the sign-in. Temporal's server ignores them, and the guard checks the token that the page sends | `Authorization` and `Authorization-Extras`: check, because the page keeps its token in browser storage. The `temporal` Keycloak client needs a groups mapper. Temporal starts its sign-in by itself only with the setting `TEMPORAL_AUTH_REDIRECT_TO_PROVIDER` | yes |
| Notebooks (JupyterHub) | `jupyterhub-hub-login`, and `jupyterhub-user-<name>` for each user server | `jupyterhub-session-id`, `_xsrf` | on-prem, each user server has its own host, so the entry needs a host pattern | no |
| Report Viewer | no app login | none found | on-prem, `Authorization`: pass (ADR 0039) | no |
| Monitor (Grafana) | `grafana_session` | `grafana_session_expiry` | none | no |
| Chat (Open WebUI 0.14.3) | `token`, `refresh_token`, `oauth_session_id`, `oauth_id_token` | none found | older versions keep a token in browser storage and do not fit | no |
| XNAT | `JSESSIONID` | `OPENID_AUTOLOGIN_TRIED`, `OPENID_NO_AUTOLOGIN`, `guest`, and six `SESSION_…` cookies for the timeout dialog of the page | refuse a session ID in the URL (`;jsessionid=`). With more than one replica, the guard must keep a browser on one replica, as Traefik's sticky cookie does today | no |
| Data Explorer | `data_explorer_session` | none found | none | no |
| Lake (MinIO console) | `token`, `idp-refresh-token` | none found | none | no |
| dcm4chee | the archive UI has no app login | none found | the management console gets no route (below) | no |

dcm4chee's management console uses the browser's own login prompt, which sends the login in the `Authorization`
header, and the guard cannot seal that login. The console therefore gets no route through the edge, and
administrators reach it with `kubectl port-forward`.

The launchpad has no guard, because the launchpad checks its own session. Orthanc, Harbor and Nexus are not
behind the Scout sign-in. A **Pluggable App** (an app that a site installs separately) adds its own entry. A
Pluggable App that keeps its app login in browser storage fits only when the app sends a Keycloak token.

### Failure cases

| Case | Result |
|---|---|
| Guard down | The edge answers 502 or 503 for every app. |
| Keycloak down | On AWS, the guard uses its last answer for up to 5 minutes, then answers 503. On-prem, oauth2-proxy decides, as today. |
| The guard cannot fetch the ALB's public key (AWS) | The guard keeps using the keys it has. For an unknown key, the guard answers 503 and raises an alert. The pods need outbound access to the AWS key endpoint. |
| A guard pod is replaced | The pod takes no new requests and lets open uploads and downloads finish, up to a fixed limit: Traefik's upload limit of 1 hour on-prem, the ALB's deregistration delay on AWS. WebSockets close, and the page connects again. |
| Encryption key lost | Every app signs its users in again, and the apps' browser storage is cleared. |
| Open page sends a background request after a change | 409 until a page of that app is loaded again, in any tab. A page with the rule **check** gets 409 until that page itself has a new token. Scout shows no notice of its own. |
| The user changes while an app's sign-in is under way | The app shows a sign-in error. Opening the app again works. |
| Keycloak has newer groups than the guard | The guard discards the app login once more when the guard sees the newer groups. Temporal's page gets 409 until then, for up to 5 minutes. |
| A sealed cookie exceeds the browser's limit of 4,096 bytes | The guard logs an error and shows an error page, instead of a sign-in loop. |
| The browser is set to reopen its last tabs | The browser can keep the cookies, so the user is still signed in after a restart. |

## Consequences

- A new app needs an entry in the guard's configuration, and its Ingress is in the guard's namespace.
- The guard is in the path of every app request, so the guard needs replicas, monitoring and a load test.
- Users sign in again after they close the browser.
- A group change discards every app login of that user. Text that is typed on an open page and not yet saved is lost
  at the reload. Browser storage stays, except for an app with the rule **check**.
- An app upgrade can change how the app keeps its login or its data, and the guard cannot detect every such change.
  Each upgrade must therefore pass an automatic test with two users in one browser. The test checks the unsealed cookies,
  browser storage, answers marked `public`, and service workers (scripts that can answer page loads inside the browser).
- An Ingress or a Traefik IngressRoute that points directly at an app skips the guard. A Kubernetes admission policy in the namespaces of Scout's
  apps therefore refuses such a route, except for a short list of exceptions, such as Keycloak, the launchpad and XNAT's bearer-token route.
- Not covered:
  - a person using the browser while another user is still signed in, and content already on the screen;
  - an old page of the previous user in another tab. After the next user opens the same app, requests from the old page
    run as the next user, so an unsaved edit can be saved under the next user's name. The old page gets no access
    as the previous user. An app with the rule **check** refuses such requests while the page sends the old token;
  - a copy of another user's Scout sign-in itself;
  - role changes that leave the user's groups the same;
  - the launchpad's own admin view and app tiles, which change at the next sign-in, as today (ADRs 0025 and
    0034). The delay affects only what the launchpad shows: Keycloak checks the group on each admin action;
  - an open connection, for up to about a minute after Sign out;
  - a group that a user has for less than 8 hours: an app login made in the first minutes can keep the role for
    up to 16 hours. Closing this gap would need a Keycloak service account on-prem;
  - a Keycloak session that belongs to another user than the current sign-in: an app login made then can
    belong to the Keycloak user. On-prem, the launchpad's comparison ends this state within a minute while
    its tab is visible;
  - a Pluggable App that keeps its own Ingress, until the app moves behind the guard;
  - a login that an app accepts in the URL, unless the app's entry refuses it, as for XNAT. JupyterHub accepts an
    API token in the URL of a WebSocket (`?token=`);
  - requests without a browser login (XNAT bearer tokens, S3, in-cluster calls).

## Alternatives considered

- **Clear the app logins at Sign out or sign-in** (by calling every app's logout). No new service. Rejected: one
  failed cleanup leaves the app login in place, and group changes are not covered.
- **One guard per app namespace.** Each app's Ingress could stay in place. Rejected: the apps are in six
  namespaces, so Scout would run six guards, each with its own copy of the encryption key, instead of one.
- **Label cookie.** The guard only answers yes or no to Traefik, and a separate signed cookie records the owner.
  App traffic then skips the guard on-prem. Rejected: the label is not tied to the login cookie, so requirement 7
  fails, and AWS needs a proxy anyway.
- **Sign the app's cookie instead of encrypting it.** Smaller cookies. Rejected: the app's own cookie value stays
  readable, and works on any route that skips the guard.
- **App cookies kept on the server.** As strong as sealed cookies, with small cookies in the browser. Rejected: every app request
  would depend on Valkey, which would also hold every app login.
- **Keycloak front-channel or back-channel logout.** Every app must implement the receiving side, and Keycloak does
  not announce group changes.
- **Apps take the user from the edge and keep no app login.** Several apps cannot (ADR 0003).
- **Shorter app sessions, or a check inside each app.** The first only shortens the delay. The second means a patch
  for every third-party app.
- **On AWS, Traefik or oauth2-proxy in front of the guard.** One login design for both edges. Rejected: one or two
  more services, and every AWS site would move to a new login.
- **On AWS, only the ALB's login as the current sign-in.** No launchpad cookie is needed. Rejected: the ALB
  keeps a login per host and checks that login with Keycloak only about every 5 minutes, so an app host could
  still name the previous user after another user signs in. Requirement 2 allows no delay for a change of user;
  the 5 minutes of requirement 3 apply only to the same user's groups and session.

## Related

- ADR 0003 (oauth2-proxy and app logins), ADR 0026 (XNAT), ADR 0029 (Report Viewer), ADR 0035 (modes `on-prem` and
  `aws`), ADR 0039 (groups mapper), ADR 0042 (launchpad frames)
