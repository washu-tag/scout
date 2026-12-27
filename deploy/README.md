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
  `launchpad_clear_app_logins` (`"true"` or `"false"`) makes the launchpad clear each
  app's own login before a user signs in (ADR 0051); an omitted one is true on-prem and
  false on aws. The bases list no JupyterHub and no cookie of Chat, because this artifact
  installs neither: a site that runs one lists it in the values of the `launchpad` HelmRelease
  ([App Logins on a Shared Browser](../docs/source/operate/inventory.md#app-logins-on-a-shared-browser)).
  `superset_alb_class` and `temporal_alb_class` name the IngressClass of each app
  host's load balancer on aws, where `gen_cluster_vars.py` requires both, each with a value;
  on-prem nothing reads them. `keycloak_fragment_reconciler_offered_app_views` is the app
  views every Pluggable App's principal may read: `ALL`, which Ansible defaults to, a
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
(cloud), and on aws the `alb` IngressClass/IngressClassParams, the IngressClasses of the
app hosts ([App hosts on aws](#app-hosts-on-aws)) plus the IRSA roles in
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

An app host is a host under `server_hostname` (a key of `cluster-vars`) that serves one app, such as
`superset.<server_hostname>`. The hosts of the launchpad and of Keycloak are not app hosts.

Each app host of an aws site needs an Application Load Balancer (ALB) of its own, with two
kinds of rules for the host. `base/edge-aws` and `base/clear-login-aws` create both kinds of
rules for Superset and Temporal:

- **The deep-link redirect** sends a page load of the app's host to the launchpad, which
  opens the page in its own frame (ADR 0042). An ALB rule takes at most five condition
  values, and the redirect needs all five: one each for the path, the request method and the
  header `Sec-Fetch-Dest`, and two for the header `Sec-Fetch-Site`. The redirect therefore
  cannot name the host, and applies to every host of its ALB. For this reason no other host may
  share the ALB, least of all the launchpad's or Keycloak's.
- **The clear route** sends the path `/.scout/clear-login` of the app's host to the
  launchpad without a sign-in, so that the launchpad can clear the app's login (ADR 0051).
  The clear route is an Ingress of its own in the launchpad's namespace, the clear Ingress.

Ingresses with the same ALB group share one ALB. Where the group comes from depends on the
controller that creates the ALBs:

- On **EKS Auto Mode**, AWS runs the controller (`eks.amazonaws.com/alb`). This controller
  ignores the annotation `alb.ingress.kubernetes.io/group.name` and takes the group only
  from `group.name` in the IngressClassParams of the Ingress's IngressClass.
- On **standard EKS**, the site runs the AWS Load Balancer Controller (`ingress.k8s.aws/alb`)
  itself. This controller takes the group from `group.name` in the IngressClassParams, and
  reads the annotation only when the IngressClassParams sets no `group.name`.

Before a site takes the first artifact with the clear routes:

- **Plan a maintenance window.** The upgrade moves Superset and Temporal to new ALBs, and each
  of the two hosts is unreachable until its new ALB is ready and the DNS record points to it.
  On standard EKS the move happens with the upgrade itself, on EKS Auto Mode when the site
  changes the two keys of step 1. Taking the earlier artifact again moves both hosts back.
- **Add the keys `superset_alb_class` and `temporal_alb_class`** to a `cluster-vars` that is
  written without `gen_cluster_vars.py`. Without the keys, the Kustomizations `edge-aws` and
  `clear-login-aws` do not build under `StrictPostBuildSubstitutions`; without strict
  substitution, or with an empty value, Superset's and Temporal's Ingresses get no IngressClass.
- **Choose the value of both keys.** When the IngressClassParams of `alb` sets
  `group.name`, set both keys to the new IngressClasses in the same commit as the upgrade
  (step 1 says why). Otherwise both keys may stay at `alb` for the upgrade. On EKS Auto Mode each
  clear Ingress then has an ALB of its own, without a DNS record, so the check in step 4
  fails until the keys name the new IngressClasses; a site that does not want these two ALBs
  drops the Kustomization `clear-login-aws` with a patch until then. This has not been tried
  on a cluster.
- **Remove a site patch that adds the deep-link redirect** to the Ingress `superset-alb` or
  `temporal-alb`, in the commit that takes the new artifact, which contains the redirect.

What the site provides:

1. **One ALB per app host.** The keys `superset_alb_class` and `temporal_alb_class` of the
   `cluster-vars` ConfigMap name the IngressClass of Superset's and of Temporal's Ingresses.
   - On EKS Auto Mode, create one IngressClass with one IngressClassParams for each app
     host. Copy the whole `spec` of the IngressClassParams of the class `alb`, and add a
     `group.name` that no other IngressClassParams uses. Scout's Ingresses carry no
     annotation for the scheme, the subnets or the allowed source addresses, so an
     IngressClassParams with only `group.name` creates an ALB without the site's `scheme`,
     `subnets` and `inboundCIDRs`: Superset and Temporal can become unreachable from the
     internet, or reachable from addresses that the site shuts out. For Superset, on a site
     whose class `alb` sets only the scheme:

     ```yaml
     apiVersion: eks.amazonaws.com/v1
     kind: IngressClassParams
     metadata:
       name: scout-superset
     spec:
       scheme: internet-facing
       group:
         name: scout-superset
     ---
     apiVersion: networking.k8s.io/v1
     kind: IngressClass
     metadata:
       name: scout-superset
     spec:
       controller: eks.amazonaws.com/alb
       parameters:
         apiGroup: eks.amazonaws.com
         kind: IngressClassParams
         name: scout-superset
     ```

   - On standard EKS, set both keys to `alb` when the IngressClassParams of the
     class `alb` sets no `group.name`. The annotation `alb.ingress.kubernetes.io/group.name`
     of Scout's Ingresses (`<alb_group_name>-superset` and `<alb_group_name>-temporal`, from
     the `cluster-vars` key `alb_group_name`) then gives each app host its own ALB. When the
     IngressClassParams of `alb` sets `group.name`, every Ingress of the class shares one ALB,
     where the deep-link redirect also redirects the launchpad's and Keycloak's pages, and
     nobody can sign in. Such a site creates one IngressClass for each app host, as on EKS Auto
     Mode, with the controller `ingress.k8s.aws/alb`, the API version
     `elbv2.k8s.aws/v1beta1` and the `apiGroup` `elbv2.k8s.aws`. The standard EKS setup has
     not been tried on a cluster.
2. **A clear Ingress for each app host whose Ingress the site creates itself**, such as
   Grafana or a Pluggable App. First give the app's own Ingress an ALB of its own, as in step
   1, and the deep-link redirect, as in `base/edge-aws/superset-ingress.yaml`. Then copy
   `base/clear-login-aws/superset.yaml` and set:
   - a new `metadata.name`;
   - the host, and the launchpad's namespace;
   - `ingressClassName`: the IngressClass of the app's own Ingress;
   - `alb.ingress.kubernetes.io/group.name`: on standard EKS, the value of the app's own
     Ingress. A copy that keeps `<alb_group_name>-superset` puts the clear route on
     Superset's ALB, and the check in step 4 never answers for the app's host;
   - `alb.ingress.kubernetes.io/listen-ports` as on the app's own Ingress, and in
     `alb.ingress.kubernetes.io/certificate-arn` a certificate that covers the host.

   Keep the rest of the copy, the label `launchpad.scout.xnat.org/clear-login: 'true'`
   included; the comments in the file give the reasons. To undo, set the `cluster-vars` key
   `launchpad_clear_app_logins` to `"false"` (step 4) and delete the clear Ingress.

   A JupyterHub that gives each user's notebook server a host of its own,
   `<username>.jupyter.<server_hostname>`, needs the clear route on those hosts too. The clear
   Ingress of such a JupyterHub gets a second rule with the host `*.jupyter.<server_hostname>`,
   and the certificate must cover that name. JupyterHub's own host and its users' hosts are one
   app and share one ALB. On these hosts the deep-link redirect also covers page loads with
   `Sec-Fetch-Site: same-origin` (ADR 0042).
3. **An admission policy that lists IngressClass names or requires a sign-in on public
   Ingresses**, if the site has one, must accept the new IngressClasses and the Ingresses
   with the label `launchpad.scout.xnat.org/clear-login`.
4. **Turning clearing on.** Leave the `cluster-vars` key `launchpad_clear_app_logins` at `"false"`
   until `curl "https://<host>/.scout/clear-login?probe=1"` answers `{"clearRoute":true}`
   for every host that the launchpad clears: every app host with a tile on the launchpad's
   home page, every host in `auth.clearHosts`, and one user's host of a JupyterHub that gives
   each user a host. The check also answers while the key is `"false"`. The built-in tiles
   Analytics and Notebooks count: on a site without a JupyterHub, `jupyter.<server_hostname>`
   has a tile and no clear route. With `launchpad_clear_app_logins` at `"true"`, the launchpad
   opens no app on a host whose clear route does not answer, and a sign-in waits several
   seconds for such a host. When the clear route of a user's notebook host does not answer,
   the launchpad keeps Notebooks closed for the next user of that browser for up to 14 days.
   Before the change to `"true"`, list in the launchpad's values the JupyterHubs, login cookies
   and app hosts that need an entry, and tell users what the change clears
   ([App Logins on a Shared Browser](../docs/source/operate/inventory.md#app-logins-on-a-shared-browser)).
   Setting the key back to `"false"` turns clearing off; what steps 1 to 3 created can stay.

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
