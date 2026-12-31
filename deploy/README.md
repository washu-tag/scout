# `deploy/` — Scout GitOps deployment base (ADR 0031, Phase 3)

Kustomize bases + Flux `Kustomization`s that stand Scout up by *pulling* signed,
digest-pinned artifacts. The on-prem CI proof consumes the ingest and authentication
dependency graphs; the full-platform CI cutover from Ansible is still pending. See
`docs/internal/gitops-implementation-plan.md` and ADRs 0030 / 0031.

## Layout
- `bootstrap/sops-guard/` — the on-prem admission policy installed before site Secrets.
  It ships in the config artifact but is not reconciled by the application DAG.
- `base/<component>/{operator,cluster,...}/` — Kustomize bases (the k8s resources).
  CRD-owning operators split into `operator/` (install) and the CR (`cluster/`),
  so a CR never dry-runs before its CRD exists.
- `flux/<component>.yaml` — the Flux `Kustomization` CRs pointing at the bases and
  wiring the DAG (`dependsOn` + CEL `healthChecks`), reproducing the Ansible order.
- `base/edge-{on-prem,aws}/` + `base/storage-ready/` — per-mode resources (ADR 0035):
  the ingress/auth edge (on-prem Traefik forwardAuth Middlewares vs aws ALB-native-OIDC
  Ingresses) and the inert aws storage marker. Wired by `modes/{on-prem,aws}/`, not the
  shared DAG.
- `base/secrets-on-prem/` + `base/secrets-ready/`: per-mode too, the on-prem Secret
  templates and the inert aws secrets marker.
- `base/monitoring/<component>/`: the on-prem monitoring stack, wired only by
  `modes/on-prem/monitoring.yaml`. `grafana-content/` is generated (see Monitoring).
- `modes/{on-prem,aws}/` — the per-mode Flux set, a sibling of `flux/` (not nested under
  it, so `flux/` has no subdir to recurse into): the `secrets-ready` gate (inert in aws;
  the Secret templates on-prem), the `storage-ready` gate (inert in aws; the real MinIO
  tenant on-prem), the ingress edge, and on-prem MinIO, oauth2-proxy and monitoring.
  `flux/` holds only the shared set, so a site reconciles it plus exactly one mode via a
  Kustomization pointing at `./modes/${service_mode}`. The lake consumers dependsOn the
  mode-agnostic `storage-ready` name, supplied by whichever mode the site selects.
