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
wants one rule for all apps: the next user of a browser never gets the app login of an earlier user.

Requirements, for a person who uses Scout in the normal way, in a current browser that another person used before:

1. When a user opens an app from the launchpad, a bookmark or a link, the app uses the login of the user who is signed
   in to Scout now, never the login of an earlier user. An app signs the user in only when the user opens the app.
2. Requirement 1 also holds when the earlier user did not use Sign out, for example because the Scout sign-in expired or
   the browser was closed.
3. While the Scout sign-in lasts, opening an app does not ask the user to sign in again.
4. When Scout cannot remove an app login that may belong to another user, Scout ends the Scout sign-in and shows a
   message that names the app hosts. Nobody stays signed in to Scout on that browser until the removal succeeds. The one
   exception is a host outside Scout's list of apps that Scout has not opened for the user: that host stays closed.
5. Requirements 1 to 4 apply to every app that the launchpad opens, on-prem and on AWS. On AWS, they are met only after
   a site turns clearing on, which waits for a test on a real ALB. Section "Consequences" lists the tests that are owed.
6. The solution adds no new service and does not change the apps' code.

Section "Consequences" lists the cases that these requirements do not cover.

## Decision

Nobody stays signed in to Scout on a browser until every app host that may hold another user's login has been cleared.
The launchpad **clears** the app logins after its sign-in when the user of the browser has changed, and before the
launchpad opens a host that it has not cleared for the user. To clear an app host means to delete that host's cookies in
the browser and that host's browser storage. The app then finds no app login and signs the current user in through
Keycloak, without a password. A clear that fails ends the Scout sign-in.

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
  route, so a launchpad setting names each such login cookie with its path: Chat's `refresh_token`. The launchpad also
  names the ALB's cookies, which the ALB may hold back.
