# ADR 0045: Trusting Scout's Internal CA

**Date:** 2026-12
**Status:** Proposed
**Decision Owner:** TAG Team

## Context

Scout's in-cluster TLS certificates come from `scout-internal-ca`, a self-signed CA that
cert-manager keeps in the `scout-ca` Secret in its own namespace. Trino's HTTPS listener
(ADR 0022) is the first service it signs. Every Trino client has to trust the CA: Superset
and its dashboard import, notebooks, report-viewer, test Jobs, and Pluggable Apps, which run
in namespaces Scout doesn't create and are installed by Ansible or by a site's Flux
repository.

A certificate's Secret also holds its private key, and a pod can mount a Secret or ConfigMap
only from its own namespace.

## Decision

**trust-manager publishes the CA's certificate to every namespace.** A trust-manager
`Bundle` named `scout-internal-ca` copies the `ca.crt` key of `scout-ca` into a ConfigMap
of the same name, key `ca.crt`, in every namespace, including namespaces created later. A
client mounts that ConfigMap from its own namespace and verifies against it. Clients never
mount a service's TLS Secret; only the service itself reads it.

**Every namespace, not a labelled set.** The certificate is public, and an app installed
into a namespace of its own gets the ConfigMap with nothing to opt into.

**Layer 0.** trust-manager and the Bundle are installed with cert-manager and the
ClusterIssuer, so the ConfigMap exists before any client in either lane. Ansible's
`cert_manager` role installs trust-manager, and the `cluster_issuer_setup` tasks create the
Bundle with the CA. A Flux site provides them as part of its Layer 0 (`deploy/README.md`),
and so does an aws site deployed by Ansible, which provides cert-manager and the
ClusterIssuer too; Ansible checks for the ConfigMap there before it deploys Trino.

**trust-manager's trust namespace is cert-manager's,** because that is where `scout-ca`
lives. trust-manager can read the Secrets there, the CA's key among them, which keeps that
key inside the namespace and controllers that already hold it. It writes ConfigMaps only;
its Secret targets stay off.

**The CA keeps its key when it renews** (`rotationPolicy: Never`). The renewed certificate
has the same subject and key, so certificates issued before the renewal still verify
against it, and trust-manager replaces every copy when the CA renews. A new key would
leave every service certificate unverifiable from the renewal until that service's
certificate is reissued.

**Clients mount the ConfigMap as required, not optional.** A pod that starts before the
ConfigMap exists waits for it, rather than running without the CA.

## Consequences

- One more Layer 0 controller, with its CRD and webhook. Its chart version is pinned in
  `versions.yaml`, and its image comes from quay.io, which air-gapped sites pull through
  Harbor.
- Every namespace carries the ConfigMap, `kube-system` included.
- A service the internal CA signs later is trusted the same way, with no change to clients.
- Replacing the CA's key is a deliberate operation: reissue every certificate it signed
  once the new certificate has reached the clients.

## Alternatives Considered

- **Mount `trino-tls` in each client.** It carries Trino's private key, and it can't be
  mounted outside Trino's namespace.
- **Pass the CA's PEM through each app's chart values.** Ansible can read it from the
  cluster, but a Flux site has no step that reads cluster state into values, and every copy
  goes stale when the CA renews.
- **Put the PEM in `cluster-vars` for Flux substitution.** A copy that someone has to
  refresh by hand when the CA renews.
- **A ClusterTrustBundle projected into pods.** Kubernetes-native, one cluster-scoped
  object and no controller. Neither cert-manager nor trust-manager writes one, so keeping it
  in step with renewals would need a writer of Scout's own, and only recent Kubernetes
  releases serve the API at `v1`. A ConfigMap is also something every chart can already
  mount. Worth revisiting once cert-manager's tools write ClusterTrustBundles and every
  cluster Scout supports serves them.

## Related

- **ADR 0022:** Trino's HTTPS listener and its certificate.
- **ADR 0031:** Layer 0, which a Flux site provides before reconciling Scout.
