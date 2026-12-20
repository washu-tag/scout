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
     `<workload>-edge-${service_mode}` (trino, extractor, opa, superset, launchpad).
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

## Sign-out page rule on aws app Ingresses
Words in this section:
- **Sign out** is the launchpad's **Sign out** button and everything one click on the button
  starts. Sign out runs three steps, one after the other: (1) end the user's **app login**
  (the login each app keeps for itself: its own cookie, server-side session or browser
  storage) on each app host that has a sign-out frame; (2) end the user's Keycloak login and
  the launchpad's own login; (3) send the browser to Keycloak's logout address.
- A **sign-out frame** is a hidden frame in the launchpad's page that loads the launchpad's
  sign-out page, `/_scout/signout`, on one app's host, such as
  `https://grafana.<root host>/_scout/signout`. The page runs on the app's origin, so its
  script can call the app's logout and remove that host's cookies and storage.
- The **root host** is the site's main host name, the value of `${server_hostname}`, where
  the launchpad runs. The sign-out page loads its script from the root host.
- A **chip** is one tile of the launchpad's catalog. The chip field `signOut` names the
  recipe (the logout request and check) that Sign out runs on the chip's host
  (`docs/source/customize/launchpad-chips.md`, section "Sign out").
- The launchpad's Helm value `auth.signOutHosts` lists extra app hosts for sign-out frames,
  for apps without a chip, as `{label, signOut}` items, where `label` is the first part of
  the host name. A site sets the value in its launchpad values.
- The **shared login** on aws is the ALB's own OIDC login (the cookies
  `AWSELBAuthSessionCookie-*` on each host), which the ALB checks before each request to an
  app host.

The full design is in `docs/internal/authentication.md`, section "Sign Out".

On-prem, a Traefik route that ships with the launchpad sends `/_scout/signout` on every app
host to the launchpad, and a site does nothing. In mode `aws` the ALB answers
`/_scout/signout` itself: an **ALB listener rule**, made from an Ingress path
`/_scout/signout` whose backend names the action annotation
`alb.ingress.kubernetes.io/actions.scout-signout`, returns the sign-out page with a
`fixed-response` action (an AWS Load Balancer Controller action that answers with a fixed
body and calls no backend service). The ALB (AWS Application Load Balancer) answers the
path only on hosts whose Ingress has this rule:

- **Ingresses of this folder.** `deploy/` deploys two app Ingresses on aws, for Analytics
  (Superset, `base/edge-aws/superset-ingress.yaml`) and the Orchestrator (Temporal UI,
  `base/edge-aws/temporal-ingress.yaml`). Both already carry the rule.
- **Ingresses the site deploys.** Every other app on an aws site comes from the site's own
  deployment (see "Status": jupyter, report-viewer, monitoring, chat and xnat are not in
  this artifact; Data Explorer comes from its own chart `helm/data-explorer`, which this
  folder does not deploy). The site adds the rule to the Ingress of each such app host that gets a
  sign-out frame:
  - JupyterHub's host: the launchpad chart's Notebooks chip has `signOut: jupyterhub`. A
    user's notebook server on a host of its own gets a sign-out frame too, once the
    launchpad has seen that server open in its Notebooks frame, so every such user-server
    host needs the rule.
  - Data Explorer's host: the chip of the chart `helm/data-explorer` has
    `signOut: data-explorer`.
  - Report Viewer's host (`report-viewer`): an aws site lists Report Viewer in
    `auth.signOutHosts` as `{label: report-viewer, signOut: report-viewer}`, and adds the
    rule to Report Viewer's Ingress.
  - The host of each chip that the site ships with the apps it deploys and that has a
    `signOut` value, for example the chips for Monitor (Grafana), Chat (Open WebUI) or XNAT
    (in the Ansible deployment Scout makes these chips; on aws the site does), and for a Pluggable App
    (see "Site apps") that runs one of the apps with a recipe.

  An app host that gets no sign-out frame (a chip without `signOut`) needs no rule.

How to add the rule to an Ingress:
1. Copy the annotation `alb.ingress.kubernetes.io/actions.scout-signout` from
   `base/edge-aws/signout-rules/signout-rule.yaml` into the Ingress's
   `metadata.annotations`.
2. Copy that file's path entry `/_scout/signout` (`pathType: Exact`, backend service
   `scout-signout` with port name `use-annotation`) into the Ingress rule's `paths`, before
   the path `/`.
3. Keep the Ingress on the ALB's OIDC check (`alb.ingress.kubernetes.io/auth-type: oidc`),
   as Scout's own Ingresses are.

`base/edge-aws/kustomization.yaml` does not list `signout-rules/`, so Flux applies nothing
from that folder; the file is only a source to copy. The file contains `${server_hostname}`,
a Flux postBuild substitution (see "Conventions"). An Ingress that the site applies through
a Flux Kustomization with `postBuild.substituteFrom: cluster-vars` may contain
`${server_hostname}` as written, because Flux replaces it; an Ingress that the site applies another way (for example with its
own Helm chart) needs the root host written in place of `${server_hostname}`.

The rule's response body is a copy of the launchpad's sign-out page. A unit test of the
launchpad checks that the copies under `base/edge-aws/` (the two Ingresses and
`signout-rules/signout-rule.yaml`) match the page; a site's own copies are
outside that test. At each Scout upgrade, compare the site's copies with
`base/edge-aws/signout-rules/signout-rule.yaml` of the new release and update them when the
body differs.

What happens without the rule: the ALB sends `GET /_scout/signout` to the app (or to the
ALB's default answer) instead of the sign-out page, so the sign-out frame never answers.
The app on that host keeps the user's app login until the app's own time limit; steps 2 and 3 of Sign
out still run.

Scout's own files already set the launchpad's Helm value `auth.signOutEdge` to `aws` in mode
`aws` (the ConfigMap `launchpad-edge-aws` in `base/launchpad/edge.yaml`, which the
launchpad's HelmRelease reads through `valuesFrom`). A site must not override the value.

To check the hosts, click **Sign out** with the browser console open. The launchpad logs one
line `[scout-signout] <host> <result> <ms>` per sign-out frame, where `<ms>` is the time
since the click in milliseconds and `<result>` is:
- `confirmed`: the sign-out page ran on that host and the recipe's check passed;
- `not-confirmed`: the sign-out page ran but the check failed;
- `no-answer`: no answer in time. A missing rule on that host gives this result.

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
