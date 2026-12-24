# Add or Gate a Report-Viewer Search Action

The search-detail toolbar in report-viewer (Explain Search, Download CSV, and any
site-added buttons) is a data-driven catalog rendered by report-viewer's Helm chart.
Adding a new link or backend-call button, or restricting an existing one to a Keycloak
client role, is a `values.yaml` change plus `helm upgrade` — no report-viewer code
change or image rebuild.

The chart's own buttons come from a chart-rendered ConfigMap read once when the
report-viewer pod starts. A `helm upgrade` rolls the pod automatically (the chart hashes
the rendered config into a Deployment annotation), so changes take effect within the
normal pod restart window. A separately installed app can also ship its own button,
which report-viewer discovers at runtime without a restart; see
[Publishing a button from your own chart](#publishing-a-button-from-your-own-chart).

If report-viewer is deployed through this repo's Ansible role (the normal path — see
`ansible/roles/report_viewer`), configure this from `inventory.yaml` rather than editing
`helm/report-viewer/values.yaml` directly:

```yaml
# inventory.yaml
report_viewer_explain_search:
  requiredRole: report-viewer-admin
report_viewer_download_csv:
  enabled: false
report_viewer_custom_actions:
  - id: pacs-viewer
    title: Open in PACS
    url: https://pacs.example.org/
    requiredRole: report-viewer-admin
```

