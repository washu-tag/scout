# ADR 0047: Trino for Pluggable Apps

**Date:** 2026-12
**Status:** Proposed
**Decision Owner:** TAG Team

## Context

User-facing Trino listens on two ports. HTTPS (8443) authenticates every request with a
Keycloak JWT (ADR 0022) and authorizes every query through OPA (ADR 0020). HTTP (8080)
carries worker-to-coordinator traffic under a shared secret. Trino's NetworkPolicy keeps
8080 to Trino's own pods and admits 8443 from Trino's namespace, where Superset, Jupyter and
report-viewer run. Notebook pods there run arbitrary user code.

Pluggable Apps run in namespaces of their own, and some of them query Trino. A
NetworkPolicy can only be written in the namespace of the pods it protects, so for an app's
pods to reach Trino, either the app writes a policy into Trino's namespace or Trino's own
policy admits the app.

App charts install with cluster-admin rights in both deploy lanes. Installing an app is the
site's approval of what its chart declares (ADR 0037).

## Decision

**An app declares that it queries Trino by labelling its pods
`trino.scout.xnat.org/client: 'true'`.** Trino's own NetworkPolicy admits 8443 from
labelled pods in any namespace. The label is part of the app's chart, so the site approves
it by installing the app.

**The label is network reachability, not authorization.** A labelled pod can open a
connection to 8443. What it can read there depends on a Keycloak token and on OPA, so an
admitted app pod is exposed to no more of Trino than a notebook is.

**The rest of Trino's policy is unchanged.** 8443 is open to Trino's own namespace, 8080
stays internal, and the metrics port is open only to Prometheus.

## Consequences

- An app needs Trino's Service name and a label on its own pods. It writes nothing outside
  its namespace and depends on nothing about how Trino is deployed.
- The label name is a contract with app authors. Changing it means changing Trino's policy
  and every app's chart together.
- Any workload that can create pods can set the label, so Trino's HTTPS port, including the
  endpoints it serves without a token, is reachable from every namespace by a pod that asks.

## Alternatives Considered

**A site-wide switch, off by default, that decides whether Trino admits labelled pods.**
Rejected: an app chart installs with cluster-admin rights and can write its own policy into
Trino's namespace, so the switch would bind only apps that label their pods. What it would
keep out is unauthenticated reachability of a port whose data is gated by the JWT and OPA,
which doesn't justify a second policy variant in each deploy lane and a setting every site
that installs a querying app has to change.

**Each app's chart writes its own NetworkPolicy into Trino's namespace.** Rejected: the app
depends on Trino's namespace and pod labels, neither of which Scout publishes, and writes
into a namespace Scout owns.

**The site labels each app's namespace.** Rejected: it is per-app site configuration, a
second approval of something the site approves by installing the app.

**Admit 8443 from every namespace, with no label.** Rejected: an app no longer states that
it queries Trino, and every pod in the cluster can reach Trino whether or not it uses it.
