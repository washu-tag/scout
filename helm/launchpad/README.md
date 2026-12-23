# launchpad

Scout's landing page. Beyond the Next.js app itself, this chart wires the runtime
catalog that fills the page (ADR 0034):

- **`templates/configmap-catalog.yaml`** — the launchpad's *own* chips (the core,
  imaging, admin and more section definitions from `catalog.groups`, Analytics,
  Code, Users), mounted directly into the pod at `/app/config/catalog`. The
  direct mount is the
  availability floor: the kubelet guarantees it exists, so the core page renders
  even when discovery is broken.
- **A kiwigrid/k8s-sidecar container** (`catalog.discovery.*` values) — watches
  ConfigMaps labelled `launchpad.scout.xnat.org/catalog: "true"` across namespaces and
  materializes their data keys into an emptyDir at `/app/config/discovered`. This is
  how every other component's chips arrive; nothing else on the page is configured
  here.
- **`templates/rbac.yaml`** — the ClusterRole/ClusterRoleBinding (ConfigMaps
  get/list/watch, cluster-wide) the sidecar needs, attached to the pod's
  ServiceAccount. Authored explicitly so the grant stays visible; scope it down by
  setting `catalog.discovery.namespace` to a comma-separated list instead of `ALL`.

The app reads the directories named in `LAUNCHPAD_CATALOG_DIRS` (set by
`templates/deployment.yaml`; earlier directories win group-definition conflicts),
revalidating on a ~10 s cadence — catalog changes propagate without a pod restart.

To put a service on the page, do not edit this chart: ship a labelled ConfigMap with
that service. Authoring guide and schema:
`docs/source/customize/launchpad-chips.md`.

`catalog.groups` holds the launchpad's own sections, keyed by group id, with the group
fields of that guide. They win over any other document's definition of the same id, so a
site changes them here, not with a ConfigMap. A site's values merge over the defaults one
field at a time, and a null removes a field. For example, to show `core` as the
full-width Core Services section with a documentation link:

```yaml
catalog:
  groups:
    core:
      title: Core Services
      description: Essential tools for data exploration and analysis
      maxColumns: null
      width: null
      railTitle: null
      footerLink:
        text: New to Scout? Check out our documentation
        url: https://washu-scout.readthedocs.io/en/latest
```

`catalog.imaging.title` and `catalog.imaging.description` are older names for
`catalog.groups.imaging.title` and `description`; a non-empty value there wins, unless
`catalog.groups.imaging` is null, which removes the group.

In-app notices (ADR 0043) are off unless `notifications.enabled` is set. Then the
launchpad reads `LAUNCHPAD_DATABASE_URL` from `notifications.database.existingSecret`,
and a second sidecar, with the catalog sidecar's image and ClusterRole, collects
ConfigMaps labelled `launchpad.scout.xnat.org/notifications: "true"` into
`/app/config/notification-senders`. On aws, `notifications.database.rdsIamAuth` logs in with RDS IAM
auth tokens instead of a password (`deploy/required-secrets.md`). Sender guide:
`docs/source/customize/launchpad-notifications.md`.

`jupyterServerLifetimeUrl` points the launchpad at the Jupyter server lifetime service. Set, the
rail's Code item and the Code chip's card show the user's Code server, with Open and Stop
controls; empty hides them. Ansible sets it when `jupyter_server_lifetime_enabled` is on.
For `npm run dev`, `LAUNCHPAD_JUPYTER_SERVER_LIFETIME_URL=mock` serves canned states
(`launchpad/.env.example`).

Everything else (`auth.*`, ingress, favicon route, image, probes) is conventional and
documented inline in `values.yaml`.