- **Browser storage.** Temporal keeps its login in the browser storage. For every host that it clears, the launchpad
  page also loads the clear route in a hidden frame. The launchpad server answers that `GET` with a small page, whose
  script empties the host's browser storage and reports the result to the launchpad page. The clear counts only when the
  script reports success. The answer to the `POST` also carries `Clear-Site-Data: "cache", "storage"`, but that header
  is not enough: WebKit, the browser engine of Safari, does not empty the storage for that header in private windows
  ([WebKit bug 264852](https://bugs.webkit.org/show_bug.cgi?id=264852)). `Clear-Site-Data: "cookies"` is never sent,
  because a browser applies that value to the whole registered domain, which can hold websites outside Scout.
- **No sign-in check.** An answer only expires cookies in the browser that asks, and an ALB keeps a login per host, so
  an app host may have no login when the launchpad clears it. The launchpad server accepts a `POST` only when its
  `Origin` header is the launchpad, so another website cannot clear a user's app logins. Only the launchpad may show
  the page for the browser storage in a frame (`frame-ancestors`), and that page's script does nothing outside a
  frame.
- **Not on the hosts of Keycloak, oauth2-proxy or the launchpad.** oauth2-proxy's cookie belongs to the whole Scout
  domain, so the browser sends that cookie to app hosts too. The answer names only app hosts as cookie domain, never the
  whole Scout domain, and therefore does not delete the oauth2-proxy cookie.

**On-prem**, one Traefik IngressRoute in the launchpad's namespace covers all app hosts, including JupyterHub's hosts
per user. Its priority is above `open-in-launchpad`, the Traefik route that sends app links to the launchpad.

**On AWS**, a site's edge is unchanged until the site takes the edge with the clear routes and then turns clearing on,
because none of the following protects anybody while clearing is off. With that edge, the launchpad's namespace gets one
Ingress per app host, without the OIDC login, for the clear route only.

- **The app's ALB group.** Both the app's Ingress and the launchpad's Ingress for that host must be on the same ALB,
  which an **ALB group** does, and only a group with a name can take a second Ingress. Superset keeps its group, which
  Keycloak and the launchpad share, or gets a named one where the site named none. Temporal gets a named group of its
  own, because the Content-Security-Policy that Scout sets for Temporal applies to all hosts of its ALB. JupyterHub and
  Report Viewer each get a named group of their own too.
  - On EKS Auto Mode, the group comes only from `group.name` in the IngressClassParams: EKS Auto Mode ignores the
    annotation `alb.ingress.kubernetes.io/group.name` that Scout's Ingresses set. Where the class `alb` sets no
    `group.name`, the site creates an IngressClass with a `group.name` for each app host, and a setting names that class
    for the app's Ingresses. That change moves the app host once to a new ALB.
  - On standard EKS, that annotation sets the group where the class `alb` sets none. The Ingresses of Temporal,
    JupyterHub and Report Viewer have no group there before, so the new edge moves each of them once to a new ALB, and
    Superset where the site named no group.
- **Rule order.** The clear route must come before the app's own rules. The launchpad's Ingress for the clear route
  therefore sets a lower `alb.ingress.kubernetes.io/group.order` than the app's Ingress. The EKS Auto Mode documentation
  does not mention this annotation, but a test on EKS Auto Mode showed that the ALB follows the annotation, also for
  Ingresses of two namespaces. Without the annotation, the app's rule can come first. Then every clear of that host
  fails, and every change of user ends the Scout sign-in.
- **ALB cookies.** The ALB keeps a login per host in the cookies `AWSELBAuthSessionCookie-0` to `-3`. The answer expires
  all four on the app host.
- **Cluster policies.** A site whose policy selects public Ingresses by the name of their IngressClass must add each new
  IngressClass to that policy before an Ingress uses the class. Otherwise the policy does not check that Ingress. The
  policy must also allow the launchpad's Ingresses for the clear route, which are public and have no login.
- An app host without such an Ingress cannot be cleared, so a tile on that host ends the Scout sign-in at every change
  of user. With clearing on and no JupyterHub in its settings, the launchpad therefore has no Notebooks tile.

### When the launchpad clears

- **After its sign-in, when the user has changed.** The edge signs the user in first. Then the launchpad signs the user
  in, which needs no user input. When the clear marker is missing or names another user, the launchpad clears every app
  host in its catalog (the list of apps, ADR 0034), also the hosts of apps that this user cannot see, every JupyterHub
  in its settings with the notebook hosts of the earlier and of the new user, and the hosts outside the catalog that
  the earlier user opened. When the browser closes during a clear, the marker is unchanged, so the next page load clears
  again.
- **Not when the same user signs in again, and not at Sign out.** The app logins in the browser are then that user's
  own, and stay until they expire. At Sign out, the launchpad tells its tabs to remove their frames. The launchpad
  server then ends the Keycloak session with the refresh token of the launchpad session, on-prem and on AWS, so no
  confirmation page of Keycloak can keep the session alive, and expires the ALB cookies on the launchpad's host. Then
  the launchpad ends its own session and goes to the edge's sign-out address: oauth2-proxy's sign-out on-prem,
  Keycloak's logout page on AWS, or the launchpad's own page when the ALB already names another user than the
  launchpad session.
- **The clear marker** is an encrypted `HttpOnly` cookie on the launchpad's host. The cookie holds the last user, the
  time of the clear after the last change of user, and the hosts that were cleared for that user. The launchpad server
  writes the marker only after every host of a clear has succeeded, and checks the page's report of a clear after a
  change of user against the hosts that the server computes itself. The launchpad opens no app while the marker is
  missing or names another user than the launchpad session, and clears first. The marker stays for 400 days, so the
  launchpad still knows months later whose app logins remain.
- **When the edge and the launchpad name different users.** One of the two sessions can outlast the other, for example
  after a browser restart. The launchpad opens no app before it has compared the two users, and compares them again
  every minute. When they differ, both sessions end and the user signs in again. The launchpad then clears when that
  user is not the user in the marker.
  - On-prem, the launchpad compares the username with `X-Auth-Request-Preferred-Username`, and ends both sessions with
    the launchpad's Sign out, which already ends the oauth2-proxy session.
  - On AWS, the launchpad compares the Keycloak user ID with `x-amzn-oidc-identity`, and ends both sessions with the
    launchpad's Sign out too. Without the expiry of the ALB cookies on the launchpad's host, the ALB would keep the old
    user, and the two users would differ again after each sign-in.
- **Before the launchpad opens a host that is not in the marker.** Examples are an app that was added to the catalog
  later, a host outside the catalog, which the launchpad's `/open` path can also show in a frame, and a frame that
  reports its address from such a host, for example another user's notebook server. The launchpad closes that frame,
  clears that one host, adds the host to the marker and then opens the host. The marker keeps the 20 newest hosts
  outside the catalog, and the next change of user clears them again.

**Failure.** The launchpad tries to clear a host three times.

- **After a change of user, or for an app that was added to the catalog later:** another user's login may remain, so
  the launchpad ends the Scout sign-in as at Sign out. The page asks the edge's sign-out address in the background and
  stays on a message that names the hosts, with a button that loads the launchpad again.
- **For a host outside the catalog that the launchpad has not opened for this user:** the launchpad does not open that
  host, and shows a message with a Retry button. The Scout sign-in stays.
- **The launchpad cannot read or write the clear marker:** the launchpad opens no app and shows the same button.

Only the launchpad server's own answer counts as a clear, not an answer of the app. That answer shows that the deletions
were sent, not that the browser holds no other login, such as one in a cookie for the whole Scout domain.

**Several tabs.** One tab clears at a time. Before a clear after a change of user, the launchpad tells its other tabs to
remove their frames. A second tab waits for that clear, then finds its own user in the clear marker and does not clear
again.

### Every app opens through the launchpad

The launchpad clears only when the launchpad is the way in. On-prem, the Traefik route `open-in-launchpad` already sends
a bookmark or a link of an app to the launchpad (ADR 0042). On AWS, ADR 0042 leaves this redirect to each site. The
redirect becomes **required** on AWS for a site that turns clearing on. The edge with the clear routes adds the redirect
to the Ingresses of Superset, Temporal, JupyterHub and Report Viewer, the app hosts that Scout itself routes on AWS.
Each redirect rule names its host, as ADR 0042 asks for an ALB that several hosts share. An ALB rule takes five
condition values, so each app has three rules, one for each value of `Sec-Fetch-Site`.

### Background requests after a clear

On-prem, the Traefik middleware `oauth2-proxy-error` answers every 401 of an app with oauth2-proxy's sign-in page, and
loading that page deletes the user's oauth2-proxy session, so the user is signed out at the edge. An app page that is
still open after a clear has no app login, so its next background request can get a 401. An open page that repeats its
requests would sign the user out after every clear.

- For the launchpad's own frames, removing the frames before the clear prevents that sign-out.
- For an app page in a browser tab of its own, the paths of background requests that answer 401 move to a route without
  that middleware, as Chat and the MinIO console have today: at least `/api/` and `/apis/` of Grafana, `/api/` and
  `/superset/explore_json/` of Superset, and `/api/` and `/auth/refresh` of Temporal. The middleware `oauth2-proxy-auth`
  stays on these routes, so they still need a Scout sign-in.
- JupyterHub answers such requests with 403 or a redirect, which the middleware ignores.
- XNAT and Data Explorer need no such route. In a test on-prem, a page of each that stayed open for two minutes without
  its app login did not sign the user out.

### Per app

| App | Where the app login is | Special handling |
|---|---|---|
| Analytics (Superset) | cookie `session` | none |
| Monitor (Grafana) | cookie `grafana_session` | none |
| Chat (Open WebUI 0.14.3) | cookies `token`, `oauth_session_id`, `oauth_id_token`; `refresh_token` with path `/api/v1/auths` | the route expires `refresh_token` with its path |
| Orchestrator (Temporal UI) | cookies `refresh` and `user0`, and browser storage | needs the browser storage cleared |
| Notebooks (JupyterHub) | cookies `__Host-jupyterhub-hub-login` and `__Host-jupyterhub-user-<name>` | JupyterHub must run with `cookie_host_prefix_enabled` |
| Lake (MinIO console) | cookies `token`, `idp-refresh-token` | none |
| XNAT | cookie `JSESSIONID` | none |
| Data Explorer | cookie `data_explorer_session` | none |
| Report Viewer, dcm4chee's archive page | none; the edge decides | on AWS, the ALB's cookies |

**JupyterHub keeps a second login per user**, in the cookie `__Host-jupyterhub-user-<name>`. On-prem, that cookie is on
a host per user, `<name>.jupyter.<scout host>`, so clearing JupyterHub's main host is not enough. The launchpad
therefore also clears the notebook host of the last user in the clear marker and of the new user. When that clear fails,
the Scout sign-in ends, as for every other host. The host follows JupyterHub's own rule (its default `subdomain_hook`).
A test must cover a username with `.`, `_` and `@`. Another user's notebook host is a host that is not in the marker, so
the launchpad clears that host before the launchpad opens it. A JupyterHub that a site lists must run with
`cookie_host_prefix_enabled`, as Scout's own does. Every login cookie of the hub and of a notebook server then has a
`__Host-` name and the path `/`, so the clear route receives and expires it on every host, without the username. The
clear does not call JupyterHub, so a running notebook server keeps running.

A **Pluggable App** (an app that a site installs separately) is covered through its tile in the launchpad when its app
login is in cookies of its own host with `Path=/` or in the browser storage. A login cookie with another path must be
named in the launchpad setting. On AWS, a Pluggable App also needs its ALB group with a clear route, and the redirect.

### Edge cases

| Case | Result |
|---|---|
| The same user signs in again | Nothing is cleared. The app logins in the browser are that user's own, and stay until they expire. |
| The browser restarts | The edge's cookie (oauth2-proxy or ALB) can stay valid, as today, and the launchpad's session ends. After its next sign-in, the launchpad clears when the clear marker names another user, and the comparison of the two users finds a different user. |
| The browser closes during a clear | The clear marker is unchanged, so the next page load clears again. |
| An answer that was under way sets an app cookie after the clear | The old app login could return. The launchpad removes the frames before the clear, which cancels their requests. An app page in a tab of its own could still set such a cookie. |
| An app is down | The clear works, because the launchpad server answers, not the app. |
| Keycloak is down | Nobody can sign in, as today. |
| The user changes while an app's sign-in is under way | The app shows a sign-in error. Opening the app again works. |
| The browser storage of a host cannot be emptied, for example because the browser blocks the script, or another tab keeps a database of that host open | The clear of that host fails (section "When the launchpad clears", "Failure"). |

### Rollout

| Case | On-prem | AWS |
|---|---|---|
| First install | The clear route and the launchpad are installed together. | The edge is as before this decision until the site switches on, as an existing site does. |
| Existing site | One upgrade installs the routes for background requests, the launchpad version and the clear route, and turns clearing on. A site can instead keep clearing off in that upgrade and turn clearing on later. | The upgrade installs the launchpad version with clearing off and leaves the edge unchanged. A site switches on in two steps. First the site takes the edge with the clear routes, which adds the clear route and the redirect of the apps that Scout itself routes. An app that moves to a new ALB is interrupted for a short time. Then the site turns clearing on, only after the test on a real ALB has passed. |
| Rollback | A launchpad setting turns clearing off. The launchpad then deletes the clear marker, so the next activation starts with a full clear. For a browser that did not load the launchpad in that time, a second setting gives a time before which every marker counts as missing. The new routes can stay, because they work without clearing. | The same. Then the site returns to the earlier edge, which takes the clear routes and the redirects away and moves back an app that moved. |

When clearing is turned on, each user signs in to each app once more, without a password. The first clear also removes
the apps' browser storage, such as drafts, because the launchpad does not know the last user yet. The same happens at
every change of user, and whenever the clear marker is lost.

## Consequences

- No new service, no new key, and no app traffic through a new component.
- The launchpad becomes part of every sign-in. In a browser that several users share, a failed clear ends the Scout
  sign-in: nobody can use Scout in that browser until a clear succeeds.
- Each change of user costs one short request and one small page in a hidden frame per app host, the notebook hosts of
  the two users included. After a clear, each app signs the user in again when the user opens the app. A sign-in of the
  same user clears nothing.
- The launchpad's page may now send requests to all Scout hosts. ADR 0042 allowed only the launchpad's own host.
- An automatic test with two users in one browser will cover each app: Sign out, an expired sign-in, and a browser
  restart. The test will also run when an app version changes. For Temporal, XNAT and Data Explorer, the test is not
  automatic yet: a person runs the test on a test installation, and a version change of these apps does not start the
  test.
- On AWS, the test with two users in one browser has passed on real ALBs of EKS Auto Mode, with HTTPS, the OIDC login,
  the ALB cookies and a site's own Ingresses. The three redirect rules that name their host are new and not tested on a
  real ALB: sites have run a redirect of two rules without a host, with each app on an ALB of its own. Clearing stays
  off on a site on AWS until the test has passed there.
- Protected: a person who uses Scout in the normal way (the launchpad, a bookmark or a link), in a current browser that
  another person used before. Not protected, and not covered:
  - a person who inspects or changes the browser, for example with its developer tools or with an app login copied out
    of the browser, because clearing does not end the login on the app's server;
  - a Scout user who runs hostile code on a Scout host, such as their own notebook host. A page there can set a cookie
    for the whole Scout domain, which a clear does not delete, and nothing in this decision protects against it;
  - an app page that the earlier user left open in a tab of its own, and a request that is already under way. An answer
    to it can set the earlier user's app login again after the clear;
  - on AWS, a request that does not pass the launchpad, for up to 5 minutes after the earlier user's Keycloak session
    ended. For that time, the ALB still accepts the earlier user's cookie on an app host;
  - on-prem, a username that is given to another person, because the clear marker names the user by username there;
  - a person who uses the browser while another user is still signed in, and content already on the screen;
  - a change of a user's groups or roles while the user is signed in. An app that reads them only at its own sign-in
    keeps the old ones until its app login is cleared or expires;
  - a browser that sends no `Sec-Fetch` headers, because the redirect to the launchpad needs them;
  - dcm4chee's management console, which uses the browser's own login prompt;
  - Orthanc, Harbor and Nexus, which are not behind the Scout sign-in;
  - requests without a browser login (XNAT bearer tokens, S3, in-cluster calls).

## Alternatives considered

- **On AWS, an ALB of its own for each app.** A redirect rule then needs no host. Rejected: Superset would move to a new
  ALB, and where a site's IngressClass puts all hosts on one ALB, such a rule would also redirect the launchpad's and
  Keycloak's pages, so nobody could sign in.
- **A guard: a proxy that checks every app request** and compares the user of the app login with the current sign-in.
  Covers group changes within minutes and copied cookies too, and is the only thing that closes the cases of the open
  tab and of the 5 minutes on AWS (section "Consequences"). Not part of this decision: a new service in the path of
  every app request, an encryption key, and a move of every app's Ingress. The guard is a separate decision.
- **Call each app's own logout.** Ends the login on the app's server too. Rejected: each app needs its own logout call,
  a logout can fail when the app is down, and some logouts end the Keycloak session.
- **Clear only at Sign out.** Rejected: does not cover a sign-in that expired or a closed browser (requirement 2).
- **Also clear at Sign out.** Rejected: that clear is best effort, because a failed clear must not stop Sign out. The
  next change of user clears anyway, and on-prem nobody passes the edge between Sign out and the next sign-in.
- **Keep an uncleared app closed and let the user in.** Rejected: the app is closed only in the launchpad's own frames.
  A link inside another app, or a request that does not pass the launchpad, still reaches the host with the earlier
  user's login.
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
