# Add a Chip to the Scout Launchpad

The launchpad renders its tiles ("chips") and sections ("groups") from catalog documents
it discovers at runtime. To put a service on the page, publish a ConfigMap — in your
service's own namespace — labelled `launchpad.scout.xnat.org/catalog: "true"`. The
launchpad imports it within seconds. No launchpad configuration, rebuild, or restart is
involved, and deleting the ConfigMap removes the chip.

This works the same for Scout's own components, for site-installed services, and for
anything else running in the cluster: presence on the landing page follows
installation.

## A minimal example chip

```yaml
apiVersion: v1
kind: ConfigMap
metadata:
  name: my-service-launchpad # convention: <component>-launchpad
  namespace: my-service
  labels:
    launchpad.scout.xnat.org/catalog: 'true'
data:
  apps.yaml: |
    apiVersion: launchpad.scout.xnat.org/v1alpha1
    kind: Catalog
    chips:
      - id: my-service
        title: My Service
        description: One line about what it does
        icon: beaker
        tone: violet
        link: { subdomain: my-service }
        group: more
```

`kubectl apply` that and a "My Service" card appears on the launchpad, in the **More**
section — `more` is the default group, defined by the launchpad's own catalog. See
[groups](#groups-defining-a-section) to put the chip in a section of your own.

Ship it however you deploy: a template in your Helm chart (so uninstalling the chart
removes the chip), a Flux-reconciled manifest, or — for Scout-internal roles — the
`scout_common` `launchpad_catalog` task.

## The Catalog document

Each `data` key in the ConfigMap holds one YAML **catalog document**:

```yaml
apiVersion: launchpad.scout.xnat.org/v1alpha1 # required, exactly these two values
kind: Catalog
chips: [] # tiles
groups: [] # section definitions (only when introducing a section)
```

A document with any other `apiVersion` or `kind` is skipped. Unknown fields inside a
known version are ignored (with a logged warning), so a newer document still renders its
basics on an older launchpad. The exceptions are [`users`](#chips-for-named-users),
which needs `apiVersion: launchpad.scout.xnat.org/v1alpha2` or later, and
[`roles`](#chips-for-role-holders), which needs `v1alpha3`.

## Chip fields

| Field            | Required | Default   | Notes                                                                                                                                           |
| ---------------- | -------- | --------- | ----------------------------------------------------------------------------------------------------------------------------------------------- |
| `id`             | yes      | —         | Lowercase DNS-label-style slug (`[a-z0-9-]`, max 63). Duplicate ids within one document reject the later chip.                                   |
| `title`          | yes      | —         | Max 60 characters (longer is truncated).                                                                                                         |
| `link`           | yes      | —         | Exactly one destination — see [links](#links).                                                                                                   |
| `description`    | no       | `""`      | One line, max 200 characters.                                                                                                                    |
| `icon`           | no       | `app`     | A name from the [icon registry](#icons-and-tones).                                                                                               |
| `iconData`       | no       | —         | `data:image/(png\|jpeg\|svg+xml);base64,…`, max 16 KiB. Wins over `icon`.                                                                        |
| `tone`           | no       | `indigo`  | One of `indigo emerald amber violet rose cyan red orange slate`.                                                                                 |
| `badge`          | no       | —         | `{text, tone}`: a short status beside the title, such as "Draft". `text` max 24 characters; `tone` as above, default `slate`.                   |
| `stage`          | no       | —         | `early-access` or `beta`: how far along the app is, shown as a pill on the chip's top edge (after the title in rows). Not a status; that's `badge`. |
| `newTab`         | no       | `true`    | Open a `url` destination in a new tab. Other destinations open inside the launchpad — see [links](#links).                                       |
| `sandbox`        | no       | `false`   | Open the framed app in a sandbox that can't open popups or navigate the launchpad window. For apps that render untrusted content, such as chat. |
| `crossOriginClipboard` | no | `false` | Let the framed app use the clipboard and fullscreen on any Scout subdomain its frame moves to, not only its own. For apps that redirect to per-user subdomains, such as JupyterHub. |
| `group`          | no       | `more`    | Which section the chip renders in.                                                                                                               |
| `weight`         | no       | `100`     | Lower renders first; ties break by title, then id.                                                                                               |
| `audience`       | no       | `user`    | `user` (any authenticated user) or `admin`. This is display filtering only — your service must still enforce its own access.                     |
| `enabled`        | no       | `true`    | Set `false` to hide a shipped chip without deleting the ConfigMap (useful when your chart gates the chip on a value).                            |
| `users`          | no       | —         | `v1alpha2` or later documents only. Usernames that see the chip; nobody else does. See [chips for named users](#chips-for-named-users).         |
| `roles`          | no       | —         | `v1alpha3` documents only. Keycloak realm roles; only users holding one of them see the chip. See [chips for role holders](#chips-for-role-holders). |
| `signOut`        | no       | —         | Any `apiVersion`. The sign-out recipe that the launchpad runs on the chip's host when the user clicks **Sign out**. Only on a chip with a `link.subdomain`; on a `path` or `url` link the field is dropped and reported. See [sign out](#sign-out). |

A `stage` sits on the top edge of a card or tile, and after the title in a row; a `badge`
stays beside the title:

![An "Early access" stage on a card, a row and a tile, beside two status badges](../images/launchpad/stage.png)

Invalid values in the optional presentation fields fall back to their defaults (the
chip still renders, and the problem is reported — see
[troubleshooting](#troubleshooting)). A chip without a valid `id`, `title`, and `link`
is skipped entirely — and so is a chip with an invalid `audience`, `enabled`, `users`,
`roles` or `sandbox`: visibility and the sandbox fail closed, because a typo there must not
widen who sees the chip or drop its sandbox.

### Chips for named users

A chip with `users` shows only to the users it lists, matched against their Scout
username ignoring case. This suits a service that lists each person's own items, such as
the drafts they are writing or the ones waiting for their review. An empty list shows
the chip to nobody, and a section whose chips are all hidden from a viewer disappears
for them.

```yaml
apiVersion: launchpad.scout.xnat.org/v1alpha2
kind: Catalog
groups:
  - id: my-drafts
    title: My drafts
    weight: 5 # above Clinical
chips:
  - id: draft-chest-ct
    title: Chest CT review
    link: { subdomain: my-service, path: /drafts/chest-ct }
    group: my-drafts
    users: [alice, bob]
```

`users` is only valid in a `v1alpha2` or later document: a launchpad from before `users`
existed skips the whole document instead of showing its chips to everyone, and a `v1alpha1`
chip that sets `users` is skipped. Keep a service's other chips in a `v1alpha1` document
(a separate data key) so they still render on older launchpads. Like `audience`, this
only decides who sees the chip; your service must still check who may open the link.

### Chips for role holders

A chip with `roles` shows only to users holding one of the listed Keycloak realm roles,
matched exactly. The launchpad reads a user's realm roles from their access token when they
sign in, so a role shows up only if the realm puts it in the launchpad's token scope, and a
change takes effect at the next sign-in. XNAT's own chip works this way, with the role
`legacy-xnat`:

```yaml
apiVersion: launchpad.scout.xnat.org/v1alpha3
kind: Catalog
chips:
  - id: xnat
    title: Legacy XNAT
    link: { subdomain: xnat }
    group: imaging
    roles: [legacy-xnat]
```

`roles` needs a `v1alpha3` document, for the same reason `users` needs `v1alpha2`. Being an
admin doesn't widen it, and like `audience` it only decides who sees the chip.

### Sign out

A **login** below is what a program (an app, Keycloak or the edge) keeps so that it knows
who the user is: a cookie, a session on the program's server, or a token in the browser's
storage. **On-prem** means Scout's Ansible deployment and the mode `on-prem` of Scout's
Flux deployment (the `deploy/` folder of the Scout repository); **on AWS** means that
deployment's mode `aws`. "Sign out" in plain text
means everything that one click on the launchpad's **Sign out** button starts.

When a user clicks **Sign out** on the launchpad, the launchpad first ends the user's login
in each app whose chip has a `signOut` field, then ends the user's Keycloak login, and last
ends the **shared login**: the login that the edge checks. The **edge** is the program in
front of the app hosts that checks every request: on-prem, Traefik with oauth2-proxy
(Scout's sign-in proxy); on AWS, an AWS load balancer. An app whose chip has no
`signOut` field keeps its own login (see the list below the example).

For each chip with a `signOut` field, the launchpad loads the launchpad's sign-out page,
`/_scout/signout`, in a hidden frame on that chip's host. On-prem the edge sends the path
`/_scout/signout` of every app host to the launchpad; on AWS the load balancer answers the
path itself with a copy of the page, but only on hosts whose Ingress has a rule for the
path (see "Which hosts serve" below). Either way the page runs on the app's host, where the page can reach the app's
cookies and storage. The sign-out page then:

1. calls the logout request of that chip's app;
2. removes the host's browser storage: `localStorage`, `sessionStorage`, IndexedDB, caches,
   service workers, and the host's cookies that page scripts can read (the app's logout
   request removes the cookies that page scripts cannot read);
3. checks the result: for most recipes, whether the app still knows the user (the
   Orchestrator's recipe has no such check and only checks that the logout request got an
   answer);
4. reports the result to the launchpad.

When the check fails or the frame does not answer in time, the launchpad still goes on to
end the Keycloak login and the shared login; the user sees no message, and the browser
console of the launchpad's page shows one line per host (see the end of this section).

The removal also removes text that the user typed and the app kept only in the browser, and
the user sees no warning first. The Notebooks recipe stops the user's notebook servers.
Sign out takes at most 5 seconds, or at most 17 seconds when the launchpad has a chip with
`signOut: jupyterhub`, because JupyterHub stops the user's servers first.

`signOut` names a **recipe**: the launchpad's own description of one app's logout request
and of the request that checks whether the user is still signed in. The recipes are part
of the launchpad's code, so `signOut` accepts only these nine values. The column "Set by"
says who sets the value: "Scout's chip" means that the chip Scout ships for that app
already has the value, so a site does nothing. On AWS, the site deploys Monitor, Chat,
XNAT itself, with chips of its own; those chips need the value too.

| `signOut` | App (chip title) | Set by |
| --------- | ---------------- | ------ |
| `superset` | Analytics (Superset) | Scout's chip |
| `grafana` | Monitor (Grafana) | Scout's chip |
| `temporal-ui` | Orchestrator (Temporal UI) | Scout's chip |
| `open-webui` | Chat (Open WebUI) | Scout's chip |
| `xnat` | Legacy XNAT (XNAT) | Scout's chip |
| `jupyterhub` | Notebooks (JupyterHub's hub; the sign-out also stops and signs out the user's own notebook servers) | Scout's chip |
| `data-explorer` | Data Explorer | Scout's chip |
| `report-viewer` | Report Viewer | the site, on AWS only, through the Helm value `auth.signOutHosts` (below) |
| `minio` | Lake (MinIO console) | Scout's chip |

A chip of a site's own app sets the field like this; the field works in a document of
every `apiVersion`, `v1alpha1` included:

```yaml
apiVersion: launchpad.scout.xnat.org/v1alpha1
kind: Catalog
chips:
  - id: my-grafana # a site's own Grafana, beside Scout's Monitor chip
    title: Team dashboards
    link: { subdomain: team-grafana }
    signOut: grafana
```

- A chip without `signOut` gets no sign-out frame: Sign out does not end that app's own
  login, which lasts until the app's own session time-out. Pluggable Apps (apps that a
  site installs into Scout, see [Install a Pluggable App](install.md)) and other site apps
  have no recipe, so they get no frame. A site's chip for one of the apps in the table gets
  a frame only when the chip sets `signOut`.
- An unknown value: the chip stays, without the field and without a sign-out frame, and
  the [catalog diagnostics](#troubleshooting) report `invalid signOut (...); default used`
  (the field has no default: the chip has no `signOut`).
- `signOut` on a chip whose link is a `path` or a `url`: the chip stays, without the field
  and without a sign-out frame, and the catalog diagnostics report
  `signOut needs link.subdomain; ignored`.
- The launchpad runs the recipe for every chip that has a valid `link.subdomain` and
  `signOut` and whose field `enabled` is not `false`, whatever the chip's `audience`, `users` and `roles`, so an
  app the user can't see on the page is signed out too. A chip that the catalog skips (for
  example for an invalid `audience`, `users` or `roles`) still gets its sign-out frame, so a
  typo in those fields never leaves that app signed in.
- Every sign-out frame has the sandbox `allow-scripts allow-same-origin`, whatever the
  chip's own `sandbox` field says; the sandbox does not stop the removal.
- A launchpad from before `signOut` existed ignores the field and logs it as an unknown
  field.

Two launchpad Helm values go with the field. In the Ansible deployment and in the
Flux deployment's mode `on-prem`, both keep their defaults; in mode `aws`, Scout's
deployment files set `auth.signOutEdge: aws`, and the site sets `auth.signOutHosts` in its
launchpad values.

| Helm value | Default | Meaning |
| ---------- | ------- | ------- |
| `auth.signOutHosts` | `[]` | Extra sign-out frames for apps without a chip of their own: a list of `{label, signOut}`, where `label` is the host label (the first part of the host name: `report-viewer` for `report-viewer.<scout-host>`) and `signOut` one of the values above. An item with a bad label or an unknown value gets no frame and a catalog diagnostic with the item's label: launchpad admins see it in the problem panel on the page, and the launchpad's log shows it as a line `[catalog] SCOUT_SIGNOUT_HOSTS (<label>): ...`. |
| `auth.signOutEdge` | `on-prem` | The edge in front of the apps: `on-prem` (Traefik with oauth2-proxy) or `aws` (an AWS load balancer). With `aws` the launchpad uses the AWS form of the `superset` recipe. Any other value stops the Helm render. |

```yaml
auth:
  signOutEdge: aws
  signOutHosts:
    - { label: report-viewer, signOut: report-viewer }
```

Report Viewer has no chip of its own (Chat shows Report Viewer inside Chat's own page), so only
`auth.signOutHosts` gives Report Viewer a sign-out frame. On-prem Report Viewer needs no
frame: Report Viewer reads the user from the shared login, and Sign out ends the shared login.
An on-prem site that still lists Report Viewer gets a frame that never confirms (Report
Viewer's sign-out request answers 404 on-prem); the rest of Sign out runs as usual.

Which hosts serve `/_scout/signout`:

- **On-prem**, a Traefik route deployed with the launchpad serves the path on every
  single-label app host and every host of a user's own JupyterHub notebook server, but not on the hosts of
  Keycloak and oauth2-proxy, which keep their own routes. A site does nothing.
- **On AWS**, the load balancer serves the path only on the hosts whose Ingress has a rule
  for the path. Scout's own Ingresses for Analytics and the Orchestrator have the rule; the
  site adds the rule to each other app Ingress, which the site deploys itself (also for
  Scout apps such as Notebooks, Monitor, Chat or XNAT) (the README of the `deploy/` folder of the Scout repository says how). On a host
  without the rule, the frame loads no sign-out page and counts as `no-answer` after
  2 seconds; that app keeps its login, and the rest of Sign out runs.

To check a site, click **Sign out** with the browser console open. The launchpad logs one
line `[scout-signout] <host> <result> <ms>` per sign-out frame: `confirmed` (the check
passed), `not-confirmed` (the sign-out page ran but the check failed) or `no-answer` (no
answer in time, for example no rule for `/_scout/signout` on that host).

Sign out cannot end the user's login at the outside identity provider that Keycloak uses
(GitHub or Entra ID, for example). Users see no notice about this. On a shared computer, a
later sign-in through that provider may finish without a password. Tell those users to sign
out of the provider too, or set `keycloak_default_provider: ''`, so that Keycloak shows its
own sign-in page first.

### Links

A link is exactly one destination, in one of three shapes:

```yaml
link: { subdomain: my-service } # https://my-service.<scout-host>
link: { subdomain: temporal, path: /auth/sso } # subdomain plus a path suffix
link: { path: /admin/users } # same-origin path on the launchpad host
link: { url: https://example.com/docs } # absolute http(s) URL
```

You state a subdomain, never a hostname — the launchpad resolves it against the host
the browser is already on. Path suffixes matter for services with their own login
bootstrap (Temporal's `/auth/sso` is the canonical example: the bare subdomain lands on
an unauthenticated UI). Only `http(s)` URLs, rooted paths, and DNS-label subdomains
validate; anything else (e.g. `javascript:`) rejects the whole chip. A rooted path
means exactly one leading slash — protocol-relative `//host` values, which the browser
would resolve off-site, are rejected too.

Every chip also appears in the launchpad's navigation rail: the `core` group's chips at
the top, then one entry per other group, a menu when it has more than one chip, with
admin-only groups last. A group with a `railTitle` lists its chips one by one under that
title instead, and a group with `railMenu` is listed in that group's menu. A subdomain
destination opens inside the launchpad, framed next to the rail, so your service must allow the
launchpad to frame it. On-prem, the `security-headers` middleware from
[service authentication](service-authentication.md) does that. A path destination is a
launchpad page and renders with the rail. A `url` destination opens on its own,
following `newTab`.

Start every page of your service with the [app bar](launchpad-app-bar.md), laid out by
the page's own width rather than the window's. Inside the launchpad
the frame is the window less the rail, and the launchpad's pages switch at the same
frame widths. Below 640px the rail folds into a menu button above the frame, which
then takes the window's full width. A service doesn't need to know whether it is
framed to get this right.

Links into your service that arrive from outside Scout, such as a bookmark or a link
someone shared, open inside the launchpad at the same page, and so does a new tab or
window that another Scout service opens. The edge sends top-level `GET` page loads
from anywhere but your own host to
`https://<launchpad host>/open/<service host>/<path>`, and the launchpad frames the
chip on that host whose path matches best. A URL on a single-label Scout subdomain that no
chip owns opens in a frame of its own, sandboxed like a chip with `sandbox: true`, with no
rail entry; any other URL, and Keycloak's and the sign-in proxy's hosts, go to the
launchpad's home page. Frame loads, form posts, fetch and XHR, and navigation within your own host
reach your service directly. A new tab your service opens to its own host isn't
redirected; to send it into the launchpad too, have a page that finds itself outside a
frame (`window.parent === window`) go to `https://<launchpad host>/open/<its host><its
path>`, as the address-bar script Scout ships for its own apps does. The edge can't tell a sign-in callback or a download from any other
page load: one that arrives at the top level opens in your frame too. On-prem, Traefik
does this for every single-label Scout subdomain. On other edges, the Ingresses of
framed services carry the label `launchpad.scout.xnat.org/deep-link: "true"` so an edge
overlay can find them.

While your service is framed, the launchpad's address bar shows the page the service
was opened at. To keep it in step as users move around, post the page's address to the
launchpad whenever it changes:

```js
window.parent.postMessage(
  { type: 'scout:location', href: window.location.href },
  'https://scout.example.edu', // the launchpad's origin
);
```

Name the launchpad's origin rather than `'*'`, and send nothing but these messages. The launchpad
accepts the message only from your chip's frame and only for an address on your
chip's host or one of its subdomains, so content your page nests from another origin
cannot move it. It keeps the path, query and fragment, which then appear in the
launchpad's address bar and history, so don't report addresses with secrets in them.

A page that can't run your script can't report itself. To keep the address bar right
when a link leads to one, post where a navigation is going just before it leaves:

```js
window.parent.postMessage(
  { type: 'scout:leaving', href: destinationUrl },
  'https://scout.example.edu', // the launchpad's origin
);
```

The launchpad checks it like `scout:location` and shows that address only if your
frame then loads a new page within 30 seconds; a `scout:location` from the new page
replaces it. Send it for link navigations only, not form posts or downloads.

To send users to another Scout page, for example a button that opens a result in
another service, ask the launchpad to open it instead of opening a new tab:

```js
window.top.postMessage(
  { type: 'scout:open', href: 'https://xnat.scout.example.edu/data/projects/P1' },
  'https://scout.example.edu', // the launchpad's origin
);
```

The launchpad opens the page in the chip that owns it and answers the sender with
`{ type: 'scout:opened', href }`. `href` can also be the launchpad's own address for a
chip's page, `https://scout.example.edu/app/<chip id>/<path>`, so you can link to
another service by its chip id without knowing its host. It accepts the request from any frame, nested ones
included, whose origin is the launchpad's or a single-label subdomain of its host,
except a chip with `sandbox: true`, and ignores pages no chip owns. Without an answer,
open the page as you otherwise would. This also works from a page your service shows
inside another service's sandboxed frame, as report-viewer does inside chat, where a
new tab would inherit the sandbox, as long as that frame keeps your origin.

## Groups: Defining a section

Chips are grouped on the page into sections called Groups. A chip references a group id;
if it references an undefined group the launchpad creates a new one with that id.

The launchpad defines these sections itself, so any chip can join one by its id. The ids
are stable, but a site can change any other field of these sections, such as a title,
width or weight ({ref}`Launchpad Sections <launchpad-sections>`). The table shows the
defaults:

| Group id  | Section       | Weight | For                                                      |
| --------- | ------------- | ------ | -------------------------------------------------------- |
| `core`    | Clinical      | 10     | Tools on the identified radiology reports                |
| `imaging` | Research      | 15     | XNAT and other research imaging services                 |
| `admin`   | Admin Tools   | 30     | Administrators' tools; the section shows only to admins |
| `more`    | More          | 40     | Chips that don't name a group                            |

You can also define a group of your own to control its header, position, and layout:

```yaml
groups:
  - id: research
    title: Research
    description: Study management and data requests
    icon: beaker
    weight: 25 # between Playbooks (20) and Admin Tools (30)
    layout: cards
```

| Field         | Required | Default                        | Notes                                                                                              |
| ------------- | -------- | ------------------------------ | -------------------------------------------------------------------------------------------------- |
| `id`          | yes      | —                              | What chips reference.                                                                               |
| `title`       | yes      | —                              | Section heading, max 60 characters.                                                                 |
| `description` | no       | `""`                           | Section subtitle, max 200 characters.                                                               |
| `icon`        | no       | `folder`                       | Small icon beside the heading.                                                                      |
| `weight`      | no       | `100`                          | Section order on the page.                                                                          |
| `layout`      | no       | `cards`                        | `cards` (large), `carousel` (large cards in one row that scrolls sideways, with arrow buttons), `rows` (compact list with arrows), or `tiles` (compact grid). A launchpad from before `carousel` shows `cards` with a diagnostic. |
| `maxColumns`  | no       | `cards` and `carousel` 3, `tiles` 2, `rows` 1 | Rendered columns = `min(visible chips, maxColumns)`; for `carousel`, the cards shown across before the row scrolls. |
| `width`       | no       | `full`                         | Consecutive `half` groups pair side by side; an unpaired `half` renders full.                       |
| `audience`    | no       | `user`                         | A group also hides automatically whenever it has no visible chips.                                  |
| `railMenu`    | no       | —                              | Another group's id: the rail lists this group in that group's menu, under its own heading, rather than as its own entry. Ignored when that group isn't shown or has a `railTitle`. |
| `railTitle`   | no       | —                              | A short label, max 24 characters: the rail lists the group's chips one by one under it, rather than as one entry. |
| `footerLink`  | no       | —                              | A link in the section heading, and beside the group's heading in a rail menu: `{text, url}`, opened in a new tab, or `{text, link}` with a chip destination (see [links](#links)), so a Scout service opens inside the launchpad under the section's rail entry. A launchpad from before `link` drops a `{text, link}` footerLink with a diagnostic. |

Several documents may define the same group id (two services can both put chips in
`research` and both ship the definition). The launchpad's own catalog wins a definition
conflict, then the lowest `weight`, deterministically; chips from all sources land in
the group regardless. So a ConfigMap can't redefine the launchpad's own sections.

## Icons and tones

Icons come from a curated registry bundled into the launchpad image
(`launchpad/src/lib/catalog/icons.tsx`) — inline SVGs, no network fetches, so the page
works air-gapped. The generic glyphs are
[Heroicons](https://github.com/tailwindlabs/heroicons) v1 (MIT) and the brand marks are
[Simple Icons](https://simpleicons.org/) (CC0), both shipped via the
[react-icons](https://react-icons.github.io/react-icons/) package — but the *names*
below are Scout's own, so use this gallery rather than the upstream sites. It is
generated from the registry itself (`npm run docs-assets` in `launchpad/`), so what you
see is exactly what renders:

<!-- generated:icons:start — npm run docs-assets in launchpad/ -->

| Icon | Name | Icon | Name | Icon | Name |
| --- | --- | --- | --- | --- | --- |
| ![academic-cap](../images/launchpad/icons/academic-cap.svg) | `academic-cap` | ![app](../images/launchpad/icons/app.svg) | `app` | ![archive](../images/launchpad/icons/archive.svg) | `archive` |
| ![beaker](../images/launchpad/icons/beaker.svg) | `beaker` | ![bell](../images/launchpad/icons/bell.svg) | `bell` | ![book-open](../images/launchpad/icons/book-open.svg) | `book-open` |
| ![calendar](../images/launchpad/icons/calendar.svg) | `calendar` | ![chart](../images/launchpad/icons/chart.svg) | `chart` | ![chart-bar](../images/launchpad/icons/chart-bar.svg) | `chart-bar` |
| ![chat](../images/launchpad/icons/chat.svg) | `chat` | ![clipboard-check](../images/launchpad/icons/clipboard-check.svg) | `clipboard-check` | ![clock](../images/launchpad/icons/clock.svg) | `clock` |
| ![cloud](../images/launchpad/icons/cloud.svg) | `cloud` | ![cog](../images/launchpad/icons/cog.svg) | `cog` | ![collection](../images/launchpad/icons/collection.svg) | `collection` |
| ![cube](../images/launchpad/icons/cube.svg) | `cube` | ![database](../images/launchpad/icons/database.svg) | `database` | ![docker](../images/launchpad/icons/docker.svg) | `docker` |
| ![document-text](../images/launchpad/icons/document-text.svg) | `document-text` | ![download](../images/launchpad/icons/download.svg) | `download` | ![external-link](../images/launchpad/icons/external-link.svg) | `external-link` |
| ![eye](../images/launchpad/icons/eye.svg) | `eye` | ![film](../images/launchpad/icons/film.svg) | `film` | ![folder](../images/launchpad/icons/folder.svg) | `folder` |
| ![github](../images/launchpad/icons/github.svg) | `github` | ![globe](../images/launchpad/icons/globe.svg) | `globe` | ![grafana](../images/launchpad/icons/grafana.svg) | `grafana` |
| ![heart](../images/launchpad/icons/heart.svg) | `heart` | ![jupyter](../images/launchpad/icons/jupyter.svg) | `jupyter` | ![key](../images/launchpad/icons/key.svg) | `key` |
| ![kubernetes](../images/launchpad/icons/kubernetes.svg) | `kubernetes` | ![lightning-bolt](../images/launchpad/icons/lightning-bolt.svg) | `lightning-bolt` | ![link](../images/launchpad/icons/link.svg) | `link` |
| ![mail](../images/launchpad/icons/mail.svg) | `mail` | ![minio](../images/launchpad/icons/minio.svg) | `minio` | ![photograph](../images/launchpad/icons/photograph.svg) | `photograph` |
| ![postgresql](../images/launchpad/icons/postgresql.svg) | `postgresql` | ![puzzle](../images/launchpad/icons/puzzle.svg) | `puzzle` | ![python](../images/launchpad/icons/python.svg) | `python` |
| ![search](../images/launchpad/icons/search.svg) | `search` | ![server](../images/launchpad/icons/server.svg) | `server` | ![shield-check](../images/launchpad/icons/shield-check.svg) | `shield-check` |
| ![sparkles](../images/launchpad/icons/sparkles.svg) | `sparkles` | ![table](../images/launchpad/icons/table.svg) | `table` | ![temporal](../images/launchpad/icons/temporal.svg) | `temporal` |
| ![terminal](../images/launchpad/icons/terminal.svg) | `terminal` | ![upload](../images/launchpad/icons/upload.svg) | `upload` | ![user-group](../images/launchpad/icons/user-group.svg) | `user-group` |

<!-- generated:icons:end -->

Need a logo the registry lacks? Embed it as `iconData` (a base64 image data URI, 16 KiB
max) — or open a PR adding a name to `launchpad/src/lib/catalog/icons.tsx`.

Tones are named bundles of coordinated light- and dark-mode styling defined in
`launchpad/src/lib/catalog/tones.ts` over the
[Tailwind CSS default palette](https://tailwindcss.com/docs/colors). A chip's tone
drives its icon chip, hover border, and accents together — which is what keeps every
chip readable in both themes; there is no custom-color escape hatch. Each tone's
swatches show the icon-chip treatment (background, border, icon color) on a light card
and on a dark one — both halves ship in the same bundle, and the dark tokens' alpha is
composited over the real dark card surface, exactly as the browser renders it:

<!-- generated:tones:start — npm run docs-assets in launchpad/ -->

| Light | Dark | Name | Background | Icon color |
| --- | --- | --- | --- | --- |
| ![indigo light](../images/launchpad/tones/indigo.svg) | ![indigo dark](../images/launchpad/tones/indigo-dark.svg) | `indigo` | `bg-indigo-50` `dark:bg-indigo-950/40` | `text-indigo-600` `dark:text-indigo-400` |
| ![emerald light](../images/launchpad/tones/emerald.svg) | ![emerald dark](../images/launchpad/tones/emerald-dark.svg) | `emerald` | `bg-emerald-50` `dark:bg-emerald-950/40` | `text-emerald-600` `dark:text-emerald-400` |
| ![amber light](../images/launchpad/tones/amber.svg) | ![amber dark](../images/launchpad/tones/amber-dark.svg) | `amber` | `bg-amber-50` `dark:bg-amber-950/40` | `text-amber-600` `dark:text-amber-400` |
| ![violet light](../images/launchpad/tones/violet.svg) | ![violet dark](../images/launchpad/tones/violet-dark.svg) | `violet` | `bg-violet-50` `dark:bg-violet-950/40` | `text-violet-600` `dark:text-violet-400` |
| ![rose light](../images/launchpad/tones/rose.svg) | ![rose dark](../images/launchpad/tones/rose-dark.svg) | `rose` | `bg-rose-50` `dark:bg-rose-950/40` | `text-rose-600` `dark:text-rose-400` |
| ![cyan light](../images/launchpad/tones/cyan.svg) | ![cyan dark](../images/launchpad/tones/cyan-dark.svg) | `cyan` | `bg-cyan-50` `dark:bg-cyan-950/40` | `text-cyan-600` `dark:text-cyan-400` |
| ![red light](../images/launchpad/tones/red.svg) | ![red dark](../images/launchpad/tones/red-dark.svg) | `red` | `bg-red-50` `dark:bg-red-950/40` | `text-red-600` `dark:text-red-400` |
| ![orange light](../images/launchpad/tones/orange.svg) | ![orange dark](../images/launchpad/tones/orange-dark.svg) | `orange` | `bg-orange-50` `dark:bg-orange-950/40` | `text-orange-500` `dark:text-orange-400` |
| ![slate light](../images/launchpad/tones/slate.svg) | ![slate dark](../images/launchpad/tones/slate-dark.svg) | `slate` | `bg-slate-100` `dark:bg-slate-800` | `text-slate-600` `dark:text-slate-300` |

<!-- generated:tones:end -->

## Troubleshooting

The launchpad never lets one bad document break the page — it renders everything valid
and reports the rest. Checks, in the order problems actually occur:

1. **No label, no chip.** The ConfigMap must carry
   `launchpad.scout.xnat.org/catalog: "true"` exactly.
2. **YAML syntax error** — the whole document is skipped and the diagnostic includes
   line and column.
3. **Wrong `apiVersion` or `kind`** — the document is skipped.
4. **Chip missing `id`/`title`/valid `link`, with an invalid `audience`, `enabled`,
   `users` or `roles`, or with `users` or `roles` in a document older than they need** —
   that chip is skipped.
5. **Bad optional presentation field** (unknown icon or tone, overlong text) — the
   chip renders with defaults and the coercion is reported.
6. **Unknown `signOut` value, or `signOut` on a `path` or `url` link** — the chip renders
   without the field and gets no sign-out frame, and the problem is reported on the page
   and in the launchpad logs. A bad
   `auth.signOutHosts` item is reported the same way, with the item's label (log lines
   that start with `[catalog] SCOUT_SIGNOUT_HOSTS`).

Where diagnostics appear, most convenient first:

- **On the page**: launchpad admins (`launchpad-admin` role) see a "catalog entries
  reported problems" panel listing every skip and coercion with its source.
- **Launchpad logs**: `kubectl logs -n scout-core deploy/launchpad -c launchpad`
  (each line prefixed `[catalog]`) — also queryable in Grafana → Explore → Loki.
- Expect up to ~10 seconds of propagation after `kubectl apply` (sidecar write plus the
  launchpad's snapshot refresh).

Removal is deletion: uninstall whatever shipped the ConfigMap (or
`kubectl delete configmap <name>`) and the chip disappears. If your chip is created by
an Ansible role rather than a chart, deleting it on decommission is your role's
responsibility.

## Reference

- Design and rationale: ADR 0034 in the Scout repository
  (`docs/internal/adr/0034-runtime-configurable-launchpad-catalog.md`).
