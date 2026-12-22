# ADR 0042: Launchpad Shell for Scout Services

**Date:** 2026-11
**Status:** Accepted
**Decision Owner:** TAG Team

## Context

Scout's services each run on their own subdomain: chat, analytics, notebooks,
monitoring, XNAT, report-viewer, and any Pluggable App. Before this decision the
launchpad (ADR 0034) was a page of tiles. Each tile opened its service in a new tab.
Moving between services meant juggling tabs that looked like separate products, with
no shared navigation and no way back except the browser.

Requirements:

1. Every service is one click away from every other, with the same navigation on
   every page, so Scout reads as one product.
2. Links keep working: a bookmark, a shared link, or a new tab opened from inside a
   service lands on the same page, inside Scout.
3. Services keep their own origins, sessions and deployments. Nothing about a
   service's code depends on the launchpad beyond allowing it to frame the service.
4. Framing adds no way for content in one service to reach another service, or to
   send data out of Scout.
5. One mechanism on every site. Framing is not a per-site option.

## Decision

### Framed services next to a rail

The launchpad becomes a shell. Every page has a left rail built from the catalog
(ADR 0034). A chip with a subdomain destination opens framed at `/app/<chip id>`
beside the rail. A path destination is a launchpad page and renders with the rail.
A `url` destination opens on its own, following `newTab`.

- **Framing is always on.** There is no site setting to turn it off. Every service
  must let the launchpad frame it.
- **Frames are kept, up to a cap.** At most three services stay loaded, the one shown
  included; the others are hidden but keep running, so switching back keeps their
  state. Opening a fourth unloads the least recently used, which later reopens at the
  last page it reported; anything it hadn't saved is lost.
- **The address bar follows the framed service:** `/app/<id>/<path>`. Reloading or
  sharing that address reopens the service at the last page it reported.

### Deep links

A top-level navigation to a service URL goes through the launchpad:

- **The contract.** The edge redirects top-level `GET` document loads
  (`Sec-Fetch-Dest: document`) of a service URL from anywhere but the service's own
  origin (`Sec-Fetch-Site` of `none`, `cross-site` or `same-site`) to
  `https://<launchpad host>/open/<service host>/<path>?<query>`.
  - Everything else reaches the service: frame loads, form posts, same-origin
    navigation, fetch and XHR, and clients that send no `Sec-Fetch-*` headers. The
    identity hosts (Keycloak, oauth2-proxy) are never redirected.
  - A service page opened on its own by same-origin navigation (a new tab from inside
    the service) reopens inside the launchpad if it runs the shared address-bar
    script, which sends an unframed page to `/open`.
  - The edge can't tell what a page load is for. A sign-in callback that arrives at
    the top level, or a link that turns out to be a download, is redirected like any
    other and then loads in the app's frame.
- **`/open`** reads the service host from the raw request path and accepts it only
  when it is a subdomain of the launchpad's host, each label a DNS label. It frames
  the chip on that exact host, or failing that a chip whose host the URL's is a
  subdomain of (JupyterHub's per-user servers), choosing by longest path prefix and
  else the first. The chip reopens on its own host at the URL's path. A URL no chip
  owns goes to the launchpad's home page: Scout services open only inside the
  launchpad.
- **On-prem**, a Traefik `open-in-launchpad` route, deployed with the launchpad,
  implements the contract for single-label subdomains and JupyterHub's per-user
  hosts.
- **JupyterHub also redirects same-origin top-level loads**, on its own host and the
  per-user hosts. VS Code and the terminal open from JupyterLab in new tabs and can't
  run the shared script, so the edge sends them to `/open` instead. Frame loads are
  `Sec-Fetch-Dest: iframe`, so a page already in the launchpad is never redirected.
  A top-level JupyterHub sign-in callback carries its one-time code through `/open`
  into the frame, so the code passes through the launchpad's address.
- **Other edges** implement the same contract. Framed services' Ingresses carry the
  label `launchpad.scout.xnat.org/deep-link: "true"`, so a site's edge overlay can
  find them. Because the redirect passes the request host through, the rule is the
  same for every service.
  - **An ALB** takes the redirect per Ingress, as rules that are Ingress paths
    naming action annotations, in a rule without a host ahead of the service's own
    (an ALB rule holds five conditions, and the host would leave no room for the
    `GET` check). A rule without a host matches every host on its listener, so this
    suits only an ALB that serves that one service; a shared ALB needs the host
    condition back. A framed service's chart, Pluggable Apps included, must accept
    extra Ingress annotations and paths so the site can add the rules.

### Messages between the launchpad and services

Framed services may post three messages to the launchpad (`window.parent` or
`window.top`):

- **`scout:location`** reports the service's current address, so the address bar
  can follow it. The launchpad accepts it only from the service's own frame, sent
  from the chip's origin or one of its subdomains (JupyterHub's per-user hosts). It
  keeps the path, query and fragment, not the origin, so they reach the launchpad's
  address bar, history and logs: services must not report URLs with secrets in them
  (the shared script drops XNAT's CSRF token). The frame check rejects messages sent
  from content the service nests; it can't tell the service's own code from script
  that same-origin content runs in its page.
- **`scout:leaving`** names where a navigation in the service's frame is headed,
  for a destination page that can't report itself (XNAT's viewer). The launchpad
  checks it like `scout:location` and takes the address only if the frame then loads
  a new page within 30 seconds; a `scout:location` from that page replaces it. The
  shared script sends it for link navigations, not form posts or downloads.
