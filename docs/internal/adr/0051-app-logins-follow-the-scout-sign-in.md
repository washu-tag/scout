# ADR 0051: App Logins Follow the Scout Sign-in

**Date:** 2026-12
**Status:** Proposed
**Decision Owner:** TAG Team
**Amends:** ADRs 0035 and 0042, each with a note that names ADR 0051

## Context

A user signs in to Scout through Keycloak. The **Scout sign-in** is the session that starts then. The **launchpad** is
Scout's start page and shows the apps inside frames (ADR 0042). The **edge** is the proxy in front of Scout that checks
every browser request: Traefik with oauth2-proxy on-prem, an Application Load Balancer (ALB) on AWS. The edge and the
launchpad each keep a session of their own.

Behind the edge, most apps also keep an **app login**, usually in a cookie on the app's host (ADR 0003). Each app sets
its own lifetime for its app login, so an app login can stay in the browser after its Scout sign-in has ended. Scout
wants one rule for all apps: an app login does not outlive its Scout sign-in.

Requirements:

1. When a user opens an app from the launchpad, a bookmark or a link, the app uses the login of the user who is signed
   in to Scout now, never the login of an earlier user. An app signs the user in only when the user opens the app.
2. Requirement 1 also holds when the earlier user did not use Sign out, for example because the Scout sign-in expired or
   the browser was closed.
3. While the Scout sign-in lasts, opening an app does not ask the user to sign in again.
4. When Scout cannot remove an app login that may belong to another user, Scout shows a message and does not open that
   app until the removal succeeds. A failure for one app does not stop the other apps from opening.
5. Requirements 1 to 4 apply to every app that the launchpad opens, on-prem and on AWS.
6. The solution adds no new service and does not change the apps' code.

Section "Consequences" lists the cases that these requirements do not cover.

## Decision

The launchpad **clears** the app logins at Sign out, and before the launchpad signs a user in. To clear an app host
means to delete that host's cookies in the browser and, unless the host is a clean host of the current user (section
"When the launchpad clears"), that host's browser storage. The app then finds no app login and signs the current user in
through Keycloak, without a password.

### The clear route

A browser lets only an app's own host delete that host's cookies. Each app host therefore gets the **clear route**: the
path `/.scout/clear-login`, which the edge sends to the launchpad server instead of the app.

```
launchpad page in the browser  --POST-->  grafana.<scout host>/.scout/clear-login
                                          edge -> launchpad server
                               <--------  "delete these cookies"
hidden frame in that page      --GET--->  the same path: a small page that empties this host's browser storage
```

- **The call comes from the browser**, because only an answer to the browser can delete the browser's cookies. The
  launchpad's Content-Security-Policy gets `connect-src 'self' https://*.<scout host>`.
- **CORS.** The answer carries `Access-Control-Allow-Origin` with the launchpad's exact origin, from the launchpad's
  configuration, and `Access-Control-Allow-Credentials: true`. Without these headers the browser hides the answer, and
  the launchpad would count every clear as failed. The `POST` has no custom header, so the browser sends no preflight
  request.
- **Cookies.** The answer expires every cookie that the browser sent, with `Path=/` and `Secure`. A cookie that an app
  upgrade renames is therefore cleared too. The browser does not send a cookie whose path does not match the clear
  route, so a launchpad setting names each such login cookie with its path: JupyterHub's cookies and Chat's
  `refresh_token`. The launchpad also names the ALB's cookies, which the ALB may hold back.
- **Planted cookies.** A page on one host of the site can set a cookie for the whole site, and a clear cannot delete
  that cookie. Superset, Grafana and JupyterHub therefore use login cookies with a `__Host-` name, which no other host
  can set. For the other apps, a launchpad setting lists the login cookies. When a listed cookie still arrives after a
  clear, the clear of that host has failed: the app stays closed, unless its host is already a clean host of the user.