`report_viewer_explain_search`/`report_viewer_download_csv` are deep-merged onto chart
defaults (set only the field you're changing); `report_viewer_custom_actions` is passed
through as-is (it's a list, so it fully replaces the default empty list, not merged
per-entry). Every field shown below under `actions.*` in this guide is the same field
name whether it's set through one of these inventory variables or directly in
`values.yaml` — the rest of this guide describes the underlying chart shape those
variables render into. See `ansible/inventory.example.yaml` for a commented-out example
block, including the custom-action secrets shape.

On a GitOps install (the signed config artifact under `deploy/`), set the same chart keys
(`actions.explainSearch`, `actions.downloadCsv`, `actions.custom`, `actions.discovery`)
in an optional `report-viewer-site-values` ConfigMap, key `values.yaml`, in the analytics
namespace. A backend-call action's `invokeToken` is a credential, so put `actions.custom`
in the `report-viewer-site-secret-values` Secret (same key) instead; see "Report viewer
site values" in `deploy/README.md`.

```{warning}
**This entire feature, and report-viewer's browser-facing UI in general, is on-prem
only when deployed through Ansible**, though the reason has shifted. Visibility, `requiredRole`, and every button in
the toolbar are gated by a Bearer JWT report-viewer validates against Keycloak; Traefik's
report-viewer-scoped forwardAuth middleware injects that bearer on every request through
the ingress, including the SPA's own, so the auth mechanism itself no longer structurally
depends on Traefik the way the old oauth2-proxy-header path did (ADR 0039's original
limitation). What's still missing is simpler: **the Ansible role ships no aws-mode
Ingress for report-viewer** (ADR 0035's Consequences list only Superset and Keycloak as
landed there). If you're deploying report-viewer in aws mode through Ansible, nothing
here will be reachable at all — not because the auth check can't work, but because
there's no ingress path for aws-mode traffic to reach report-viewer in the first place.
The GitOps config artifact closes that gap: its aws edge adds an ALB Ingress with
Keycloak OIDC and sets `REPORT_VIEWER_FORWARDED_TOKEN_HEADER` to the ALB's forwarded
access token (`X-Amzn-Oidc-Accesstoken`), which Path 1 already supports.
```

## Toggling and gating the built-in buttons

Explain Search and Download CSV are always in the catalog unless disabled:

```yaml
actions:
  explainSearch:
    enabled: true
    requiredRole: '' # e.g. report-viewer-admin
  downloadCsv:
    enabled: true
    requiredRole: ''
```

Set `enabled: false` to remove a button entirely, or `requiredRole` to restrict it to
callers holding that Keycloak client role (empty means visible to every authenticated
user). These are objects, not plain booleans, specifically so you can override just one
field — Helm deep-merges map values, so setting `downloadCsv.requiredRole` doesn't
require restating `explainSearch` or anything in `custom` below.

## Adding a new button: `actions.custom`

`actions.custom` is a list of site-authored entries. Two shapes are supported:

### `open-url` — a static link

```yaml
actions:
  custom:
    - id: pacs-viewer
      title: Open in PACS
      url: https://pacs.example.org/
      weight: 50
      requiredRole: report-viewer-admin
```

| Field          | Required | Default | Notes                                                                               |
|----------------|----------|---------|--------------------------------------------------------------------------------------|
| `id`           | yes      | —       | Duplicate ids (against a built-in or another custom entry) reject the later one.      |
| `title`        | yes      | —       | Button label.                                                                         |
| `url`          | yes      | —       | Must be `http(s)` with a real host — `javascript:`/`data:` and similar are rejected.  |
| `weight`       | no       | `100`   | Lower renders first; ties break by title, then id.                                    |
| `requiredRole` | no       | —       | Keycloak client role required to see the button (see [Gating](#gating-with-requiredrole)). |

The SPA opens `url` in Scout's launchpad when a launchpad app owns it, otherwise via a
real navigation, with an always-shown copy-link fallback — see
[Opening links from the chat embed](#opening-links-from-the-chat-embed).

### `backend-call` — hand off to a separate service

```yaml
actions:
  custom:
    - id: my-app
      title: Open in My App
      actionType: backend-call
      endpointUrl: http://my-app.<namespace>.svc.cluster.local:8000/invoke
      invokeToken: <a generated secret>
      requiredRole: report-viewer-admin
```

| Field                                    | Required | Default | Notes                                                                                                               |
|------------------------------------------|----------|---------|---------------------------------------------------------------------------------------------------------------------|
| `id`, `title`, `weight`, `requiredRole`  | —        | —       | Same as `open-url` above.                                                                                           |
| `endpointUrl`                            | yes      | —       | POSTed to when the button is clicked. Must be `http(s)` with a real host.                                           |
| `invokeToken`                            | no       | —       | Forwarded as `X-Report-Viewer-Action-Token`. See [Securing a backend-call target](#securing-a-backend-call-target). |

report-viewer POSTs
`{search_id, sql, username, reports, cohort_truncated, filters, dropped_report_count}` to
`endpointUrl` — `reports` is the resolved cohort as
`{primary_report_identifier, accession_number}` pairs, not just the raw SQL, capped at
the same row limit the SPA itself uses (`REPORT_VIEWER_MAX_COHORT_ROWS`, 50000 by
default). `cohort_truncated` is `true` when the real cohort is larger than that cap —
`reports` is a prefix, not the complete set, and your service should account for that
(e.g. surface it to the user, or fail rather than silently act on a partial cohort)
rather than assuming `reports` is always exhaustive. Your service returns
`{"url": "..."}`, and the SPA opens it the same way as an `open-url` action.
report-viewer never inspects what your service actually does with the cohort.

`reports` reflects whatever the SPA is currently showing, not necessarily the whole
saved search: if the user has active client-side filters on the results grid, the SPA
sends only the currently-visible rows' ids, and report-viewer intersects that against
the real (Trino-resolved) cohort before forwarding. A submitted id is never trusted on
its own: one missing from the cohort (the data changed since the page loaded, or a
search that isn't repeatable re-ran differently) is looked up directly as the user, so
OPA decides, and sent only if the user can read it. Ids the user can't read, or that no
longer exist, aren't sent; the user is warned how many, and `dropped_report_count`
gives your service the same number (0 when none were dropped). Clicking a backend-call
button always means "these studies" — whatever's currently filtered — the same scope
Download CSV already exports,
not "the entire search" regardless of what's on screen. The cohort comes from the same
cached result the page loaded, when it's still cached, so a click acts on the rows the
user is looking at.

`sql` is the saved search before those filters. `filters` lists them as readable text,
one entry per filter (for example `modality in (CT, MR)`), and is empty when none are
active. If your service records the query behind a cohort, record `filters` alongside
`sql`. The text comes from the browser; report-viewer forwards at most 16 entries, cuts any
entry over 10,000 characters to that length ending in `…`, and does not check it against
`reports`.

There is no values field for a `client`-type action (page-specific frontend logic, like
Download CSV) — that needs a handler already registered in report-viewer's own
frontend, so it structurally can't be added through chart values.

## Publishing a button from your own chart

A separately installed app can ship its button in its own chart instead of asking a site
admin to add it to `actions.custom`. Publish a ConfigMap labeled
`report-viewer.scout.xnat.org/actions: "true"` in the app's own namespace. Each data key
holds one `ActionCatalog` document:

```yaml
apiVersion: v1
kind: ConfigMap
metadata:
  name: my-app-report-viewer-actions
  namespace: my-app
  labels:
    report-viewer.scout.xnat.org/actions: 'true'
data:
  actions.yaml: |
    apiVersion: report-viewer.scout.xnat.org/v1alpha1
    kind: ActionCatalog
    actions:
      - id: send-to-my-app
        title: Send to My App
        actionType: backend-call
        endpointUrl: http://my-app-invoke.my-app.svc:8002/invoke
        requiredRole: report-viewer-admin
        invokeTokenSecret:
          name: my-app-invoke-token
          key: token
```

The fields are the ones `actions.custom` takes, in the same camelCase spelling. An
entry with a field report-viewer doesn't know is skipped and logged, so a misspelled
`requiredRole` (or the snake_case `required_role`) can't publish an ungated button. The
other differences:

| Field               | Notes                                                                                                                                         |
|---------------------|-----------------------------------------------------------------------------------------------------------------------------------------------|
| `id`                | Lowercase letters, digits and hyphens, up to 63 characters. report-viewer prefixes it with the ConfigMap's namespace (`my-app.send-to-my-app`), so apps in different namespaces can use the same id. Within one namespace, entries are read in ConfigMap name and data key order, and a later duplicate is skipped and logged. |
| `title`             | Up to 60 characters.                                                                                                                          |
| `weight`            | Orders the button among published ones. Published buttons always come after report-viewer's own, so they move into "More" first.             |
| `actionType`        | `open-url` (the default) or `backend-call`. A `client` action needs a handler in report-viewer's frontend, so it can't be published.          |
| `endpointUrl`       | On a `backend-call`, a Service in the ConfigMap's own namespace: `http(s)://<service>.<namespace>.svc[:<port>]/<path>`. Any other host is skipped and logged. A site admin can still point an `actions.custom` button anywhere. |
| `invokeTokenSecret` | Replaces `invokeToken`. Required on a `backend-call` action, and only allowed there: the `name` of a Secret in the ConfigMap's own namespace and its `key` (default `token`). |

The token never goes in the ConfigMap. Grant report-viewer's ServiceAccount `get` on
that one Secret, in the same chart:

```yaml
apiVersion: rbac.authorization.k8s.io/v1
kind: Role
metadata:
  name: my-app-invoke-token-reader
  namespace: my-app
rules:
  - apiGroups: ['']
    resources: [secrets]
    verbs: [get]
    resourceNames: [my-app-invoke-token]
---
apiVersion: rbac.authorization.k8s.io/v1
kind: RoleBinding
metadata:
  name: my-app-invoke-token-reader
  namespace: my-app
roleRef:
  apiGroup: rbac.authorization.k8s.io
  kind: Role
  name: my-app-invoke-token-reader
subjects:
  - kind: ServiceAccount
    name: report-viewer
    namespace: scout-analytics
```

report-viewer always looks the Secret up in the namespace the ConfigMap is in, so a
document can't point it at another namespace's Secret. It reads the Secret on every
invoke, so a rotated token takes effect at once. If it can't read the Secret, the invoke
fails with a 502 and your endpoint isn't called.
[Securing a backend-call target](#securing-a-backend-call-target) applies unchanged:
your NetworkPolicy must still admit only report-viewer's pods.

report-viewer lists the labeled ConfigMaps through the Kubernetes API at most once every
30 seconds, in the background, so a published, changed or removed button shows up within
about that time. Requests keep using the last list while a new one is fetched, and when
the API can't be reached. The chart's `actions.discovery` values
control this (`report_viewer_action_discovery` from inventory):

```yaml
actions:
  discovery:
    enabled: true
    namespace: ALL # or a comma-separated list, e.g. my-app,other-app
    ttlSeconds: 30
```

Discovery lets any workload that can create a labeled ConfigMap in a listed namespace
add a button for users who hold its `requiredRole` (or for everyone, without one). A
published `backend-call` can only send the cohort to a Service in its own namespace, and
only with a token Secret that namespace grants report-viewer, so it also takes the rights
to create a Role and RoleBinding there. Narrow `namespace` if that is broader than your
site wants.

## Securing a backend-call target

`invokeToken` is the only credential report-viewer sends, and the only one your service
needs to check — reject any request that doesn't present the correct value as
`X-Report-Viewer-Action-Token`. It proves your service is being called by *something*
that knows the shared secret, nothing more; it doesn't carry identity or role
information, and your service isn't expected to independently re-verify either.

That's sufficient specifically because of where this endpoint should live, not because
the secret itself is strong: **your invoke endpoint must be structurally unreachable
except from report-viewer's own pod** — no public Ingress on that port, and a
NetworkPolicy restricting ingress to report-viewer's pod selector (see
`examples/xnat-explore-poc/helm/values.yaml`'s `networkPolicy` block for the pattern:
namespace + pod-label selector, not just a namespace-wide allow). Given that, the
realistic way `invokeToken` alone could be misused — it leaking in isolation (logs,
traces, a support bundle) to someone who *doesn't* also have a network path to your
endpoint — doesn't actually grant an attacker anything, since the secret alone can't
open a connection NetworkPolicy wouldn't otherwise block. report-viewer already enforces
`requiredRole` before ever calling your endpoint
(`scout_report_viewer.actions.list_actions`); as long as your endpoint is genuinely
unreachable from anywhere else, there's no independent check left for your service to
usefully add.

**What this boundary does and doesn't guarantee.** The invoke token plus your
NetworkPolicy together constrain *who* can reach your endpoint at all — they say nothing
about the specific content of a given request beyond "this came from something that
could reach this endpoint with the right token," which in a correctly-isolated
deployment means report-viewer itself. Report-viewer resolves the `reports` list from
Trino server-side, as the user, before sending it: the search's cohort, narrowed to the
visible ids, plus any visible ids outside it that the user can read. So every report
sent is one the user can read, but not necessarily one the search's `sql` returns now;
don't treat `reports` as proof of what that `sql` matched. This contract doesn't add any
further verification on top of trusting that resolution. If your target
needs a guarantee stronger than "report-viewer's own resolution and role check are
correct and its invoke endpoint is genuinely network-isolated," query Trino directly
instead of trusting this payload.

**How far to trust each field.** Report-viewer sets or checks some fields itself; others
come from the user and are only passed along.

| Field                  | Where it comes from                                            | What your service can rely on it for                                                                                                              |
|------------------------|----------------------------------------------------------------|---------------------------------------------------------------------------------------------------------------------------------------------------|
| `username`             | report-viewer, from the user's validated login                 | Who clicked.                                                                                                                                      |
| `search_id`            | report-viewer, the user's own saved search                     | Identifying the search.                                                                                                                           |
| `reports`              | report-viewer, resolved in Trino as the user                   | The reports to act on. Every one is readable by the user.                                                                                         |
| `cohort_truncated`     | report-viewer                                                  | Whether `reports` stopped at the row cap.                                                                                                         |
| `sql`                  | the user (or the chat on their behalf), when saving the search | Recording or showing the query. It's arbitrary SQL the user wrote: if you run it, run it in Trino as `username`, never with your own credentials. |
| `filters`              | the user's browser, on each click                              | Recording or showing what the user filtered. Not checked against `reports`: don't act on it or build queries from it.                             |
| `dropped_report_count` | report-viewer, counting ids the browser submitted              | Telling the user some reports weren't sent. A tampered request can inflate it, so treat it as informational.                                      |

`xnat-explore-poc` (`examples/xnat-explore-poc/`, including its `helm/` subdirectory) is a
reference implementation of all of this: a deliberately fake backend that checks the
shared token and nothing else, purely to demonstrate the contract. Read it before
building a real target.

## Gating with `requiredRole`

`requiredRole` filters what report-viewer's API returns — a caller without the role gets
a `GET /api/searches/{id}/actions` response that simply never includes the button, and
invoking a gated action you can't see 404s the same way a nonexistent one would. This is
server-side filtering, checked against the caller's real Keycloak client role
(`resource_access.report-viewer.roles` on the caller's Bearer JWT — Traefik's
report-viewer-scoped forwardAuth middleware injects a Keycloak-issued bearer on every
request through the ingress, including the SPA's own, so a client cannot forge this
claim by setting a header directly).

For `backend-call` actions specifically, this filter is also the actual enforcement
point, not just UX: `invoke_search_action` re-runs the same `requiredRole` check before
ever calling your endpoint, so a caller who can't see the button can't invoke it either.
Your service doesn't need to re-check roles itself — see
[Securing a backend-call target](#securing-a-backend-call-target) for what it should
check instead.

## Opening links from the chat embed

Inside chat, report-viewer runs in a sandboxed frame within chat's own sandbox, and
neither allows popups or moving the top window (ADR 0042). So from the chat embed:

- a target on a Scout host that a launchpad app owns (Datasets, XNAT, another framed
  service) opens in that app inside the launchpad, through the launchpad's `scout:open`
  message;
- any other target can't open a new tab or popup, whatever headers it sends; the
  always-shown copy-link fallback lets the user paste it themselves.

Opened outside chat (report-viewer's own page), a target opens in a new tab as usual.

## Troubleshooting

The action catalog degrades gracefully — one bad entry never blanks the whole toolbar.
Checks, in the order problems actually occur:

1. **Unparseable catalog file** (shouldn't happen from chart-rendered values, but would
   indicate a chart bug) — the entire catalog falls back to the two built-in defaults.
2. **An entry missing required fields, or with an unsafe `url`/`endpointUrl`** — that
   entry is skipped and logged; the rest of the catalog still renders.
3. **Duplicate `id`** (against a built-in or another custom entry) — the later entry is
   skipped and logged.
4. **Every action disabled** (`explainSearch.enabled: false`, `downloadCsv.enabled:
   false`, empty `custom`) — renders a genuinely empty toolbar, not a fallback to
   defaults; this is intentional, so a site can fully replace the toolbar.

Check report-viewer's logs (`kubectl logs -n scout-analytics deploy/report-viewer`,
also in Grafana → Explore → Loki) for skip/validation messages, and confirm the
rendered ConfigMap matches what you expect:

```bash
kubectl get configmap -n scout-analytics report-viewer-actions -o jsonpath='{.data.catalog\.yaml}'
```

For a published button, list what report-viewer can discover. Its log names each skipped
document or entry by `namespace/configmap/key`:

```bash
kubectl get configmap -A -l report-viewer.scout.xnat.org/actions=true
```

An invoke that fails with "its token is unavailable" means report-viewer couldn't read
the `invokeTokenSecret`: check the Secret's name and key, and the Role and RoleBinding
that grant report-viewer `get` on it.

## Reference

- Design and rationale: ADR 0039 in the Scout repository
  (`docs/internal/adr/0039-extensible-report-viewer-search-actions.md`).
