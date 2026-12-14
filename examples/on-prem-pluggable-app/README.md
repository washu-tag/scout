# Example Pluggable App

This code serves as a reference implementation for a Scout Pluggable App. It is a Helm chart that deploys a dummy service. The chart is where all the components live that make this a pluggable app. Those are the parts you'll need to copy and modify to create your own pluggable app.

This chart and the app is intentionally not installed in any production Scout. It can be deployed as a development aid, but its primary purpose is as a reference for pluggable app authors.

## On-prem only

This chart assumes a Scout deployed in on-prem mode, where Traefik is the ingress controller and OAuth2 Proxy gates every request through Traefik forwardAuth Middlewares. Three parts of the chart depend on that:

- The Middleware annotations in `values.yaml`, which put the app behind OAuth2 Proxy.
- The `X-Auth-Request-Preferred-Username` header `files/app.py` reads, which OAuth2 Proxy sets.
- `templates/networkpolicy.yaml`, which admits traffic only from Traefik.

In aws mode, Scout's services sit behind AWS ALB Ingresses using ALB-native OIDC instead. None of those Middlewares exist and no identity header is set, so this chart's Ingress will not work there. The launchpad chip, Keycloak fragment, client Secret, and RBAC do not depend on the edge and work the same in either mode.

## Pluggable App components