- **Browser storage.** Temporal keeps its login in the browser storage. For every host that is not a clean host of the
  current user (section "When the launchpad clears"), the launchpad page also loads the clear route in a hidden frame.
  The launchpad server answers that `GET` with a small page, whose script empties the host's browser storage and reports
  the result to the launchpad page. The clear counts only when the script reports success. The answer to the `POST` also
  carries `Clear-Site-Data: "cache", "storage"`, but that header is not enough: WebKit, the browser engine of Safari,
  does not empty the storage for that header in private windows
  ([WebKit bug 264852](https://bugs.webkit.org/show_bug.cgi?id=264852)). `Clear-Site-Data: "cookies"` is never sent,
  because a browser applies that value to the whole registered domain, which can hold websites outside Scout.
- **No sign-in check.** The route must also work when nobody is signed in. The launchpad server accepts a `POST`
  only when its `Origin` header is the launchpad, so another website cannot clear a user's app logins. Only the
  launchpad may show the page for the browser storage in a frame (`frame-ancestors`), and that page's script does
  nothing outside a frame.
- **Not on the hosts of Keycloak, oauth2-proxy or the launchpad.** oauth2-proxy's cookie belongs to the whole Scout
  domain, so the browser sends that cookie to app hosts too. The answer names only app hosts as cookie domain, never the
  whole Scout domain, and therefore does not delete the oauth2-proxy cookie.

**On-prem**, one Traefik IngressRoute in the launchpad's namespace covers all app hosts, including JupyterHub's hosts
per user. Its priority is above `open-in-launchpad`, the Traefik route that sends app links to the launchpad.

**On AWS**, the launchpad's namespace gets one Ingress per app host, without the OIDC login, for the clear route only.

- **One ALB group per app.** Both the app's Ingress and the launchpad's Ingress for that host must be on the same ALB,
  which an **ALB group** does. Each app gets an ALB of its own, because some settings of an ALB apply to all of its
  hosts, for example the Content-Security-Policy that Scout sets for Temporal.
  - On EKS Auto Mode, each app already has its own ALB, because EKS Auto Mode ignores the annotation
    `alb.ingress.kubernetes.io/group.name` that Scout's Ingresses set. EKS Auto Mode reads `group.name` only from the
    IngressClassParams, so each app host gets an IngressClass of its own. That change moves each app host once to a new
    ALB.
  - On standard EKS, that annotation puts the Ingresses of Keycloak, Superset and the launchpad on one shared ALB today.
    Temporal has its own ALB. The annotation gets one value per app host instead, which moves each app host once to a
    new ALB.
- **Rule order.** The clear route must come before the app's own rules. The launchpad's Ingress for the clear route
  therefore sets a lower `alb.ingress.kubernetes.io/group.order` than the app's Ingress. The EKS Auto Mode documentation
  does not mention this annotation, but a test on EKS Auto Mode showed that the ALB follows the annotation, also for
  Ingresses of two namespaces. Without the annotation, the app's rule can come first. Then every clear fails, and the
  launchpad opens no app that is not on a clean host.
- **ALB cookies.** The ALB keeps a login per host in the cookies `AWSELBAuthSessionCookie-0` to `-3`. The answer expires
  all four on the app host.
- **Cluster policies.** A site whose policy selects public Ingresses by the name of their IngressClass must add each new
  IngressClass to that policy before an Ingress uses the class. Otherwise the policy does not check that Ingress. The
  policy must also allow the launchpad's Ingresses for the clear route, which are public and have no login.
- An app host without such an Ingress cannot be cleared, so the launchpad does not open that host.

### When the launchpad clears

- **Before every sign-in of the launchpad.** The edge signs the user in first. When the browser then has no launchpad
  session, the launchpad clears every app host in its catalog (the list of apps, ADR 0034), also the hosts of apps that
  this user cannot see. Only then does the launchpad start its own sign-in, which needs no user input. When the browser
  closes during a clear, no launchpad session exists, so the next page load clears again.
- **The clear marker** is an encrypted `HttpOnly` cookie on the launchpad's host. The cookie holds the last user, the
  time of the last clear, and that user's **clean hosts**. A clean host is an app host whose cookies and browser storage
  were cleared for this user, so what the host holds now can be only this user's. When the user changes, the list starts
  empty. The launchpad opens no app while the marker is missing or names another user than the launchpad session, and
  clears first. The marker stays for 400 days, so the launchpad still knows months later whose browser storage remains.
- **When the edge and the launchpad name different users.** One of the two sessions can outlast the other, for example
  after a browser restart. The launchpad opens no app before it has compared the two users, and compares them again
  every minute. When they differ, both sessions end and the user signs in again, which clears the app hosts.
  - On-prem, the launchpad compares the username with `X-Auth-Request-Preferred-Username`, and ends both sessions with
    the launchpad's Sign out, which already ends the oauth2-proxy session.
  - On AWS, the launchpad compares the Keycloak user ID with `x-amzn-oidc-identity`. The launchpad server first expires
    the four ALB cookies on its own host, and then goes to Keycloak's logout. Without that step, the ALB would keep the
    old user, and the two users would differ again after each sign-in. Sign out on AWS does the same.
- **At Sign out.** The launchpad removes its frames, clears the app hosts for at most 5 seconds, and then ends the Scout
  sign-in. A failed clear does not stop Sign out, because the launchpad clears again before the next sign-in.
- **Before the launchpad opens a host that is not a clean host.** Examples are an app that was added to the catalog
  later, and a host outside the catalog, which the launchpad's `/open` path can also show in a frame. The launchpad
  first clears that one host with its browser storage. The host is then a clean host: later sign-ins of the same user
  clear its cookies and keep its browser storage.

**Failure.** The launchpad tries to clear a host three times.

- **The host is not a clean host,** so another user's login may remain. The launchpad does not open that app until a
  clear succeeds, and shows a message with a Retry button. The other apps open. A Retry or the next page load clears
  only the hosts that are not clean.
- **The host is a clean host:** the app opens, because an old app login can be only the user's own.
- **The launchpad cannot read or write the clear marker:** the launchpad opens no app and shows the same button.

Only the launchpad server's own answer counts as a clear, not an answer of the app. The page reports each failed clear
to the launchpad server, which writes the app host to its log.

**Several tabs.** One tab clears at a time. Before clearing, the launchpad tells its other tabs to remove their frames.
A second tab does not clear again when the last clear for the same user is less than two minutes old. Otherwise the
second tab could delete an app login that the first tab has just created. An open launchpad tab reloads when the user
changes, so the tab does not keep showing the previous user.

### Every app opens through the launchpad

The launchpad clears only when the launchpad is the way in. On-prem, the Traefik route `open-in-launchpad` already sends
a bookmark or a link of an app to the launchpad (ADR 0042). On AWS, ADR 0042 leaves this redirect to each site. The
redirect becomes **required** on AWS, and `deploy/base/edge-aws` adds the redirect to the Ingresses of Superset and
Temporal, the two framed apps that Scout itself routes on AWS. The rules of ADR 0042 stay as they are, because each ALB
then has only one app host.

### Background requests after a clear

On-prem, the Traefik middleware `oauth2-proxy-error` answers every 401 of an app with oauth2-proxy's sign-in page, and
loading that page deletes the user's oauth2-proxy session, so the user is signed out at the edge. An app page that is
still open after a clear has no app login, so its next background request can get a 401. An open page that repeats its
requests would sign the user out after every sign-in.

- For the launchpad's own frames, removing the frames before the clear prevents that sign-out.
- For an app page in a browser tab of its own, the paths of background requests that answer 401 move to a route without
  that middleware, as Chat and the MinIO console have today: at least `/api/` and `/apis/` of Grafana, `/api/` and
  `/superset/explore_json/` of Superset, and `/api/` and `/auth/refresh` of Temporal. The middleware `oauth2-proxy-auth`
  stays on these routes, so they still need a Scout sign-in.
- JupyterHub answers such requests with 403 or a redirect, which the middleware ignores.
- XNAT and Data Explorer are not tested behind the edge yet. Before clearing is turned on, a test must record for each
  app every background request that answers 401 without an app login.

### Per app

| App | Where the app login is | Special handling |
|---|---|---|
| Analytics (Superset) | cookie `__Host-session` | none |
| Monitor (Grafana) | cookie `__Host-grafana_session` | none |
| Chat (Open WebUI 0.14.3) | cookies `token`, `oauth_session_id`, `oauth_id_token`; `refresh_token` with path `/api/v1/auths` | the route expires `refresh_token` with its path |
| Orchestrator (Temporal UI) | cookies `refresh` and `user0`, and browser storage | needs the browser storage cleared |
| Notebooks (JupyterHub) | cookies `__Host-jupyterhub-hub-login` and `__Host-jupyterhub-user-<name>`; before the `__Host-` names, `jupyterhub-hub-login` with path `/hub/` and `jupyterhub-user-<name>` with path `/user/<name>/` | the route expires the old names with their paths, and `jupyterhub-session-id` with its domain |
| Lake (MinIO console) | cookies `token`, `idp-refresh-token` | none |
| XNAT | cookie `JSESSIONID` | none |
| Data Explorer | cookie `data_explorer_session` | none |
| Report Viewer, dcm4chee's archive page | none; the edge decides | on AWS, the ALB's cookies |

**JupyterHub keeps a second login per user**, in the cookie `jupyterhub-user-<name>`. On-prem, that cookie is on a host
per user, `<name>.jupyter.<scout host>`. A site without JupyterHub's setting `subdomain_host` has the cookie on
JupyterHub's main host, with path `/user/<name>/`. Clearing only the main host's own login is therefore not enough. The
launchpad therefore also clears the login of the last user in the clear marker, on the host per user or with that path,
according to a launchpad setting. When that clear fails, the marker keeps the earlier user's name, and the launchpad
does not open JupyterHub until a clear succeeds or the 14 days of that login have passed. The host and cookie name
follow JupyterHub's own rule (its default `subdomain_hook`). A test must cover a username with `.`, `_` and `@`. The
launchpad opens a host per user only for the user whose name that host carries. For another user's host, the launchpad
shows a message and does not open the host, because the launchpad cannot name the login cookie of that host. The clear
does not call JupyterHub, so a running notebook server keeps running.

A **Pluggable App** (an app that a site installs separately) is covered through its tile in the launchpad when its app
login is in cookies with `Path=/` or in the browser storage. A login cookie with another path must be named in the
launchpad setting. On AWS, a Pluggable App also needs its ALB group with a clear route, and the redirect.

### Edge cases

| Case | Result |
|---|---|
| The same user signs in again | The app cookies are cleared, unless a clear ran in the last two minutes, and each app signs the user in without a password. Browser storage stays, so the user keeps drafts and display settings. Unsaved text on an open app page is lost. |
| The browser restarts | The edge's cookie (oauth2-proxy or ALB) can stay valid, as today, and the launchpad's session ends. The launchpad clears before its next sign-in, and the comparison of the two users finds a different user. |
| The browser closes during a clear | The browser has no launchpad session yet, so the next page load clears again. |
| An answer that was under way sets an app cookie after the clear | The old app login could return. The launchpad removes the frames before the clear, which cancels their requests. An app page in a tab of its own could still set such a cookie. |
| An app is down | The clear works, because the launchpad server answers, not the app. |
| Keycloak is down | Nobody can sign in, as today. |
| The user changes while an app's sign-in is under way | The app shows a sign-in error. Opening the app again works. |
| The browser storage of a host cannot be emptied, for example because the browser blocks the script, or another tab keeps a database of that host open | The clear of that host fails (section "When the launchpad clears", "Failure"). |

### Rollout

| Case | On-prem | AWS |
|---|---|---|
| First install | The clear route and the launchpad are installed together. | Each app host has its ALB group from the start. |
| Existing site | One upgrade installs the routes for background requests, the launchpad version and the clear route, and turns clearing on. A site can instead keep clearing off in that upgrade and turn clearing on later. | First the launchpad version with clearing off. Then, one app at a time, the ALB group, the clear route and the redirect. The move to a new ALB interrupts that app for a short time. Then clearing is turned on. |
| Rollback | A launchpad setting turns clearing off. The launchpad then deletes the clear marker, so the next activation starts with a full clear. The new routes can stay, because they work without clearing. | The same. The ALB groups stay. |

When clearing is turned on, each user signs in to each app once more, without a password. The first clear also removes
the apps' browser storage, such as drafts, because the launchpad does not know the last user yet. The same happens
whenever the clear marker is lost.

## Consequences

- No new service, no new key, and no app traffic through a new component.
- The launchpad becomes part of every sign-in. In a browser that several users share, a failed clear blocks that app
  until a clear succeeds.
- Each sign-in and each Sign out costs one short request per app host, and one more for the login per user of
  JupyterHub. At a sign-in, each host that is not a clean host also loads one small page in a hidden frame. After a
  clear, each app signs the user in again when the user opens the app.
- The launchpad's page may now send requests to all Scout hosts. ADR 0042 allowed only the launchpad's own host.
- An automatic test with two users in one browser will cover each app: Sign out, an expired sign-in, and a browser
  restart. The test will also run when an app version changes. For Temporal, XNAT and Data Explorer, the test is not
  automatic yet: a person runs the test on a test installation, and a version change of these apps does not start the
  test.
- On AWS, only the ALB group and the rule order are tested, over HTTP and without a login. HTTPS, the OIDC login on the
  app's Ingress, the ALB cookies and the redirect need a test on a real ALB. Clearing stays off on AWS until that test
  has passed.
- Not covered:
  - a change of a user's groups or roles while the user is signed in. An app that reads them only at its own sign-in
    keeps the old ones until its app login is cleared or expires;
  - JupyterHub's login per user from before the first clear, or from before the clear marker was lost, because the
    launchpad does not know the earlier users. This login expires after 14 days, JupyterHub's default;
  - an app login that somebody copied out of the browser, because clearing does not end the login on the app's server;
  - a person who uses the browser while another user is still signed in, and content already on the screen;
  - an app page of the previous user in a tab of its own. After the clear, its requests fail, or run as the next user
    once that user opens the same app;
  - a request from an app page that is already open, sent before the clear has run;
  - a browser that sends no `Sec-Fetch` headers, because the redirect to the launchpad needs them;
  - dcm4chee's management console, which uses the browser's own login prompt;
  - Orthanc, Harbor and Nexus, which are not behind the Scout sign-in;
  - requests without a browser login (XNAT bearer tokens, S3, in-cluster calls).

## Alternatives considered

- **On AWS, one shared ALB for all apps.** Fewer ALBs. Rejected: settings such as the framing header of one app would
  apply to every app, and one fault would affect all apps.
- **A guard: a proxy that checks every app request** and compares the user of the app login with the current sign-in.
  Covers group changes within minutes, copied cookies and open tabs too. Rejected for now: a new service in the path of
  every app request, an encryption key, and a move of every app's Ingress. The guard remains an option when group
  changes, copied cookies or open tabs become requirements.
- **Call each app's own logout.** Ends the login on the app's server too. Rejected: each app needs its own logout call,
  a logout can fail when the app is down, some logouts end the Keycloak session, and JupyterHub's logout stops running
  notebook servers.
- **Clear only at Sign out.** Rejected: does not cover a sign-in that expired or a closed browser (requirement 2).
- **Keycloak front-channel or back-channel logout.** Would also cover a logout from an app's own menu. Rejected: every
  app must implement the receiving side. A back-channel call reaches the app's server and not the browser, and a
  front-channel logout needs an open browser page at the moment the session ends, so an expired session is not covered.
- **`Clear-Site-Data: "cookies"` from the launchpad's host.** One answer instead of a route per host. Rejected: also
  deletes cookies of websites outside Scout under the same registered domain.
- **Apps take the user from the edge and keep no app login.** Rejected: several apps cannot (ADR 0003).
- **Shorter app logins.** Rejected: only shortens the time in which an old app login remains.

## Related

- ADR 0003 (oauth2-proxy and app logins), ADR 0034 (launchpad catalog), ADR 0035 (modes `on-prem` and `aws`), ADR 0042
  (launchpad frames and links)
