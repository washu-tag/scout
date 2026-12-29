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
- `modes/{on-prem,aws}/` — the per-mode Flux set, a sibling of `flux/` (not nested under
  it, so `flux/` has no subdir to recurse into): the `secrets-ready` gate (inert in aws;
  the Secret templates on-prem), the `storage-ready` gate (inert in aws; the real MinIO
  tenant on-prem), the ingress edge, and on-prem MinIO + oauth2-proxy.
  `flux/` holds only the shared set, so a site reconciles it plus exactly one mode via a
  Kustomization pointing at `./modes/${service_mode}`. The lake consumers dependsOn the
  mode-agnostic `storage-ready` name, supplied by whichever mode the site selects.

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
  routes ([App hosts on aws](#app-hosts-on-aws)). The bases list no JupyterHub and no
  cookie of Chat, because this artifact installs neither: a site that runs one lists it in
  the values of the `launchpad` HelmRelease
  ([App Logins on a Shared Browser](../docs/source/operate/inventory.md#app-logins-on-a-shared-browser)).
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
`tooling/deploy/gen_secret_values.py`.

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
`superset.<server_hostname>` and `temporal.<server_hostname>`. The directory gives each:

- **A clear route:** an Ingress in the launchpad's namespace, the clear Ingress, which sends
  the path `/.scout/clear-login` of the app host to the launchpad without a sign-in. It
  must be on the load balancer of the app's own Ingress, before the app's rules.
- **The redirect of page loads to the launchpad** (ADR 0042), on the app's own Ingress, so
  that the launchpad clears the host before the app opens. A load balancer rule takes five
  condition values, so the redirect is three rules, and each names its host. A rule before
  them keeps the load balancer's sign-in callback, `/oauth2/idpresponse`.
- **A named load balancer group** on the app's own Ingress, because a clear Ingress can join
  only a group that has a name, and the IngressClass from the `cluster-vars` key
  `superset_alb_class` or `temporal_alb_class`. A missing or empty key is `alb`;
  `gen_cluster_vars.py` does not write these two keys, so a site adds one by hand.

Tested on a real load balancer (ADR 0051): on EKS Auto Mode, the load balancer follows
`alb.ingress.kubernetes.io/group.order`, so the rule of a clear Ingress comes before the
app's. Only the load balancer group and the rule order were tested, over HTTP and without
a login. Not tested on a real load balancer: HTTPS, the OIDC sign-in on the app's Ingress,
the load balancer cookies, the redirect rules, and the two-user browser test. The three
host-named redirect rules are new: sites have run a redirect of two rules without a host
name, with each app on a load balancer of its own. Clearing stays off on aws until that
test has passed.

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
    when the key is empty), and `<alb_group_name>-temporal` for Temporal, whose Ingress
    sets a policy for its whole load balancer.
  - EKS Auto Mode without it: create one IngressClass with one IngressClassParams for each
    app host, and name it in the app's key. Copy the whole `spec` of the IngressClassParams
    of `alb` and add a `group.name` that no other IngressClassParams uses. Scout's
    Ingresses carry no annotation for the scheme, the subnets or the allowed source
    addresses, so a copy with only `group.name` can make the app unreachable, or reachable
    from addresses that the site shuts out.
- **A maintenance window where a host moves to a new load balancer.** The host is
  unreachable until the new load balancer is ready and the DNS record points to it. On
  standard EKS without `group.name` in the IngressClassParams, Temporal moves, because its
  Ingress had no group, and Superset moves when `alb_group_name` is empty. On EKS Auto Mode
  a host moves when the site names a new IngressClass for it. Otherwise no host moves.
- **A clear route for the host of every launchpad tile.** For an app host whose Ingress
  the site creates itself, such as Grafana, a Pluggable App, or a JupyterHub with the
  notebook host of each user, give that Ingress a named group and the redirect
  (`superset-alb.yaml` and `open-in-launchpad.yaml` in the directory), then copy
  `clear-login-superset.yaml` with a new name, the app's host, IngressClass, group and
  certificate. Keep its `pathType: Exact`. An admission policy that lists IngressClass
  names or requires a sign-in on public Ingresses must accept the new classes and the
  clear Ingresses, which carry the label `launchpad.scout.xnat.org/clear-login`. List a
  JupyterHub and the cookies that need an entry in the launchpad's values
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

   A site that already adds a callback rule or a deep-link redirect to `superset-alb` or
   `temporal-alb` with a patch of its own removes that patch in the same commit: the
   directory brings both. Then, for each tile's host,
   `curl -X POST -H "Origin: https://<server_hostname>" https://<app host>/.scout/clear-login`
   must answer `{"cleared":true}`.
2. **The launchpad.** Set `launchpad_clear_app_logins: "true"` in `cluster-vars`.

With only step 1, the launchpad clears nothing, which is harmless. With only step 2, the
clear of an app host fails, so every change of user on a browser ends the sign-in with the
notice that names the host.

A site switches off in the reverse order: first the key back to `"false"`, after which the
next user of a browser can again open an app as the earlier user, then the patch. Flux then
removes the two clear Ingresses and returns the Ingresses of Superset and Temporal to
`base/edge-aws`, which moves back a host that moved.

## Site apps
A site's own Pluggable Apps live in its site repo, in a Kustomization beside the two site
roots. The contract is in
[Install a Pluggable App](../docs/source/customize/install.md#with-gitops).

## Status
**Bases + DAG done for the ingest slice + the auth/analytics layer** (the shared
`Kustomization` DAG plus one per-mode set, acyclic): postgres, minio, hive, temporal
(on Postgres), extractor, valkey, keycloak (+ realm + fragment reconciler),
oauth2-proxy, opa, trino (ro+rw), superset (+ dashboards), launchpad.

Also shipped: launchpad, the aws ingress edge, and the on-prem Secret templates.
Remaining components: jupyter, report-viewer, monitoring, and the feature Components
(chat/xnat/data-generator/gpu).

Done since the scaffold: the per-namespace foundation bases (`base/scout-*-foundation`,
one owner per Namespace + shared HelmRepository) and the config-artifact publish job
(stamps the Scout charts' `0.0.0` placeholders from the haul). The on-prem Flux proof
(`.github/workflows/deploy-flux.yaml`) deploys the ingest and authentication dependency
closures on separate k3s runners from signed config/site artifacts. It runs ingest,
browser sign-in/access, and data-authorization tests. Superset and the components
listed above remain outside this CI proof; see the
[integration test scope](../docs/internal/integration_tests.md#on-prem-flux-artifact-proof).