All the components that make a Helm chart into a Pluggable App. For more on each of these, see the docs on [Customizing and Extending Scout](https://washu-scout.readthedocs.io/en/latest/customize/index.html).


| File | Label | What it does |
| -- | -- | -- |
| `templates/launchpad-catalog.yaml`        | `launchpad.scout.xnat.org/catalog: "true"` | Puts a chip on the launchpad |
| `templates/keycloak-fragment.yaml`        | `keycloak.scout.xnat.org/fragment: "true"` | Creates the app's Keycloak client and roles |
| `templates/keycloak-client-secret.yaml`   | — | The Keycloak client's secret credential |
| `templates/keycloak-reconciler-rbac.yaml` | — | Gives the reconciler service permission to read the Secret |
| `templates/ingress.yaml`                  | — | Puts the app behind the oauth2-proxy edge gate via Traefik middleware annotations |
| `templates/deployment.yaml`               | `prometheus.io/*` pod annotations | Has Prometheus scrape the app's `/metrics` |
| `templates/networkpolicy.yaml`            | — | Admits Traefik, and Prometheus for scraping |
| `templates/grafana-dashboard.yaml`        | `grafana_dashboard: "1"` | Adds the dashboard in `files/dashboard.json` to Grafana |
| `templates/launchpad-notifications.yaml`  | `launchpad.scout.xnat.org/notifications: "true"` | Registers the app as a sender of launchpad notices (opt-in) |
| `templates/keycloak-principal-secret.yaml` | — | The AppPrincipal's credential, for reading the lake as the app (opt-in) |
| `templates/deployment.yaml`               | `trino.scout.xnat.org/client: "true"` pod label | Lets the app reach Trino (opt-in) |

The rest of the stuff in the chart—`deployment.yaml`, `service.yaml`, `app-configmap.yaml`, `files/app.py`—is more or less an ordinary service, with the caveat that it's a service that isn't built into a docker image and it doesn't do anything interesting.

### The Launchpad chip

Launchpad watches for ConfigMaps labelled with `launchpad.scout.xnat.org/catalog: "true"`, picks them up, and uses their contents to populate a Launchpad "chip" UI element. The contents of the ConfigMap need to be a `Catalog` following the instructions in [Launchpad Chips](https://washu-scout.readthedocs.io/en/latest/customize/launchpad-chips.html)

### The Keycloak client fragment

The Reconciler watches for ConfigMaps labelled with `keycloak.scout.xnat.org/fragment: "true"`, picks them up, and uses their contents to create a client and roles in Scout's Keycloak realm. The contents of the ConfigMap need to be a `Fragment` following the instructions in [Authenticate Users to Your Service](https://washu-scout.readthedocs.io/en/latest/customize/service-authentication.html).

### The Keycloak client secret + RBAC grant

The `Fragment` in the ConfigMap holds the name of a Secret holding the Keycloak client's secret key. Each Pluggable App creates that Secret in its own namespace, and `templates/keycloak-reconciler-rbac.yaml` grants the Reconciler service RBAC permissions to `get` that particular Secret.

The purpose of this is to keep the Reconciler's permissions scoped to only exactly those Secrets it needs to read. We don't want it to be able to read every Secret for every service in the whole platform. But it does need to be able to read the specific Secrets for the specific Keycloak clients for Pluggable Apps. So authors of those apps need to include the RBAC which grants those permissions to the Reconciler.

### Metrics

Prometheus scrapes any pod annotated with `prometheus.io/scrape: "true"`, at the port and path in `prometheus.io/port` and `prometheus.io/path`. The NetworkPolicy has to let the Prometheus server in too, or the scrape is silently blocked and the target shows as down. See [Monitoring](https://washu-scout.readthedocs.io/en/latest/customize/monitoring.html).

### The Grafana dashboard

Grafana watches every namespace for ConfigMaps labelled `grafana_dashboard: "1"` and loads each data key as a dashboard in the `Scout` folder. `files/dashboard.json` is ordinary dashboard JSON as exported from Grafana. Its data key and `uid` are prefixed with the app's name so they can't collide with Scout's own dashboards or another app's. Deleting the ConfigMap removes the dashboard.

### Launchpad notices (opt-in)

On a site with launchpad notices on (`enable_notifications`), install the chart with `notifications.enabled=true`. The fragment then sets `sendNotifications: true`, which gives the app's client a service account that can send, and `templates/launchpad-notifications.yaml` registers the app as a sender whose links open on its own subdomain. See [Send Notices to the Scout Launchpad](https://washu-scout.readthedocs.io/en/latest/customize/launchpad-notifications.html).

`send-notice.sh` sends a test notice as the app, to a username or to everyone holding one of its roles, and withdraws it. It is a dev aid, not part of the chart: it reads the app's client secret with `kubectl` and reaches the launchpad through a port-forward, so it needs `kubectl` access to the site, `curl` and `jq`.

```bash
./send-notice.sh your-scout-domain.org user alice
./send-notice.sh your-scout-domain.org role example-app-admin   # every Scout admin
./send-notice.sh your-scout-domain.org withdraw
```

### Reading the lake as the app (opt-in)

Install the chart with `trino.enabled=true` and the app shows how many rows the `patient_id_links` app view has, read from Trino as the app itself. That adds:

- An `AppPrincipal` in the fragment ConfigMap, `example-app-reader`, which names the app views it reads. It has a Secret of its own, which the RBAC grant also names.
- The `trino.scout.xnat.org/client` label on the pod, so the network lets it reach Trino.
- The `scout-internal-ca` ConfigMap, mounted to verify Trino's certificate.

`files/app.py` fetches a token with the principal's credentials and `scope=trino-audience`, then queries Trino without naming a user. `trino.url` and `trino.tokenUrl` are a default site's addresses; set them on a site that changed its namespaces. See [Query Trino from Your App](https://washu-scout.readthedocs.io/en/latest/customize/trino.html).

## Install

`domain` is the only required value.

On an Ansible-managed site, list it in `inventory.yaml` and run `make install-pluggable-apps` ([Install a Pluggable App](https://washu-scout.readthedocs.io/en/latest/customize/install.html)):

```yaml
pluggable_apps:
  - name: example-app
    namespace: scout-example
    chart: '{{ scout_repo_dir }}/examples/on-prem-pluggable-app'
    values:
      domain: '{{ server_hostname }}'
```

Or, on a GitOps site, add `flux/pluggable-apps.yaml` where the site defines its two site roots, and copy `flux/pluggable-apps/` to `pluggable-apps/` at the root of the site repo. This chart isn't published, so push it to a registry the site's Flux can reach, and put that URL and the digest `helm push` prints in `example-app.yaml`:

```bash
helm package examples/on-prem-pluggable-app
helm push example-pluggable-app-0.0.0-dev.tgz oci://<registry>/charts
```

Or install it by hand with helm:

```bash
helm install example-app examples/on-prem-pluggable-app \
  --namespace scout-example --create-namespace \
  --set domain=your-scout-domain.org
```

The app is then at `https://example-app.<domain>`, and a chip for it appears on the Launchpad.

To verify the installation worked:

```bash
# The fragment was accepted (look for FragmentApplied; FragmentInvalid,
# FragmentRejected and FragmentFailed each say why not)
kubectl describe cm -n scout-example example-pluggable-app-keycloak

# Inspect the reconciler's logs to see if the fragment was received, 
# read, and applied, or if an error occurred
kubectl logs -n scout-core deploy/keycloak-fragment-reconciler
```

## Uninstall

On an Ansible-managed site, set `state: absent` on the entry and run `make install-pluggable-apps`. The release is uninstalled and the `scout-example` namespace is left in place.

On a GitOps site, remove `example-app.yaml` from `pluggable-apps/kustomization.yaml`. Flux uninstalls the release and deletes the `scout-example` namespace.

If you installed it by hand:

```bash
helm uninstall example-app --namespace scout-example
```

## Adapting it

### As a dev scaffold
Change `subdomain` and `clientId` so you do not collide with anything real, edit `files/app.py`, and reinstall. The pod restarts on its own when the file changes.

### As a template for your own Pluggable App

1. Point `image.repository` and `image.tag` at your service's image, and drop `command`.
2. Delete `templates/app-configmap.yaml`, the `app` volume and its mount, and the
   `checksum/app` annotation. Those were only there to support the basic `app.py` service.
3. Delete `files/app.py`, and replace `files/dashboard.json` with your own dashboard.

Keep the fragment, the chip, the Secret, the RBAC, and the ingress annotations. Use the docs to [customize your app](https://washu-scout.readthedocs.io/en/latest/customize/index.html).
