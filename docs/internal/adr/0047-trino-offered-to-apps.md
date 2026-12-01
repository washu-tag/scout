# ADR 0047: Offering Trino to Pluggable Apps

**Date:** 2026-12
**Status:** Proposed
**Decision Owner:** TAG Team

## Context

User-facing Trino listens on two ports. HTTPS (8443) authenticates every request with a
Keycloak JWT (ADR 0022) and authorizes every query through OPA (ADR 0020). HTTP (8080)
carries worker-to-coordinator traffic under a shared secret. Trino's NetworkPolicy keeps
8080 to Trino's own pods and admits 8443 from Trino's namespace, where Superset, Jupyter and
report-viewer run.

Pluggable Apps run in namespaces of their own, and some of them query Trino. A
NetworkPolicy can only be written in the namespace of the pods it protects. For an app's
pods to reach Trino, either the app writes a policy into Trino's namespace, or Trino's own
policy admits the app.

Pluggable App contracts follow one model. The app declares what it needs, Scout bounds what
an app can declare, and the site offers each capability to every app at once, as with the
client scopes in ADR 0037. Installing an app is the site's approval of what it declares.

## Decision

**An app declares that it queries Trino by labelling its pods
`trino.scout.xnat.org/client: 'true'`.** The label is part of the app's chart, so it carries
exactly the trust the site gives the app by installing it.

**The site offers Trino to apps with one site-wide switch, off by default.** With the offer
on, Trino's own NetworkPolicy admits 8443 from labelled pods in any namespace. There is no
per-app setting. Under Ansible the switch is an inventory variable. Under GitOps it is a
`cluster-vars` key, which picks one of two NetworkPolicy value sets the Trino base ships.
Both are site configuration, outside any app's chart.

**The rest of Trino's policy doesn't depend on the offer.** 8443 is open to Trino's own
namespace, 8080 stays internal, and the metrics port is open only to Prometheus.

**The label is network reachability, not authorization.** A labelled pod can open a
connection to 8443. What it can read there depends on a Keycloak token and on OPA. Notebook
pods, which run arbitrary user code, sit in Trino's namespace, so an admitted app pod is
exposed to no more of Trino than a user's notebook is.

## Consequences

- An app needs Trino's Service name and a label on its own pods. It writes nothing outside
  its namespace and depends on nothing about how Trino is deployed.
- The label name is a contract with app authors. Changing it means changing Trino's policy
  and every app's chart together.
- Any workload that can create pods can set the label, so with the offer on, the network
  path is open to every workload in the cluster that asks for it, not only to Pluggable
  Apps. The site's control is whether to offer Trino at all.

## Alternatives Considered

**Each app's chart writes its own NetworkPolicy into Trino's namespace.** Rejected: the app
needs write access to a Scout namespace, depends on Trino's namespace and pod labels, and
decides for itself that it may reach Trino.

**The site labels each app's namespace.** Rejected: it is per-app site configuration, a
second approval of something the site approves by installing the app.

**Admit 8443 from every namespace, with no label and no switch.** Rejected: the site loses
its say over whether apps reach Trino at all, and an app no longer states that it does.

**An optional ConfigMap in Trino's namespace as the switch.** Rejected: app charts install
with cluster-wide rights and could create it, so the switch would not be the site's alone.