- `components/<name>/{on-prem,aws}/`: an optional component's Flux set per mode it
  supports, with its own `required-vars.txt` and `required-secret-values.txt` beside
  them if it adds any, and a `requires.txt` if it needs another. See
  [Optional components](#optional-components).

## Conventions
- **Site scalars are `${var}` postBuild substitutions** from a `cluster-vars`
  ConfigMap (namespaces, storage classes/sizes, endpoints). Run the
  kustomize-controller with `StrictPostBuildSubstitutions` so an undefined `${var}`
  fails the build; without it the var renders empty. aws sites set `s3_sse_type` to
  `S3` when an SCP or bucket policy requires an SSE header on writes, else `NONE`
  (bucket default, which keeps an SSE-KMS default intact). The free-text keys
  `deployer_name`, `product_name`, `scout_env` and `launchpad_imaging_group_*` are
  substituted inside double quotes, so they may not contain `"`, `\` or a control character;
  `gen_cluster_vars.py` rejects such values. It also trims `product_name` and
  `scout_env` and rejects either unless it follows the rule in
  `ansible/roles/scout_common/tasks/site_names.yaml`; an omitted or empty
  `product_name` is XNAT, and an omitted `launchpad_show_developer_credit` is true.
  `launchpad_clear_app_logins` (`"true"` or `"false"`) makes the launchpad clear the
  apps' own logins from a browser after a sign-in by another user (ADR 0051); an omitted
  one is true on-prem and false on aws, where a site first takes the edge with the clear
  routes ([App hosts on aws](#app-hosts-on-aws)). `gen_cluster_vars.py` rejects any other
  value; in a `cluster-vars` written by hand, a wrong one can stop JupyterHub on aws.
  A site's own app with a second JupyterHub, a login cookie on a path of its own, or, on aws,
  no tile is listed in the values of the
  `launchpad` HelmRelease ([App Logins on a Shared Browser](../docs/source/operate/inventory.md#app-logins-on-a-shared-browser)).
  `keycloak_fragment_reconciler_offered_app_views` is the app views every Pluggable
  App's principal may read: `ALL`, which Ansible defaults to, a
  comma-separated list, or empty for none. It is a cluster-var because it is site
  configuration.
- **Chart/image refs** are stamped from the build-lane haul at config-artifact
  publish (placeholder in git, concrete only in the published artifact). Upstream
  chart versions are pinned in `versions.yaml` + Renovate-tracked.
- **Secrets by fixed name only** — bases reference them (e.g. `superuser-secret`);
  values are never in git. aws sites materialize them (External Secrets Operator).
  On-prem, `base/secrets-on-prem` renders them from one site `scout-secret-values`
  Secret whose keys are listed in `required-secret-values.txt`; its placeholders use the
  `${sq}${value}${sq}` quoting explained there. The full contract (names, keys,
  per-mode materialization, value rules) is in `required-secrets.md`.
- **Site realm values** go in an optional `keycloak-config-cli-site-values` ConfigMap
  (key `values.yaml`) in `${keycloak_namespace}`, which the keycloak-config-cli
  HelmRelease reads through `valuesFrom`. It carries realm chart values a scalar can't,
  such as a `trinoAttributeFilters` pick-list or extra IdP documents under `config`
  (`docs/internal/authentication.md`), whose credentials go in the optional
  `keycloak-client-secrets-site` Secret. The HelmRelease's own `values` win on overlap.
  Label it `reconcile.fluxcd.io/watch: Enabled` so an edit re-runs the import without
  waiting for the interval. With the label the import re-runs as soon as the ConfigMap
  changes, which can beat an ExternalSecret writing new `$(env:...)` keys in the same
  change, and one unresolved variable fails the whole import; add new keys first or
  skip the label.
- **Site values** for report-viewer, jupyter and the monitoring releases go in an optional
  `<release>-site-values` ConfigMap (key `values.yaml`) in the release's namespace, its
  HelmRelease's last `valuesFrom`. It overrides the Ansible defaults the base ships
  (`<release>-defaults` for jupyter and monitoring); maps merge, lists replace. The
  HelmRelease's own `values` still win and hold only wiring. Label it
  `reconcile.fluxcd.io/watch: Enabled` so an edit rolls the release without waiting for
  the 30m interval. Some wiring sits in the per-mode edge ConfigMap
  (`report-viewer-edge-<mode>`, `jupyter-edge-<mode>`), which site values override, so a
  site that changes one of its lists restates the edge's entries: report-viewer's
  `networkPolicy.extraFrom` (Open WebUI and Prometheus) and JupyterHub's `ingress.hosts`
  (the hub host and its `*.` wildcard).
  - `report-viewer-site-values` (`${scout_analytics_namespace}`): see
    [Report viewer site values](#report-viewer-site-values).
  - `jupyter-site-values` (`${scout_analytics_namespace}`): see
    [JupyterHub site values](#jupyterhub-site-values).
  - `prometheus-`, `loki-`, `alloy-` and `grafana-site-values` (on-prem,
    `${prometheus_namespace}`): see [Monitoring](#monitoring-on-prem).
- **Service-mode (`aws` vs `on-prem`, ADR 0035) picks a mechanism by the shape of the
  delta**, so the three-way split is one rule, not ad hoc:
  1. *scalar diff* → an inline `${var}` the chart branches on (e.g. hive
     `S3_PATH_STYLE_ACCESS`, the extractor `sparkDefaults.mode`).
  2. *list-membership / block diff a scalar can't express* (envFrom entries, catalog
     lines, an aws-only ServiceAccount) → a per-mode `valuesFrom` edge ConfigMap named
     `<workload>-edge-${service_mode}` (trino, extractor, opa, superset).
  3. *a whole resource present in one mode only, or a CRD the other mode lacks*
     (MinIO, the Traefik Middlewares, oauth2-proxy, the ALB Ingresses) → the mode
     set `modes/{aws,on-prem}/`, since `${var}` can't add/drop a document and a flux
     path isn't substituted.

## Site prerequisites (Layer 0)
A site provides these runtime dependencies before reconciling the artifact: cert-manager with the
`scout-internal-ca` ClusterIssuer, trust-manager with the `scout-internal-ca` Bundle that
publishes the CA's certificate to every namespace (ADR 0045; Ansible's `cert_manager` role and
`scout_common` `cluster_issuer_setup` tasks install both), External Secrets Operator + a `ClusterSecretStore`
(cloud), and on aws the `alb` IngressClass/IngressClassParams plus the IRSA roles in
`required-secrets.md`. A site that seeds secrets from a Kustomization the artifact
`dependsOn` must pre-create the scout namespaces; the artifact's copies carry
`kustomize.toolkit.fluxcd.io/prune: disabled`, and so should the site's.

On-prem additionally needs Flux 2.10.0 or later (2.9.x controllers trust the compromised
eMudhra chain) with `StrictPostBuildSubstitutions`,
and the `scout-secret-values` Secret in `flux-system` before `secrets-ready` reconciles:
apply it from a site Kustomization (with `decryption` for SOPS) that the Kustomizations
reconciling `./flux` and `./modes/on-prem` dependsOn. Generate it with
`tooling/deploy/gen_secret_values.py`. Add the values a release newly lists in
`required-secret-values.txt` before repinning to it (monitoring, JupyterHub and the
report viewer added `grafana_admin_password`, `jupyter_metrics_api_token` and
`report_viewer_db_password`): without them `secrets-ready` fails, and everything behind
it, Postgres first, stays on the old version.

On-prem, the `security-headers*` Traefik Middlewares in `kube-system` that the base's
routes name come from Ansible's `make config-traefik`, not from this artifact. Re-run it
when a release adds or changes one: Traefik drops a route whose Middleware is missing.

Those two Kustomizations (the site roots) live in `flux-system`, next to `cluster-vars`
and the `scout-config` source, because Flux substitutes only from its own namespace.
The `scout-config` OCIRepository must select its `application/gzip` layer with
`layerSelector.operation: copy`, preserving the packaged tarball. Flux's default
extract/rearchive behavior filters media files, including the OAuth2 Proxy logo.
Both site roots carry `postBuild.substituteFrom: cluster-vars`, which resolves the one `${var}` in
the Flux files themselves (keycloak-operator's `targetNamespace`), and both are siblings
of the site Kustomization rather than its children: with `wait`, a parent that applies a
child that dependsOn it deadlocks.

A site that keeps SOPS-encrypted Secrets in git must install the shipped
`bootstrap/sops-guard/` base before any site Kustomization can apply a Secret:
`kubectl apply -k <verified-config-directory>/bootstrap/sops-guard`. The source copy
is `deploy/bootstrap/sops-guard/`; no `.github/` resources are required by a site.
This cluster-scoped policy requires Kubernetes' `admissionregistration.k8s.io/v1`
[ValidatingAdmissionPolicy API](https://kubernetes.io/docs/reference/access-authn-authz/validating-admission-policy/) (stable in Kubernetes 1.30) and rejects Secret data
that starts with SOPS ciphertext. It supplements `spec.decryption`; it does not
decrypt data or supply an age key. For the observed controller behavior and the CI
negative case, see [integration tests](../docs/internal/integration_tests.md#sops-admission-guard).

### App hosts on aws

An aws site keeps its edge as it is: `base/edge-aws` is unchanged, and the launchpad clears
no app login unless the site sets `launchpad_clear_app_logins`. A site that wants clearing
(ADR 0051) first takes `base/edge-aws-clear-app-logins` in place of `base/edge-aws`, then
sets the key.

An app host is a host under `server_hostname` that serves one app; this artifact serves
`superset`, `temporal`, `jupyter` and `report-viewer` there. The directory gives each:

- **A clear route:** an Ingress in the launchpad's namespace, the clear Ingress, which sends
  the path `/.scout/clear-login` of the app host to the launchpad without a sign-in. It
  must be on the load balancer of the app's own Ingress, before the app's rules.
- **The redirect of page loads to the launchpad** (ADR 0042), on the app's own Ingress, so
  that the launchpad clears the host before the app opens. A load balancer rule takes five
  condition values, so the redirect is three rules, and each names its host. A rule before
  them keeps the load balancer's sign-in callback, `/oauth2/idpresponse`.
- **A named load balancer group** on the app's own Ingress, because a clear Ingress can join
  only a group that has a name, and the IngressClass from the `cluster-vars` key
  `superset_alb_class`, `temporal_alb_class`, `jupyter_alb_class` or
  `report_viewer_alb_class`. A missing or empty key is `alb`; `gen_cluster_vars.py` does
  not write these keys, so a site adds one by hand.

Tested on real load balancers of EKS Auto Mode (ADR 0051), with HTTPS, the OIDC sign-in and a
site's own Ingresses: the two-user browser test passes, the load balancer cookies are gone
after a clear, and the load balancer follows `alb.ingress.kubernetes.io/group.order`, so the
rule of a clear Ingress comes before the app's. Not tested on a real load balancer: this
edge's own files with their three host-named redirect rules, and standard EKS. Sites have run
a redirect of two rules without a host name, with each app on a load balancer of its own.
Keep clearing off on an aws site until the two-user test has passed there.

Where the group comes from depends on the controller. On **EKS Auto Mode**
(`eks.amazonaws.com/alb`) only `group.name` in the IngressClassParams of the Ingress's
IngressClass sets it. On **standard EKS** (the AWS Load Balancer Controller,
`ingress.k8s.aws/alb`) the annotation `alb.ingress.kubernetes.io/group.name` sets it when
the IngressClassParams has no `group.name`.

What a site prepares:

- **A load balancer group for each app host.**
  - The IngressClassParams of `alb` sets `group.name`: nothing to do. Every Ingress of the
    class shares one load balancer.
  - Standard EKS without it: nothing to do. The annotations name the groups:
    `<alb_group_name>` for Superset, as for the launchpad and Keycloak (`scout-superset`
    when the key is empty), and `<alb_group_name>-<app>` for the other three, each on a
    load balancer of its own.
  - EKS Auto Mode without it: create one IngressClass with one IngressClassParams for each
    app host, and name it in the app's key. Copy the whole `spec` of the IngressClassParams
    of `alb` and add a `group.name` that no other IngressClassParams uses. Scout's
    Ingresses carry no annotation for the scheme, the subnets or the allowed source
    addresses, so a copy with only `group.name` can make the app unreachable, or reachable
    from addresses that the site shuts out.
- **A maintenance window where a host moves to a new load balancer.** The host is
  unreachable until the new load balancer is ready and the DNS record points to it. On
  standard EKS without `group.name` in the IngressClassParams, Temporal, JupyterHub and the
  report viewer move, because their Ingresses had no group, and Superset moves when `alb_group_name` is empty. On EKS Auto Mode
  a host moves when the site names a new IngressClass for it. Otherwise no host moves.
- **A clear route for every app host**, also of an app without a tile, such as one that only
  opens inside another app: the load balancer signs in on its host too. For an app host
  whose Ingress the site creates itself, such as Grafana or a Pluggable App, give that Ingress a named group and the redirect
  (`superset-alb.yaml` and `open-in-launchpad.yaml` in the directory), then copy
  `clear-login-superset.yaml` with a new name, the app's host, IngressClass, group and
  certificate. Keep its `pathType: Exact`. An admission policy that lists IngressClass
  names or requires a sign-in on public Ingresses must accept the new classes and the
  clear Ingresses, which carry the label `launchpad.scout.xnat.org/clear-login`. List a
  host without a tile, a second JupyterHub and the cookies that need an entry in the
  launchpad's values
  ([App Logins on a Shared Browser](../docs/source/operate/inventory.md#app-logins-on-a-shared-browser)).

A site switches on in two steps, in this order:

1. **The edge.** In the root that reconciles `./modes/aws`, patch the Flux Kustomization
   `edge-aws`:

   ```yaml
   patches:
     - target: { kind: Kustomization, name: edge-aws }
       patch: |
         - op: replace
           path: /spec/path
           value: ./base/edge-aws-clear-app-logins
   ```

   A site that already adds a callback rule or a deep-link redirect to one of the four
   Ingresses with a patch of its own removes that patch in the same commit: the directory
   brings both. Then, for each app host,
   `curl -X POST -H "Origin: https://<server_hostname>" https://<app host>/.scout/clear-login`
   must answer `{"cleared":true}`.
2. **The launchpad.** Set `launchpad_clear_app_logins: "true"` in `cluster-vars`. JupyterHub
   then restarts with login cookies that the launchpad can clear. All notebook servers share
   the hub's host on aws, so the browser also sends the hub's login cookie to another user's
   notebook server when a user opens a page of it, and the owner of that server can read it.

   The launchpad and JupyterHub restart separately, and the launchpad cannot clear a JupyterHub
   login from before the restart. Until JupyterHub and each running notebook server have
   restarted, the next user of a browser can open them as the earlier user, unless the earlier
   user's Keycloak session ended some minutes before, as after Sign out. Wait for the restart of
   the hub, then stop the running notebook servers, which ends the work in them:
   `kubectl delete pod -n <scout_analytics_namespace> -l component=singleuser-server`.

With only step 1, the launchpad clears nothing, which is harmless. With only step 2, the
clear of an app host fails, so every user who loads the launchpad is signed out with the
notice that names the host.

A site switches off in the reverse order: first the key back to `"false"`, after which the
next user of a browser can again open an app as the earlier user, then the patch. Flux then
removes the clear Ingresses and returns the Ingresses of the four apps to
`base/edge-aws`, which moves back a host that moved.

## Report viewer site values
`report-viewer-site-values` holds chart values (`helm/report-viewer/values.yaml`) for the
`ansible/roles/report_viewer` knobs; the chart's defaults are the role's.

| Ansible variable | `report-viewer-site-values` path |
| --- | --- |
| `report_viewer_custom_actions` | `actions.custom` (in the Secret below if an action has an `invokeToken`) |
| `report_viewer_explain_search`, `report_viewer_download_csv`, `report_viewer_action_discovery` | `actions.explainSearch`, `actions.downloadCsv`, `actions.discovery` |
| `report_viewer_resources`, `report_viewer_replicas` | `resources`, `replicaCount` |
| `report_viewer_cache_ttl_seconds` | `env.REPORT_VIEWER_CACHE_TTL_SECONDS` (a string) |

A backend-call action's `invokeToken` is a credential: put `actions.custom` in an optional
`report-viewer-site-secret-values` Secret (same key and label) instead, read after the
ConfigMap; its list replaces the ConfigMap's whole. An aws site lists
`report-viewer.${server_hostname}` in `keycloak_alb_oidc_hosts`.

## JupyterHub site values
`jupyter-site-values` holds chart values (z2jh 4.4.5) for the `ansible/roles/jupyter` knobs.
Maps merge into the defaults; lists replace them, so restate a whole list to change it.

| Ansible variable | `jupyter-site-values` path |
| --- | --- |
| `jupyter_hub_resources` | `hub.resources` |
| `jupyter_hub_storage_size`, `jupyterhub_storage_class` | `hub.db.pvc.storage`, `hub.db.pvc.storageClassName` |
| `jupyter_singleuser_storage_size`, `jupyter_singleuser_storage_class` | `singleuser.storage.capacity`, `singleuser.storage.dynamic.storageClass` |
| `jupyter_singleuser_ephemeral_storage_limit` | `singleuser.extraResource.limits.ephemeral-storage` |
| `jupyter_profiles`, `jupyter_cpu_profile`, `jupyter_interfaces` | `singleuser.profileList` (each profile carries the interface choices) |
| `jupyter_cull_*` | `cull.*` |
| `jupyter_prepuller_hook`, `jupyter_prepuller_continuous` | `prePuller.hook.enabled`, `prePuller.continuous.enabled` |
| `scout_notebook_pull_policy` | `singleuser.image.pullPolicy` |
| `jupyter_singleuser_environment`, `jupyter_singleuser_https_proxy`/`_no_proxy`, `ollama_default_model` | `singleuser.extraEnv.<NAME>` (`HTTPS_PROXY`, `NO_PROXY`, `OLLAMA_MODEL`) |
| the `gpu_workers` node (`jupyter_target_node_name`) | `singleuser.nodeSelector` |
| `jupyter_egress_allow_cidr`, `jupyter_egress_allow_ports` | `singleuser.networkPolicy.egress` (the whole list) |
| `staging_guard_enabled`, `staging_guard_cidrs` | `hub.networkPolicy`, `proxy.chp.networkPolicy` and `singleuser.networkPolicy`, as the role's `values.yaml.j2` sets them. A guarded site needs all three: notebooks carry the guard's opt-out label, and the chart's default rules let the hub and proxy reach the staging node |
| `jupyter_vscode_chat_models` | a site ConfigMap (key `chat-models.json`) as `singleuser.storage.extraVolumes.vscode-chat-models`, mounted at `/opt/scout/chat-models.json` by `singleuser.storage.extraVolumeMounts.vscode-chat-models`, as the role's `values.yaml.j2` does |
| `jupyter_extension_manager_mode` | `singleuser.extraFiles.lab-config` and `singleuser.extraEnv.CODE_EXTENSIONSDIR` |
| `conda_channel_alias`, `pip_proxy_url` | `singleuser.extraFiles.condarc`, `singleuser.extraFiles.pip-conf` |
| `keycloak_access_token_lifespan` | `hub.extraEnv.SCOUT_ACCESS_TOKEN_LIFESPAN` (a string), kept equal to the realm's `lifespans.accessToken` |

File knobs (`jupyter_claude_managed_settings`, `jupyter_claude_available_models`,
`jupyter_codex_requirements`, `jupyter_user_starter_files`,
`jupyter_vscode_keybindings`) and the Scout knowledge (`scout_knowledge_site_dir`,
`scout_knowledge_exclude`; ConfigMap `jupyter-scout-knowledge`) ship as the role-default
ConfigMaps under `base/jupyter/files/`: a site ships its own ConfigMap and points the volume at it
(`singleuser.storage.extraVolumes.<volume>.configMap.name`). Three volumes take more:
`claude-code-managed` is `projected` (a `configMap` key beside it fails at spawn), and
`vscode-knowledge` and `codex-skills` name every default skill file in `items`. A site
that changes the Scout knowledge or the Claude settings restates that volume's whole
`projected.sources` or `items` list, as `base/jupyter/files/knowledge-values.yaml` writes
it: a values list replaces, it doesn't merge. The hub and notebook logo is
the `favicon.ico` key of the site's `scout-logo` ConfigMap (the one Superset reads), as
under Ansible; without one JupyterHub keeps its stock logo.

On aws, add `jupyter.${server_hostname}` to `keycloak_alb_oidc_hosts`: the `jupyter-alb`
Ingress (its own ALB) calls back there, and JupyterHub's logout returns there.

**Adopting an Ansible site.** Flux takes over the release `jupyter` in place. Before the
first reconcile, create `jupyter-site-values` with the site's knobs from the table above,
and `hub.db.pvc.storage` and `hub.db.pvc.storageClassName` copied from the live `hub-db-dir`
PVC: the default is 1Gi (`inventory.example.yaml` has 15Gi), and Kubernetes refuses to
shrink a PVC or change its class. Notebook PVCs are KubeSpawner's, not the chart's, so
`singleuser.storage` sizes only new ones.

## Optional components
A component is a feature a site turns on (ADR 0031): it adds a third root Kustomization
beside the two the site has, with the same `sourceRef`, `postBuild.substituteFrom` and
`prune: true`, on path `./components/<name>/<mode>`. Removing the root removes the
component; anything a component keeps (prune disabled) is noted below. Only a component
may depend on another, never the shared or mode sets. A component lists the cluster-vars
and secret values it adds beside its Flux sets (no file: none): pass `--component <name>` to
`gen_cluster_vars.py` and `gen_secret_values.py` for each one the site enables. In its
`required-vars.txt`, `default=<value>` after a name is what `gen_cluster_vars.py` fills in
when the site's values leave it out, and `must=<value>` is a value the component needs.
A component that needs another lists it in its `requires.txt`, one name per line: a site
enables both, both generators refuse one without the other, and only then may the
component's Kustomizations depend on the other's or use its cluster-vars.

### XNAT (`components/xnat`, on-prem)
What the Ansible `xnat` and `xnat_role_reconciler` roles deploy: the chart release `xnat`,
its CNPG Cluster `xnat-postgres`, the Secrets the roles made, the Traefik routes (the
oauth2-proxy-guarded Ingress, and the bearer-token route that skips it), the launchpad
chip, the `xnat-setup` Job (the roles' REST API steps, below), the role reconciler
(release `xnat-role-reconciler`, ADR 0044) and its 17 alert rules. It also needs
`keycloak_enable_xnat: "true"`, which adds XNAT's clients to the realm and requires the
`keycloak_xnat_*` secret values. Turning it off removes the releases, but the namespace,
the Secrets, the database and the archive volumes stay, as with Ansible's `enable_xnat`.

| Ansible variable | Where |
| --- | --- |
| `xnat_namespace`, `xnat_site_id`, `xnat_admin_email`, `xnat_site_name`, `xnat_launchpad_description`, `xnat_smtp_enabled`, `xnat_smtp_host`, `xnat_smtp_port`, `xnat_postgres_instances`, `xnat_postgres_storage_size` | the cluster-var of the same name (`gen_cluster_vars.py` defaults each to the role's, and refuses an `xnat_site_id` outside the role's rule) |
| `xnat_postgres_resources`, `xnat_postgres_parameters` | `xnat_postgres_{cpu,memory}_{request,limit}`, `xnat_postgres_max_connections`, `xnat_postgres_shared_buffers` |
| `xnat_replica_count`, `xnat_resources`, `xnat_startup_failure_threshold` | `replicaCount`, `resources` (merged over the role's requests), `probes.startup.failureThreshold` in `xnat-site-values` |
| `xnat_volume_sizes`, `xnat_storage_class` | `volumes.<volume>.size`, `volumes.<volume>.storageClass` (`''` is the cluster default) |
| `xnat_dicom_scp_receivers` | `scout.dicomScpReceivers` (same fields: `ae_title`, `port`, `enabled`, `settings`), and a `dicom_scp.recievers` entry per port they use (the Service; set `nodePort` to keep a published port). The Job refuses a receiver whose port has no Service entry. A new receiver needs `settings.identifier` (XNAT's default is `dicomObjectIdentifier`), as under Ansible |
| `xnat_dicom_scp_service_type`, `xnat_dicom_scp_annotations` | `dicom_scp.serviceType`, `dicom_scp.annotations` |
| `xnat_site_anon_script_file`, `xnat_site_anon_enabled` | `scout.siteAnonymization.script` (the script's text), `scout.siteAnonymization.enabled` |
| `xnat_container_service`, `xnat_cs_kubernetes_tolerations`, `xnat_cs_swarm_constraints` | `containerService`, `scout.containerService.kubernetesTolerations`, `scout.containerService.swarmConstraints` |
| `xnat_extra_config`, `xnat_extra_env` | `extraConfig`, `extraEnv` |
| `xnat_plugins` (`coordinates` and `url` sources) | `plugins.<name>` |
| `xnat_role_reconciler_mappings`, `_dry_run`, `_account_sync`, `_account_sync_dry_run`, `_resources` | `mappings`, `dryRun`, `accountSync.enabled`, `accountSync.dryRun`, `resources` in ConfigMap `xnat-role-reconciler-site-values` (key `values.yaml`). The chart refuses a top-level key it doesn't know, so a misspelled `dry_run` fails the release instead of leaving dry-run off. Its login is fixed: `xnat-role-reconciler` |

All but the last row go in `xnat-site-values`. Not in the artifact yet, so still
Ansible's: notice senders, `file` and `s3` plugins and other `xnat_prefs` (including
`xnat_dicom_file_name_template`), air-gapped sites (the openid plugin comes from
nrgxnat.jfrog.io at every start; a Nexus proxy also needs the staging CA and
NetworkPolicy), `xnat_postgres_storage_class` (the Cluster takes the cluster default) and
the dev options. XNAT's session timeout is Scout's fixed 8 hours. Two role variables
are fixed and have no site value: `traefik_sameorigin_frame_ancestors` (XNAT may be
framed only by itself and `https://<server_hostname>`) and `xnat_enabled_providers`
(only "Sign in with Scout"; the admin still signs in over the REST API).

**The `xnat-setup` Job** does what the roles do over XNAT's REST API after each deploy,
changing only what differs: it registers the container service's Kubernetes backend
when `containerService` is on, sets the site anonymization script and switch, creates or
updates the DICOM SCP receivers (it leaves unlisted ones alone), and creates or repairs
the reconciler's own XNAT account, then restarts the reconciler. It reads the settings
from `xnat-defaults` and `xnat-site-values`, merged as Helm merges them. It runs when XNAT
first comes up, and again on a change to its script or to its image
(keycloak-fragment-reconciler) or a bump of the cluster-var `xnat_setup_revision`
(default `1`). A package that changes neither, or a change to `xnat-site-values` alone,
does not rerun it: after changing a `scout.*` setting, bump the revision. XNAT locks an account after 20 refused sign-ins, so
the Job signs in as admin at most 5 times a run, a failed run stays failed, and after a
refused admin sign-in no run tries again until the revision changes. Read
`kubectl -n <xnat namespace> logs job/xnat-setup`, fix, then bump the revision. A
restart the Job couldn't finish stays due on the next run (the role's `restart-pending`
annotation on `xnat-role-reconciler-xnat`). The reconciler doesn't wait for the Job, so a
failed run doesn't hold back its upgrades.

**Rotation.** The Secrets reach XNAT only when its pod restarts (`kubectl -n <xnat
namespace> rollout restart statefulset xnat`). `xnat_postgres_password` seeds the
database once, so changing it also needs `ALTER ROLE xnat`. `xnat_admin_password` must
equal the live admin password once XNAT has booted. After changing
`xnat_role_reconciler_xnat_password`, bump `xnat_setup_revision`: the Job sets it in XNAT
and restarts the reconciler. The two changes reach the cluster separately, so bump the
revision only once the `xnat-secrets` Kustomization has applied the new value
(`flux get kustomization xnat-secrets` shows a reconcile after your change): a Job that
runs first signs in with the old password, finds nothing to change, and spends the
revision.

**The reconciler's runbook on Flux.** `ansible/roles/xnat_role_reconciler/README.md` is
written for Ansible; on a Flux site its `make` steps become:
- Repair the reconciler's XNAT account or password (A12, or after an administrator
  removed its `Administrator`): bump `xnat_setup_revision`. If the alert still fires a
  few minutes after the Job succeeds, restart the reconciler
  (`kubectl -n <xnat namespace> rollout restart deployment xnat-role-reconciler`).
- A refused Keycloak token or group read: re-import the realm (`flux reconcile hr
  keycloak-config-cli -n <keycloak namespace> --force`); the reconciler reads its client
  secret file at each token request, so it needs no restart.
- Rotate a credential: change `xnat_role_reconciler_xnat_password` as above, or
  `keycloak_xnat_role_reconciler_svc_client_secret` followed by the realm re-import.
- Stop all changes now: set `dryRun: true` in `xnat-role-reconciler-site-values`. With
  the ConfigMap labelled `reconcile.fluxcd.io/watch: Enabled` the release rolls at once;
  otherwise run `flux reconcile hr xnat-role-reconciler -n <xnat namespace>`.

**Adopting an Ansible site.** Flux takes over the releases `xnat` and
`xnat-role-reconciler`, the Cluster and the Secrets in place, and the first reconcile
restarts XNAT. Before it:
- Set each `volumes.<volume>.size` to the live PVC's request exactly (the chart refuses a
  difference) and `storageClass` to its class (a PVC's class can't change; Ansible's
  empty default rendered the class `default`).
- Carry the receivers, anonymization and container service settings into
  `xnat-site-values`, and the reconciler's mappings and dry-run switches into
  `xnat-role-reconciler-site-values`. The chart's defaults are live, so a site adopted
  without its dry-run goes live at once.
- Delete the 17 `xnat-role-reconciler-*-alert` ConfigMaps in the monitoring namespace
  (Ansible's hold `binaryData`, which the API server rejects next to `data`). The rules
  stay in Grafana until the artifact's upsert them under the same uids.

Afterwards delete the Secret `xnat-prefs-override`, now a ConfigMap, and any
`security-headers-sameorigin` Middleware left in Traefik's namespace, and never run `make
install-xnat` or `make install-monitor` on the site again (each rewrites what Flux now
owns). Rehearse on a copy of the site first: helm-controller taking over the Ansible
releases, and server-side apply adopting the Cluster, are not yet proven.

**Removing it.** A site that only wants role sync to stop keeps the component and sets
`dryRun: true` (above). To remove it, first disable the reconciler's XNAT account while
XNAT still runs (`PUT /xapi/users/xnat-role-reconciler/enabled/false` as admin): the kept
database would otherwise keep an enabled account with `Administrator`. Then remove the
root. Left behind: the namespace, the database, the archive volumes and the Secrets,
the reconciler's two (`xnat-role-reconciler-xnat` and `xnat-role-reconciler-keycloak`)
among them (all prune disabled). Grafana never deletes a provisioned rule
whose file goes away, so the 17 rules stay, and "Checks Stopped" fires until they are
deleted (apply a `deleteRules` file for their uids, as Ansible's disabled branch does).

### GPU (`components/gpu`, on-prem)
What the Ansible `gpu-operator` role deploys for a site with `gpu_workers`: the NVIDIA GPU
Operator release `gpu-operator` in `${scout_operators_namespace}`, with its container
toolkit pointed at k3s's containerd. The operator's ClusterPolicy runs the driver,
toolkit, device plugin and DCGM exporter only on the nodes node-feature-discovery finds
a GPU on. Turning it off uninstalls the release and its operands; the operator's CRDs
stay.

| Ansible variable | Where |
| --- | --- |
| `gpu_operator_values` | `gpu-operator-site-values`, merged over `gpu-operator-defaults` (the role's default) where Ansible replaced it |
| `gpu_operator_namespace` | fixed to `${scout_operators_namespace}`, the role's default |

The GPU nodes themselves stay with node provisioning (Ansible's `k3s` role today): the
NVIDIA container toolkit packages and `default-runtime: nvidia` in
`/etc/rancher/k3s/config.yaml` on each, and on a multi-node cluster the
`nvidia.com/gpu=present:NoSchedule` taint (`enable_gpu_node_taint`). The bases' GPU
workloads already tolerate it (MinIO's pool, JupyterHub's notebooks and image puller); pin
notebooks to the GPU node with `singleuser.nodeSelector` (see
[JupyterHub site values](#jupyterhub-site-values)). Not in the artifact yet: air-gapped
sites (the chart comes from nvidia.github.io, the operands from nvcr.io).

**Adopting an Ansible site.** Flux takes over the release `gpu-operator` in place. Copy a
site's own `gpu_operator_values` into `gpu-operator-site-values` first, setting
`toolkit.env` too if the site left it out (Ansible then sent none).

### Data generator (`components/data-generator`, on-prem)
What the Ansible `data-generator` role deploys: the release `data-generator` in
`${scout_data_namespace}`, whose Temporal workers join the extractor's Temporal and read
and write two directories on the node. Its chart, at the `versions.yaml` pin, and its
image, the chart's `latest` as with Ansible, are not in the release haul. Turning it off
uninstalls the release and leaves the directories alone.

| Ansible variable | Where |
| --- | --- |
| `data_generator_workspace`, `data_generator_output` | the cluster-var of the same name (`gen_cluster_vars.py` defaults each to the role's) |
| `data_generator_replicas`, `data_generator_resources`, `data_generator_java_tool_opts`, `data_generator_image_*`, `data_generator_pull_policy` | `replicaCount`, `resources`, `javaToolOptions`, `image.*` in `data-generator-site-values` |
| `data_generator_secrets` | `env.secrets` in the `data-generator-site-secret-values` Secret (`required-secrets.md`) |
| `data_generator_namespace` | fixed to `${scout_data_namespace}`, the role's default |

Not in the artifact yet: air-gapped sites and `data_generator_chart_path` (a local chart).

**Adopting an Ansible site.** Flux takes over the release `data-generator` in place. Put
`data_generator_secrets` in the Secret before the first reconcile: without it the chart's
`data-generator-auth` Secret takes the chart's placeholder key.

### HL7 listener (`components/hl7-listener`, on-prem)
What the Ansible `hl7-listener` role deploys (ADR 0028): the Strimzi operator release
`strimzi-kafka-operator` in `${scout_operators_namespace}`, watching
`${scout_extractor_namespace}`, and there the KRaft Kafka cluster `kafka` (node pool
`kafka-pool`), its topics `hl7-messages` and `hl7-batches`, and the release `hl7-listener`
(listener and batcher). The batcher archives to `${hl7_raw_bucket}`, which `storage-ready`
already creates with lake-writer's access, and signs in with the base's `s3-secret`
(lake-writer, as the extractor does), so the component has no secret values. The
monitoring base already scrapes all three and ships the HL7 dashboards; the component
brings the alert rules that query the listener (`hl7-listener-grafana-alerts`): without
it they have no data, and `no-hl7-received-alert` would notify every 48 hours.
Turning it off removes the releases and the Kafka cluster; Kafka's volume
(`deleteClaim: false`) and Strimzi's CRDs stay. Before turning it on again, delete that
volume (`data-0-kafka-kafka-pool-0` in `${scout_extractor_namespace}`) once the batcher
has archived what it holds: the new cluster refuses the old cluster's ID and the broker
crash-loops (`Invalid cluster.id in .../meta.properties`). If it already does, delete the
volume and then the pod `kafka-kafka-pool-0`; Strimzi makes a new volume. A KafkaTopic
left `Terminating` after turning it off (its operator went first) needs its
`strimzi.io/topic-operator` finalizer removed.

| Ansible variable | Where |
| --- | --- |
| `kafka_replicas`, `kafka_storage_size`, `kafka_cpu_request`, `kafka_cpu_limit`, `kafka_memory_request`, `kafka_memory_limit`, `kafka_retention_ms`, `kafka_retention_bytes`, `kafka_hl7_topic_partitions`, `kafka_hl7_topic_replicas`, `kafka_hl7_batches_topic_partitions`, `kafka_hl7_batches_topic_replicas` | the cluster-var of the same name (`gen_cluster_vars.py` defaults each to the role's) |
| `hl7_listener_port`, `hl7_listener_service_type`, `hl7_listener_node_port`, `hl7_listener_{cpu,memory}_{request,limit}` | `listener.port`, `listener.service.type`, `listener.service.nodePort`, `listener.resources` in `hl7-listener-site-values` |
| `hl7_batcher_enabled`, `hl7_batcher_max_poll_records`, `hl7_batcher_poll_timeout_ms`, `hl7_batcher_batching_interval_ms`, `hl7_batcher_{cpu,memory}_{request,limit}` | `batcher.enabled`, `batcher.maxPollRecords`, `batcher.pollTimeoutMs`, `batcher.batchingIntervalMs`, `batcher.resources` |
| `hl7_test_sender_enabled`, `hl7_test_sender_period`, `hl7_test_sender_{cpu,memory}_{request,limit}` | `testSender.enabled`, `testSender.period`, `testSender.resources` |
| `hl7_batcher_s3_bucket`, `hl7_batcher_s3_endpoint`, `hl7_batcher_s3_region`, `hl7_batcher_s3_access_key`, `hl7_batcher_s3_secret_key` | the base's `hl7_raw_bucket`, `s3_endpoint`, `s3_region`, `s3_lake_writer`, `s3_lake_writer_secret` |
| `hl7_listener_namespace`, `strimzi_operator_namespace`, `kafka_cluster_name`, `kafka_hl7_topic`, `kafka_hl7_batches_topic`, `hl7_listener_name`, `hl7_batcher_name`, `hl7_test_sender_name` | fixed at the role's defaults: the monitoring base's scrapes, alerts and dashboards name them |

Not in the artifact yet, so still Ansible's: aws mode (the lake-writer IRSA
ServiceAccount and SSE-S3), `kafka_storage_class` (the node pool takes the cluster
default) and air-gapped sites (the Strimzi chart comes from strimzi.io and its images from
quay.io). The listener's external Service is a LoadBalancer, as Ansible's: k3s's ServiceLB
serves it on each node's port 2575. Without a load balancer, set
`listener.service.type: NodePort`, because the release waits for the Service's address.

**Retention during an outage.** The role's runbook patches `retention.ms` on the
`hl7-messages` KafkaTopic; here Flux puts it back within 30 minutes. Raise the
`kafka_retention_ms` cluster-var instead (it also sets the broker's `log.retention.ms`),
or suspend `hl7-kafka` while the patch is needed. A `retention.bytes` the topic doesn't
declare is left alone, as under Ansible.

**Adopting an Ansible site.** Flux takes over the releases `strimzi-kafka-operator` and
`hl7-listener`, the Kafka, KafkaNodePool and KafkaTopic objects and Strimzi's CRDs (which
Ansible applied outside Helm) in place: the names are the same. Keep `kafka_storage_size`
at the live volume's size and the topics' partition counts at the live ones (Kafka never
shrinks them). Afterwards delete the Secret `hl7-batcher-s3-creds`, which the batcher no
longer reads. Just before the first reconcile, delete the five HL7 alert ConfigMaps
Ansible made in the monitoring namespace (`hl7-batcher-exchange-failures-alert`,
`hl7-batcher-stalled-alert`, `hl7-dead-letter-alert`, `hl7-exchange-failures-alert`,
`no-hl7-received-alert`): theirs hold `binaryData`, which the API server rejects next to
`data`. A site that renamed anything fixed above, or set `kafka_storage_class`, can't
adopt yet.

### Data Explorer (`components/data-explorer`, on-prem)
What the Ansible `data_explorer` role deploys: the chart release `data-explorer` (the app,
its Keycloak client as a realm fragment, its launchpad chip and a deep-link Ingress behind
oauth2-proxy), the `data_explorer` role and database on the CNPG cluster, and the Secret
with the database URL. It requires the `xnat` component, which the app browses as the
signed-in user. The fragment reconciler offers the `xnat-audience` and `legacy-xnat`
scopes the app's client asks for on every site (Ansible only with `enable_xnat`); a
fragment that names one fails on a site without XNAT. Turning it off
removes the release (the fragment reconciler then deletes the client); the namespace,
the Secrets, and the role and database (`retain`) stay, as with Ansible's removal.

| Ansible variable | Where |
| --- | --- |
| `data_explorer_namespace` | the cluster-var of the same name (default `data-explorer`) |
| `data_explorer_db_password` | `scout-secret-values` ([required-secrets.md](required-secrets.md)); a URL value, so only `A-Z a-z 0-9 . _ ~ -` |
| `enable_notifications` | the base cluster-var, as for the launchpad |
| `data_explorer_subdomain` | `subdomain` in `data-explorer-site-values` |
| `data_explorer_llm_url`, `data_explorer_llm_model`, `data_explorer_llm_api` | `llm.url`, `llm.model`, `llm.api` |
| `data_explorer_show_downloads`, `data_explorer_merge_inactive_subjects`, `data_explorer_max_json_bytes`, `data_explorer_resources` | `downloads.show`, `inactiveProjects.mergeSubjectsByLabel`, `maxJsonBytes`, `resources` |
| `data_explorer_trust_traefik_ca` | a `data-explorer-trusted-ca` Secret (key `ca.crt`, Ansible's copy works as is) and `trustedCa.secretName: data-explorer-trusted-ca` |

`data-explorer-site-values` is an optional ConfigMap (key `values.yaml`) in the
component's namespace; each value above defaults to the role's. The database URL Secret
reaches the app when its pod restarts (`kubectl -n <namespace> rollout restart deployment
data-explorer`); the role's password changes in Postgres at once (`cnpg.io/reload`).

**Adopting an Ansible site.** Flux takes over the release `data-explorer` in place, and
the DatabaseRole and Database take over the existing role and database. Copy
`data_explorer_db_password` from the live `data-explorer-database` Secret, rotating it
first if it uses characters outside the URL set.

### Chat (`components/chat`, on-prem)
What Ansible's `chatbot.yaml` playbook (`enable_chat`) deploys with the `open-webui`
role: the release `open-webui` with its Ollama subchart, the `openwebui` role and
database on the CNPG cluster (a DatabaseRole and Database, `retain`), the Secret `open-webui-secrets`,
the CSP Middleware, the `scout-knowledge` ConfigMap, the release `open-webui-bootstrap`
and the launchpad chip. The bootstrap release's Job runs at every install and upgrade:
it signs in as the bootstrap admin, re-hashing its stored password first so a rotated
password can't lock it out, then sets Open WebUI's functions, Scout Explorer models and
persisted settings through its API. Chat runs in `scout_analytics_namespace` (Ansible's
`chatbot_namespace` default) and has no cluster-vars of its own. The realm's
`open-webui` client, the token-refresh alert and the Open WebUI dashboard are in every
site's base already. Turning it off removes both releases and the chip; the Secrets, the
database and the volumes stay.

Ollama's values are in `open-webui-site-values` and the bootstrap's in
`open-webui-bootstrap-site-values`. Maps merge into the defaults
(`base/chat/server/files/`); lists replace them, so restate a whole list to change it.
`ollama.extraEnv` is one: a site that sets it restates the defaults'
`OLLAMA_KEEP_ALIVE: "-1"` (models stay loaded) and `OLLAMA_NO_CLOUD: "1"` (no Ollama
cloud models), or loses both.

| Ansible variable | Where |
| --- | --- |
| `ollama_gpu_enabled`, `ollama_resources`, `ollama_min_gpu_memory_gb`, `ollama_storage_size`, `ollama_storage_class` | `ollama.ollama.gpu.enabled`, `ollama.resources`, `ollama.affinity` (`null` for none), `ollama.persistentVolume.size`, `ollama.persistentVolume.storageClass` in `open-webui-site-values` |
| `open_webui_resources`, `open_webui_storage_size`, `open_webui_storage_class` | `resources`, `persistence.size`, `persistence.storageClass` |
| `ollama_models`, `scout_model_create`, and the `scout_models` Ollama creates | `ollama.lifecycle.postStart`, the whole hook. The default pulls `gemma4:31b` and creates `gemma4-31b-long:latest` from it |
| `open_webui_enable_arena_models`, `open_webui_bypass_admin_access_control`, `open_webui_enable_version_update_check`, `open_webui_context_compaction_*`, `open_webui_max_tool_call_iterations` | `extraEnvVars.<NAME>` (a map of strings) |
| `scout_models`, `ollama_default_model`, `open_webui_default_model_id`, `open_webui_task_model_id`, `open_webui_task_model_external_id`, `open_webui_enable_tags_generation`, `open_webui_enable_follow_up_generation`, `tool_server_connections` | `scoutModels`, `persistentConfig.*` in `open-webui-bootstrap-site-values` |
| `open_webui_filter_functions`, `open_webui_event_functions`, `open_webui_tool_functions` (their valves carry `open_webui_link_sanitizer_internal_domains`, `open_webui_show_release_notes`, `open_webui_report_viewer_timeout_seconds`) | `filterFunctions`, `eventFunctions`, `toolFunctions` |
| `open_webui_scout_*`, `open_webui_hide_base_models` | `scoutDefaults.*` |
| `open_webui_bootstrap_email`, `open_webui_bootstrap_name` | `bootstrap.email`, `bootstrap.name` |
| `open_webui_openai_connections`, `open_webui_token_refresh_schedule` | `openaiConnections`, `tokenRefresh.schedule`; `open_webui_openai_connection_secrets` is the site's Secret `open-webui-connection-secrets` (`required-secrets.md`) |
| `oauth_provider_name` | the base cluster-var |

Not in the artifact yet, so still Ansible's: air-gapped chat (the Squid proxy in
`open_webui_https_proxy`, models staged on NFS in `ollama_nfs_path` and its liveness
patch, the staging NetworkPolicies; the component pulls models from
registry.ollama.ai), `open_webui_trust_traefik_ca`, and turning off
`open_webui_csp_enabled` or `open_webui_admin_setup_enabled`. Open WebUI's session is
Scout's fixed 8 hours. Ansible's one-off model pull Job is Ollama's postStart hook here:
it runs in the background at every Ollama start, pulls only a model Ollama lacks (`ollama
pull` one by hand to take a moved tag), tries 4 times 5 minutes apart as the Job's
backoff, and logs to the Ollama container's log; restart Ollama to try again.

The Scout knowledge (`scout_knowledge_site_dir`, `scout_knowledge_exclude`) ships as the
stock `scout-knowledge` ConfigMap. A site with its own ships its own ConfigMap (the same
keys, `owui-system-prompt.md` among them) and sets `knowledge.configMap` to it in
`open-webui-bootstrap-site-values`, with any new `knowledge.checksum` there each time it
changes, which reruns the bootstrap.

**Rotation.** `open-webui-secrets` reaches Open WebUI only when its pod restarts
(`kubectl -n <analytics namespace> rollout restart statefulset open-webui`).
`open_webui_postgres_password` lands in Postgres at once (`cnpg.io/reload`); then
restart Open WebUI. A rotated
`open_webui_bootstrap_password` is taken at the bootstrap Job's next run, which a
Secret change does not start: `flux reconcile helmrelease open-webui-bootstrap -n
<analytics namespace> --force`. The same forced run takes a rotated key in the site's
`open-webui-connection-secrets` into Open WebUI's connections. A new
`open_webui_secret_key` signs every user out.

**Adopting an Ansible site.** Flux takes over the releases, `open-webui-secrets`,
`scout-knowledge` and `open-webui-launchpad` in place, and the CNPG objects take over the
role and database there. Delete `scout-knowledge` just before the first reconcile, so
Flux recreates it without keys only Ansible's apply owned (a site skill, a removed one).
The first reconcile rolls Open WebUI once (a pod annotation
holds the frame-location script instead of the role's checksum) and reruns the
bootstrap Job. Set `persistence.size` and `ollama.persistentVolume.size` to the live
PVCs' requests and their storage classes, and if the site changed `scout_models` or
`ollama_models`, the postStart hook to match. The base's `open-webui-frame-location`
now carries the report viewer's fill script, as the role's does. Rehearse on a copy of
the site first: helm-controller taking over the Ansible releases is not yet proven.

## Site apps
A site's own Pluggable Apps live in its site repo, in a Kustomization beside the two site
roots. The contract is in
[Install a Pluggable App](../docs/source/customize/install.md#with-gitops).

## Monitoring (on-prem)
The on-prem mode set ships the Ansible monitoring stack in `${prometheus_namespace}`:
Prometheus, Loki (single binary, on the in-cluster MinIO `loki-*` buckets), Alloy (pod
logs to Loki) and Grafana with Scout's dashboards and alert rules. The aws mode set ships
none; an aws site brings its own. Release names are Ansible's (`prometheus`, `loki`,
`alloy`, `grafana`), so Flux takes an Ansible site's releases over in place.

- **Site values** (`<release>-site-values`, see [Conventions](#conventions)): storage
  class and size, retention, resources, tolerations, cache sizes, Grafana's `grafana.ini`
  tuning. The fixed wiring is the pinned Grafana image, Keycloak login, ingress, Secret
  refs, datasources, sidecar labels, Scout's scrape jobs, the Alloy pipeline, and Loki's
  topology, schema and MinIO storage. A site adds scrape jobs as new `scrapeConfigs`
  keys. If the site Kustomization that applies the ConfigMap has `postBuild`
  substitution, write Grafana's `$__file{...}` as `$$__file{...}`.
- **Dashboards and alert rules** are `base/monitoring/grafana-content`, generated from
  `ansible/roles/grafana/templates` by `tooling/deploy/gen_grafana_content.py`. Edit the
  templates and re-run it; CI fails on drift. Every rule ships unpaused except
  `staging-guard-missing-alert`, paused as Ansible ships it without a staging guard
  (Ansible's `grafana_disabled_alerts` has no equivalent yet). An optional component's
  rules ship with it instead (`base/xnat/grafana-alerts`, `base/hl7-listener/grafana-alerts`),
  so a site without it gets none. No rule has a receiver: routing is the site's, see
  `required-secrets.md` (Grafana alert routing).
- **Email.** Set `grafana_smtp_password` in `scout-secret-values`, and in
  `grafana-site-values`:
  ```yaml
  grafana.ini:
    smtp:
      enabled: true
      host: smtp.example.edu:587
      user: alerts@example.edu
      password: $__file{/etc/secrets/smtp-grafana/password}
      from_address: alerts@example.edu
      from_name: Scout
  ```
- **Keycloak's certificate.** If Grafana doesn't trust the certificate Keycloak's URL
  serves (Ansible's `grafana_trust_traefik_ca`), put its CA in a `grafana-trusted-ca`
  Secret, key `ca.crt` (Ansible's copy works as is), and set
  `grafana.ini.auth.generic_oauth.tls_client_ca: /etc/secrets/trusted-ca/ca.crt` in
  `grafana-site-values`.
- **Plugins.** Grafana preinstalls its default app plugins from grafana.com at start.
  An air-gapped site sets `grafana.ini.plugins.preinstall_disabled: true` and
  `public_key_retrieval_disabled: true` in `grafana-site-values` and stages any plugins
  itself; the Ansible role's Harbor/ORAS init container is not in the artifact.
- **Adopting an Ansible site.** Before the first reconcile, copy each live PVC's size and
  storage class into the site values: `persistence.size` and `persistence.storageClassName`
  in `grafana-site-values`, `server.persistentVolume.size` and `.storageClass` in
  `prometheus-site-values`, `singleBinary.persistence.size` and `.storageClass` in
  `loki-site-values`. The defaults can be smaller than a site's (Grafana's is 5Gi,
  `inventory.example.yaml`'s 50Gi), and Kubernetes refuses to shrink a PVC or change its
  class, so the first upgrade would fail. Then delete in the monitoring namespace the
  ConfigMaps labeled `grafana_dashboard=1` or `grafana_alert=1` that Ansible made (they
  hold the same keys as `binaryData`, which the API server rejects next to `data`; keep
  `notification-policy`, and a component's alerts unless the site adopts that component:
  the `xnat-role-reconciler-*` ones and the HL7 listener's five), and the
  `postgres-ingest-db-secret` Secret (its datasource has the uid the artifact's now uses).

## Status
**Bases + DAG done for the ingest slice + the auth/analytics layer** (the shared
`Kustomization` DAG plus one per-mode set, acyclic): postgres, minio, hive, temporal
(on Postgres), extractor, valkey, keycloak (+ realm + fragment reconciler),
oauth2-proxy, opa, trino (ro+rw), superset (+ dashboards), launchpad, report-viewer,
jupyter.

Also shipped: launchpad, the aws ingress edge, and the on-prem Secret templates.
Also shipped on-prem: monitoring (Prometheus, Loki, Alloy, Grafana), and as
[optional components](#optional-components) XNAT (with its post-install API steps, role
reconciler and alerts), chat, Data Explorer, the HL7 listener, the data generator and
GPU. Not in the artifact yet: air-gapped sites, XNAT notice senders, and the dev-only
services (Orthanc, dcm4chee, MailHog); pluggable apps stay the site's.

Done since the scaffold: the per-namespace foundation bases (`base/scout-*-foundation`,
one owner per Namespace + shared HelmRepository) and the config-artifact publish job
(stamps the Scout charts' `0.0.0` placeholders from the haul). The on-prem Flux proof
(`.github/workflows/deploy-flux.yaml`) deploys the ingest and authentication dependency
closures on separate k3s runners from signed config/site artifacts. It runs ingest,
browser sign-in/access, and data-authorization tests. Superset, report-viewer and the
components listed above remain outside this CI proof; see the
[integration test scope](../docs/internal/integration_tests.md#on-prem-flux-artifact-proof).