- **`scout:open`** asks the launchpad to open another Scout page in the shell
  instead of a new tab. The launchpad accepts it from its own page or a service on a
  single-label subdomain of its host, but not from a sandboxed chip's origin (its
  pages may run content the service didn't write) or from JupyterHub's per-user hosts
  (users' own content). The target must be on the launchpad's host or a subdomain and
  owned by a chip. Neither the sending frame nor a user gesture is checked: the
  message lets a service move another service's frame to a page that service owns,
  not read it. Report-viewer, including inside chat, uses it for its actions. The
  launchpad answers `scout:opened`; without that answer the sender may try a new tab,
  which a sandbox can block.

Supporting any of them is optional. A service that sends none still works
framed; its address bar just stays at the page it was opened on.

XNAT loads the shared script from a plugin jar holding an XNAT header template. The
jar is the same for every site: instead of a configured launchpad address, it posts
to the host one label above XNAT's own, the single-label layout `scout:open` already
assumes. Each Scout release attaches it as `scout-frame-location-X.Y.Z.jar` for
deployments that install XNAT plugins by URL, and Ansible builds the same jar on the
control node, so air-gapped sites need no download.

### Security

**Framing.**

- Every service the launchpad frames admits it in `frame-ancestors`. On-prem,
  Scout's Traefik header middlewares supply this:
  - `frame-ancestors https://<launchpad host>`, with `X-Frame-Options: DENY` kept
    beside it. Browsers ignore XFO when `frame-ancestors` is present, and scanners
    that only read XFO stay satisfied (ADR 0012).
  - XNAT also admits itself, with `SAMEORIGIN`.
  - Report-viewer also admits chat, which embeds it.
  - Pages that aren't framed (sign-in, the popup-target middleware) keep their own
    policies.
- The launchpad sends `frame-ancestors 'none'`.

**The launchpad page.**

- **CSP with a fresh nonce per request:** `script-src 'self' 'nonce-…' 'strict-dynamic'`.
- **Frames:** `frame-src https://*.<launchpad host>`. A framed service can't navigate
  its frame off Scout.
- **Everything else:** `connect-src 'self'`, `object-src 'none'`, `base-uri 'self'`,
  `form-action 'self'`, and `upgrade-insecure-requests`.
- **Referrer-Policy:** Scout's shared header middlewares send
  `strict-origin-when-cross-origin`, so outside sites see only the origin, never a
  path.

**Sandboxed chips.**

- A chip can set `sandbox: true`. Its frame then gets `allow-scripts allow-same-origin
  allow-forms allow-modals allow-downloads`: no popups, and no navigation of the
  launchpad window.
- Chat sets it. Chat renders model output, and Open WebUI runs HTML embeds as the
  chat page. A script injected through report text or a tool result could otherwise
  wait for the user's next click, then open a popup or move the launchpad window to
  an outside URL carrying data. CSP has no rule for either.
- Chat's own CSP carries the same flags as a `sandbox` directive, so chat opened
  outside the launchpad can't open popups either. On-prem, Open WebUI's CSP
  middleware sets it; another edge sets it in Open WebUI's own CSP.

**Frame permissions.**

- A frame's `allow` delegates the clipboard and fullscreen to its own `src` origin
  only.
- A chip can set `crossOriginClipboard: true` to delegate them to any origin instead.
  JupyterHub sets it, because each user's server redirects the frame to that user's
  own subdomain, and VS Code's terminal reads the clipboard to paste.
- Listing Scout's subdomains (`https://*.<host>`) instead of `*` doesn't work: Chrome
  ignores wildcard origins in `allow`. The CSP's `frame-src` still limits the frame
  to Scout's subdomains.
- An invalid `sandbox` value rejects the chip rather than dropping the sandbox, the
  same as `audience`.

**Chat exfiltration channels.** Chat's own CSP (ADR 0009) and link filter (ADR
0010) cover most channels, and the shell adds the rest. The table holds while chat
is framed, which the deep-link redirect makes the normal case. Script that model
output runs as chat's origin keeps that origin's access to chat itself; these
controls limit where it can send data.

| Channel | Control |
|---|---|
| Images, fonts, styles from outside hosts | chat CSP `img-src` / `default-src 'self'` |
| `fetch`, XHR, WebSockets to outside hosts | chat CSP `connect-src`: `'self'`, Keycloak, oauth2-proxy. No `ws:`/`wss:` schemes, which would match any host |
| Frames and form posts to outside hosts | chat CSP `frame-src`, `form-action` |
| Links in model output | link filter removes recognized outside `http(s)` and `www.` URLs; it is not a general HTML sanitizer |
| Chat navigating its own frame off Scout | launchpad `frame-src`. Not covered when chat runs on its own: CSP has no rule for a page navigating itself |
| Popups and top-window navigation after a click | chip sandbox; chat's CSP `sandbox` when chat runs on its own |
| WebRTC | not covered: CSP has no rule for it. Accepted risk; a browser policy on managed machines can disable it |

## Consequences

- Every service, including each Pluggable App, must send `frame-ancestors` admitting
  the launchpad. A service that refuses framing shows a blank frame. The chip
  authoring guide (`docs/source/customize/launchpad-chips.md`) states the
  requirement.
  - Where the edge can't set a service's headers (an ALB) and the service can't be
    configured to admit the launchpad, a site has to rewrite its headers, or its chip
    shows a blank frame there. The Temporal UI is one: it sends
    `X-Frame-Options: SAMEORIGIN` and no `frame-ancestors`.
- Every edge must implement the deep-link contract. Without it, links into a service
  open the service without the rail, but still work.
- Reopening at the same page has limits: a page that doesn't report its address
  (a form post's result, a page without the shared script) reopens at the last page
  that did, and a service's sign-in can replace the requested page with its home
  page (the pinned XNAT OpenID plugin does, before the user has an XNAT session).
- Services render inside a frame, so anything that breaks there is a bug to fix in
  that service, not a reason to open it on its own. Examples: an IdP login page that
  refuses framing, an `http://` redirect that becomes mixed content, or an app that
  opens popups.
  - Sign-in therefore happens at the top level. The launchpad notices that its own or
    the edge's session has ended (when an app frame loads, when the tab becomes
    visible, and each minute while it is visible) and sends the whole window to sign
    in. A service's own session ending inside its frame is for that service to
    handle.
- On edges without a header middleware (ADR 0035), the framing headers above are the
  service's own. The deep-link redirect is an exception to ADR 0035's shared edge:
  each site's edge adds it, since it depends on the edge's request matching. ADR 0035
  itself is unchanged.
- Popups opened from a sandboxed chip are blocked, including links in chat answers
  meant to open in a new tab. Report-viewer inside chat opens Scout pages through
  `scout:open`; chat itself can't.

## Amendment: Sign out runs a launchpad page on every service host

**Date:** 2026-12

### Words used in this amendment

- **Sign out**: the **Sign out** button in the account menu of the launchpad's rail,
  and everything that one click on the button starts.
- **Service host**: the host of a framed service, `<label>.<launchpad host>`
  (`<label>` is one DNS label, for example `grafana`), and JupyterHub's per-user hosts
  `<name>.jupyter.<launchpad host>`. The identity hosts (Keycloak, oauth2-proxy) are
  not service hosts.
- **Services named below**, with the names of this ADR's Context: Analytics is
  Superset ("analytics"), Monitor is Grafana ("monitoring"), Notebooks is JupyterHub
  ("notebooks"; the **Notebooks hub** is JupyterHub's own host, a **user server** is
  one user's notebook server), Chat is Open WebUI ("chat"), Report Viewer is
  "report-viewer", XNAT is XNAT, Lake is the MinIO console, the Orchestrator is the
  Temporal UI, and Data Explorer is Scout's own data browsing app.
- **On-prem** and **AWS**: Scout's two kinds of edge (ADR 0035). The **edge** is the
  program in front of the service hosts that checks each request before the request
  reaches a service. On-prem, Traefik with oauth2-proxy is the edge (Scout's Ansible
  deployment, and the mode `on-prem` of Scout's Flux deployment in the repository's
  `deploy/` folder). AWS means the mode `aws` of that Flux deployment, where an AWS
  Application Load Balancer ("ALB", "the load balancer") is the edge and no
  oauth2-proxy runs.
- **Login**: what a program keeps so that it knows who the user is on later requests.
  Four kinds matter here. A **service login** is the login that one service keeps for
  itself on its host (a cookie, a server-side session, or a token in the browser's
  storage). The **Keycloak login** is Keycloak's SSO session. The **launchpad login**
  is the launchpad's next-auth session cookie, which holds a Keycloak refresh token.
  The **shared login** is the login that the edge checks before each request to a
  service host: on-prem oauth2-proxy's cookie on the parent domain, one cookie for all
  hosts; on AWS the load balancer's own OIDC login, with cookies of its own on each
  host.
- **Sign-out recipe**: the launchpad's own description of how to sign one service out
  on its host: the logout request (method and path), a **probe** (a request whose
  answer shows whether the service still knows the user) with the probe's signed-out
  answer, or no probe, and whether the logout deletes the host's load-balancer
  cookies. A chip names its service's recipe in the new catalog field `signOut`; the
  recipes are part of the launchpad's code.
- **Sign-out page** and **sign-out frame**: the sign-out page is a small page of the
  launchpad, `/_scout/signout`, with the script `/_scout/signout.js`. A sign-out frame
  is a hidden frame in the launchpad's page that loads the sign-out page on one
  service host.
- **Confirm**: a sign-out frame confirms when the sign-out page answers that the
  recipe's condition held. For a recipe with a probe, the condition is: the probe gave
  the signed-out answer and the shared login still lets the host's requests through.
  For a recipe that deletes the load-balancer cookies: the load balancer lets the
  host's requests through before the logout and no longer after the logout. For a
  recipe with neither (the Orchestrator's): the logout request got an answer. Every
  condition also needs the removal of the browser storage to succeed. A sign-out frame
  that answers without the condition is `not-confirmed`; a sign-out frame without an
  answer in time is `no-answer`.

### What changes

Before this amendment, **Sign out** ended only the launchpad login and the Keycloak
login, and then ended the shared login by sending the browser to Keycloak's logout
address (the **end address**). Now Sign out also ends the service login of every
service whose chip names a sign-out recipe. Keycloak can tell a service about a logout
through a front-channel or back-channel logout URL of the service's Keycloak client,
but Scout configures no such URL for any client (the table "Alternatives rejected"
says why, for front-channel and back-channel logout). Keycloak therefore tells no
service that the user signed out, and only a page on a service's own host can remove
that service's login from the browser.

Sign out runs three steps, one after the other:

1. **Service logins.** At the click, the launchpad's page creates one sign-out frame
   per service host that has a recipe, and one per user server in the **server list**
   (the user servers whose addresses a Notebooks frame reported to the launchpad's
   page earlier, kept in the browser's `localStorage`). All sign-out frames work at
   the same time, except the Notebooks hub's sign-out frame, which starts last because
   the hub's logout stops the user's servers. In each sign-out frame the sign-out page
   calls the service's logout request, removes the host's browser storage
   (`localStorage`, `sessionStorage`, IndexedDB, Cache Storage, service workers and
   the cookies that page scripts can read), runs the recipe's probe, and posts the
   result (confirmed or not) to the launchpad's page.
2. **Keycloak login and launchpad login.** When every sign-out frame has answered or
   run out of time, the launchpad's page calls the launchpad's server (`POST
   /api/signout`). The server ends the Keycloak login with the refresh token of the
   launchpad login and deletes the launchpad login's cookies.
3. **Shared login.** The launchpad's page sends the browser to the end address,
   Keycloak's logout address. If step 2 could not end the Keycloak login, Keycloak's
   logout ends the Keycloak login there, after Keycloak's question "Do you want to log
   out?". On-prem, Keycloak then redirects the browser to oauth2-proxy's sign-out,
   which ends the shared login on every host. On AWS the browser ends on Keycloak's
   signed-out page, and no oauth2-proxy sign-out exists: the shared login has already
   ended on the launchpad's host (step 2) and on the hosts of Analytics and Report
   Viewer (step 1), and stays for a limited time on every other service host.

Sign out goes on when a sign-out frame does not confirm; that service keeps its login
until the service's own time limit. The browser leaves for the end address at most 5 s
after the click, or at most 17 s when the Notebooks hub has a sign-out frame. The full
design, the timings, the recipe of each service, the messages and their checks, and
the failure cases are in `docs/internal/authentication.md`, section "Sign Out".

### Statements this amendment reverses

1. **Requirement 3**, second sentence: "Nothing about a service's code depends on the
   launchpad beyond allowing it to frame the service." Now a launchpad page runs on
   every service host that has a recipe, and two services get new endpoints that the
   sign-out page calls: Data Explorer's `POST /auth/logout` and Report Viewer's `POST
   /_scout/expire-edge` (AWS only; the endpoint deletes the host's load-balancer
   cookies). **Why:** no other way reaches a service login (see "Why" below).
   Requirement 3's first sentence still holds: services keep their own origins,
   sessions and deployments. On AWS a site adds a rule to the Ingress of each service
   that the site deploys itself; that Ingress is the site's edge configuration, in the
   same way as the deep-link rules under "Other edges", and the service's own chart
   and code do not change.
2. **The deep-link contract**: "Everything else reaches the service: frame loads, form
   posts, same-origin navigation, fetch and XHR, and clients that send no
   `Sec-Fetch-*` headers." A `GET /_scout/signout` on a service host no longer reaches
   the service, both for the sign-out frame's page load and for the `fetch` requests
   of the sign-out page's own checks. **Why:** the sign-out page must run on the
   service's origin to reach the service's storage and cookies.
   - On-prem, the Traefik `IngressRoute` `launchpad-signout`, deployed with the
     launchpad, sends the request to the launchpad. The IngressRoute matches every
     single-label host under the launchpad's host and every `<name>.jupyter.<launchpad
     host>` host, except Keycloak's and oauth2-proxy's hosts. The IngressRoute's
     priority, 10001 by default, is above every service's own route and above the
     `open-in-launchpad` route (10000), so a top-level load of `/_scout/signout` is
     not redirected to `/open`. A request first passes oauth2-proxy's check (Traefik
     forwardAuth, which sees the browser's cookies); a request without a shared login
     gets a plain 401, because the IngressRoute has no `oauth2-proxy-error`
     middleware. After the check the IngressRoute removes the `Cookie` header, so the
     launchpad never receives a service host's cookies.
   - On AWS, the load balancer answers the request itself with a `fixed-response` rule
     that holds the sign-out page's HTML. Scout's own ALB Ingresses for Analytics and
     the Orchestrator carry the rule. A site adds the rule to each service Ingress
     that the site deploys itself (`deploy/README.md`, the README of the repository's
     `deploy/` folder).

   Every other request still reaches the service as the contract says.
3. **Security, Framing**: "The launchpad sends `frame-ancestors 'none'`." The
   launchpad serves the sign-out page (on-prem the only source of the sign-out page on
   service hosts) with its own `Content-Security-Policy: default-src 'none';
   script-src https://<launchpad host>; connect-src 'self'; frame-ancestors
   https://<launchpad host>` and without `X-Frame-Options`. **Why:** the sign-out page
   must load in a frame of the launchpad's page. Every other launchpad path keeps
   `frame-ancestors 'none'` and `X-Frame-Options: DENY`. On AWS the load balancer's
   `fixed-response` rule can send no such header; the rule's copy of the sign-out
   page's HTML holds only a `<script>` tag that loads the launchpad's script, and the
   script does nothing outside a frame or without the launchpad's start message.
4. **Messages between the launchpad and services**: "Framed services may post three
   messages to the launchpad." The sign-out page, which is the launchpad's own code
   running on a service host, posts two more: `scout:signout-ready` when its script
   has loaded, and `scout:signed-out` with a nonce and the result `ok`. The
   launchpad's page posts `scout:sign-out` with that nonce and the recipe to the
   sign-out page. **Why:** the launchpad's page needs each service host's result
   before step 2. The launchpad accepts the two messages only from the sign-out
   frame's own window and the service host's origin, one answer per sign-out frame and
   only with that frame's nonce; the script accepts the start message only from its
   parent window and the launchpad's origin, and posts only to the launchpad's origin.
   A service itself posts none of the new messages, and the three messages of the
   services keep their rules.
5. **Consequences**, sign-in at the top level: "A service's own session ending inside
   its frame is for that service to handle." The sentence still holds for a service
   session that ends by itself while the user works. At Sign out, the launchpad now
   ends each service's session through the sign-out page. **Why:** a service session
   that outlives Sign out keeps the user signed in to that service on that browser.

### Why

- The launchpad page's CSP allows frames of `https://*.<launchpad host>` but allows
  `fetch` only to the launchpad's own host, so the launchpad's own page cannot call a
  service's logout. A frame on the service's host can, with the service's cookies and
  storage.
- Requirement 5 (one mechanism on every site) still holds: the same code runs on every
  site and with both edges, and no setting turns Sign out on or off. Scout's own chips
  name their recipes in the field `signOut`; a chip without the field gets no sign-out
  frame because the launchpad knows no logout for that service (for example a
  Pluggable App), not because a site chose so. On AWS a service host without the
  `fixed-response` rule does not turn Sign out off either: steps 2 and 3 still run,
  and only that service keeps its login. The rule is part of each AWS edge in the same
  way as the deep-link rules.

### Alternatives rejected

| Alternative | Reason for rejecting it |
|---|---|
| Keycloak front-channel logout (at its own logout, Keycloak loads each client's front-channel logout URL in a frame of Keycloak's page) | Each service would need a front-channel logout endpoint of its own, and the frames would run during Keycloak's logout, after the Keycloak login has ended: the launchpad could not wait for each service, start the Notebooks hub last, or see which services confirmed. |
| Keycloak back-channel logout (Keycloak calls each client's back-channel logout URL from Keycloak's server) | The call ends only a session on the service's server. The service login that a browser holds (a token in `localStorage`, Temporal UI's stored login) stays, and each service would need a back-channel endpoint of its own. |
| `Clear-Site-Data` response header | Chromium clears the whole registrable domain, so one service's answer would also remove the launchpad's and every other service's state at once, including the shared login before the other services ran their logout. The header also removes no server-side session. |
| A per-site switch to turn the sign-out frames on | Requirement 5: one mechanism on every site. A switch would leave sites that never turn it on with service logins that outlive Sign out. |
| A static script file (`public/_scout/signout.js`) | One TypeScript source, served by a route, keeps the script under the launchpad's type checks and unit tests; a static file would be a second copy without them. The AWS `fixed-response` rules do hold a copy, but only of the sign-out page's HTML (one `<script>` tag, no logic); the script itself has one source. The unit test "AWS rules carry the page" (`launchpad/src/lib/signout/page.test.ts`) fails when a rule's copy differs from the HTML that the TypeScript source builds. |

### Consequences

- Every service with a sign-out recipe must keep the 401 rule of
  `docs/internal/authentication.md`: no request of the sign-out page may reach a route
  where a 401 answer passes through the `oauth2-proxy-error` middleware, because that
  middleware's sign-in page deletes the shared-login cookie in the middle of Sign out.
- Sign out removes all browser storage of each service host, so text that a user typed
  and a service kept only in the browser is lost. Sign out also stops the user's
  notebook servers, and may take up to 17 s with a Notebooks hub sign-out frame (5 s
  without).
- On AWS, the shared login of every service host other than the launchpad's,
  Analytics' and Report Viewer's stays after Sign out for a limited time (at least the
  realm's access-token lifespan of 300 s, at most the load balancer's session time-out
  of 8 hours; `docs/internal/authentication.md`, section "Not Covered"). A service
  with its own service login still asks for that login.
- A service whose sign-out frame does not confirm keeps the user's service login until
  the service's own time limit; Sign out itself still finishes.
- On AWS, a service host without the `fixed-response` rule gets a sign-out frame that
  loads no sign-out page and counts as `no-answer`. When a Scout release changes the
  sign-out page, a site refreshes its own copies of the rule.
