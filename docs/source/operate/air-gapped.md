# Air-Gapped Deployment

This guide covers deploying Scout in air-gapped environments where production nodes do not have internet access.

## Overview

Scout supports air-gapped deployments through a staging node architecture. Ansible automatically deploys a K3s cluster and Harbor registry on the staging node, which acts as a proxy between the internet and your production cluster.

### Architecture

```
┌──────────────┐         ┌──────────────────────────────┐
│   Internet   │────────▶│  Staging Node                │
└──────────────┘         │  - K3s cluster (standalone)  │
                         │  - Harbor registry proxy     │
                         │  - Squid forward proxy       │
                         └──────────────────────────────┘
                                          │
┌───────────────────────┐                 │ HTTPS (registry)
│  Ansible Control Node │                 │
│  ("Jump Node")        │                 │
│  - Helm CLI           │                 │
│  - Scout repo         │                 │
│  - Kubeconfig access  │                 │
└───────────┬───────────┘                 │
            │ K8s API                     │
            │                             │
            ▼                             ▼
┌─────────────────────────────────────────────────────────┐
│  Production K3s Cluster                                 │
│  - No internet access                                   │
│  - Pulls images via Harbor                              │
│  - Managed by Ansible from jump node                    │
└─────────────────────────────────────────────────────────┘
```

**How it works:**
- Harbor pull-through proxy automatically caches container images from the internet
- Production nodes pull images through Harbor without needing internet access
- K3s artifacts are downloaded to the Ansible control node and distributed to air-gapped production nodes
- SELinux packages are downloaded via a Kubernetes Job on the staging cluster

## Requirements

To pin Superset's dockerize init image, or to pull it from a registry the K3s
mirrors don't cover, set `superset_init_image_repository` and
`superset_init_image_tag` in the Ansible inventory or GitOps `cluster-vars`. Use a
repository without a tag or digest, and a tag such as
`dockerize@sha256:<verified-digest>`; the chart joins them with a colon. These
optional values apply to Deployment init containers and the database-init Helm
hook. Staging-node installations already route the default Docker Hub image
through Harbor's K3s registry mirror, including hook pods. Both deployment paths
default to `apache/superset` and `dockerize`. The GitOps generator emits these keys
even for older site values files; existing `cluster-vars` ConfigMaps without them
use the same defaults.

### Operating System

**Critical:** Production K3s nodes must run **Rocky Linux 9** (or compatible RHEL 9-based distribution).

This requirement exists because air-gapped installations download SELinux packages (`k3s-selinux` and `container-selinux`) from Rancher's repository using a Kubernetes Job that runs Rocky Linux 9 containers. The downloaded packages must match the production node OS to ensure compatibility.

### Staging Node

- Internet access for downloading artifacts and container images
- Separate physical or virtual machine from production cluster
- Sufficient storage for Harbor registry cache (recommend 100Gi+)
- SSH access from Ansible control node
- Rocky Linux 9 (recommended for consistency, but not strictly required)

### Production Nodes

- Rocky Linux 9 (required)
- No internet access needed
- Network connectivity to staging node Harbor registry
- SSH access from Ansible control node

### Ansible Control Node

- Network access to both staging and production K8s API servers (port 6443)
- `kubectl` command-line tool installed
- Ansible `kubernetes.core` collection installed
- Internet access (for downloading Helm charts and k3s artifacts to control node)

### Network Connectivity

- Production nodes → Staging Harbor (HTTPS, typically port 443 but configurable in the inventory)
- Production nodes → Staging Squid proxy (TCP port 3128 for IdP authentication; 3129 for ACME certificates when cert-manager uses ACME; 3131 for model gateways when `squid_llm_domains` is set)
- Ansible control → Staging K8s API (port 6443)
- Ansible control → Production K8s API (port 6443)
- Ansible control → All nodes (SSH, port 22)

(staging-host-configuration)=
## Staging Host Configuration

### Adding Staging to Inventory

Add a `staging` group to your `inventory.yaml`:

```yaml
staging:
  hosts:
    staging.example.edu:
      ansible_host: staging
      ansible_python_interpreter: /usr/bin/python3
  vars:
    # K3s cluster join token for staging cluster
    staging_k3s_token: !vault |
          $ANSIBLE_VAULT;1.1;AES256
          ...encrypted token...

    # Harbor admin password
    harbor_admin_password: !vault |
          $ANSIBLE_VAULT;1.1;AES256
          ...encrypted password...

    # Storage size for Harbor registry cache
    harbor_storage_size: 100Gi
```

### Required Variables

| Variable | Description |
|----------|-------------|
| `staging_k3s_token` | Cluster join token for the staging K3s cluster (separate from production `k3s_token`) |
| `harbor_admin_password` | Admin password for Harbor web UI and API |
| `harbor_storage_size` | Persistent volume size for cached images (recommend 100Gi minimum) |

### Generating Staging Credentials

Generate and encrypt credentials using Ansible Vault:

```bash
# Generate staging K3s token
openssl rand -hex 32 | ansible-vault encrypt_string --vault-password-file vault/pwd.sh --name 'staging_k3s_token'

# Generate Harbor admin password
openssl rand -hex 32 | ansible-vault encrypt_string --vault-password-file vault/pwd.sh --name 'harbor_admin_password'
```

See {ref}`configuring-secrets` for more details on Ansible Vault.

### Optional TLS Configuration

By default, the staging playbook generates a self-signed TLS certificate for Harbor ingress mode. To use your own certificate, define in staging vars:

```yaml
staging:
  vars:
    tls_cert_path: /path/to/cert.pem
    tls_key_path: /path/to/key.pem
```

When using self-signed certs, k3s nodes skip TLS verification. When providing valid certs, TLS verification is enabled.

To use bare hostname (no subdomain):

```yaml
staging:
  vars:
    harbor_subdomain: ''  # Uses staging hostname directly instead of harbor.<hostname>
```

## Air-Gapped Configuration Variables

### Enabling Air-Gapped Mode

Set the global `air_gapped` flag in your inventory:

```yaml
all:
  vars:
    air_gapped: true
```

### K3s Air-Gapped Variables

Configure these variables in the `k3s_cluster` vars section or globally in `all` vars:

```yaml
k3s_cluster:
  vars:
    # Enable air-gapped installation mode (default: false)
    air_gapped: true

    # Timeout for downloading k3s artifacts to control node in seconds (default: 300)
    k3s_artifact_download_timeout: 300

    # SELinux package installation (default: auto-detect based on target node SELinux status)
    # Set to true/false to override auto-detection
    # k3s_selinux_enabled: true

    # Rancher repository channel for SELinux packages (default: stable)
    # Options: stable, testing, latest
    k3s_selinux_channel: stable
```

### Variable Reference

| Variable | Default | Description |
|----------|---------|-------------|
| `air_gapped` | `false` | Enable air-gapped installation mode |
| `k3s_artifact_download_timeout` | `300` | Timeout in seconds for downloading k3s binary and install script to Ansible control node |
| `k3s_selinux_enabled` | auto-detect | Install SELinux packages (`k3s-selinux`, `container-selinux`). Set to `true`/`false` to override auto-detection based on target host SELinux status |
| `k3s_selinux_channel` | `stable` | Rancher repository channel for SELinux packages. Options: `stable`, `testing`, `latest` |
| `k3s_selinux_rpm_site` | `rpm.rancher.io` | Rancher RPM repository site (rarely needs changing) |

## Deployment Steps

Follow these steps to deploy Scout in air-gapped mode:

### 1. Enable Air-Gapped Mode

Set `air_gapped: true` in your inventory file:

```yaml
all:
  vars:
    air_gapped: true
```

### 2. Configure Staging Host

Add the staging host and credentials to your inventory (see {ref}`staging-host-configuration` above).

### 3. Configure Production Cluster

Define your production K3s cluster nodes as usual in the `server`, `workers`, and optionally `gpu_workers` groups. Ensure all nodes run Rocky Linux 9.

```yaml
server:
  hosts:
    prod-server.example.edu:
      ansible_host: prod-server

workers:
  hosts:
    prod-worker-1.example.edu:
      ansible_host: worker-1
    prod-worker-2.example.edu:
      ansible_host: worker-2
```

### 4. Deploy

Deploy Scout components normally:

```bash
ansible-playbook -i inventory.yaml playbooks/main.yaml

# Or use the Makefile
make all
```

**What happens:**
- `staging` play installs a single-node K3s cluster on the staging host (online mode), deploys Traefik, Harbor (container image proxy), and Nexus (package proxy for conda/PyPI/Maven) via Helm, and installs Squid forward proxy for outbound IdP access
- `k3s` play
  - Downloads K3s artifacts (binary, install script) to Ansible control node
  - Downloads SELinux packages via Kubernetes Job on staging cluster
  - Distributes artifacts to production nodes that lack internet access
  - Installs K3s with Harbor registry mirrors configured so production nodes can pull container images through Harbor
- Other Scout plays
  - Helm charts are deployed from Ansible control node (charts are bundled in the Scout repository)
  - Container images are pulled by production nodes through Harbor
  - Harbor automatically caches images from upstream registries on first pull

## Disconnected site preload inventory

The deployment above assumes the staging node can fetch from upstream registries.
For a fully disconnected site, the **team assembling the site's installation media**
must supply a site-specific preload manifest with the kit, for example
`site-images.yaml` in Hauler `kind: Images` format with digest-pinned references.
Request this manifest from that team before selecting preloaded Harbor projects.
It is a site deliverable, not a file currently generated or published by Scout.

Build the full list from the selected chart versions and rendered site values,
including regular, init and helper containers, operator-managed operands such as
CNPG's Postgres image, and images embedded in configuration such as JupyterHub's
single-user profiles. Include staging, cluster bootstrap and enabled optional
components. The installation-media team must resolve these images to digests and
verify that their complete image graphs are present in the supplied media.

The release's OCI manifest artifact contains `haul.yaml` and `haul-upstream.yaml`,
which list what that build carries. The latter comes from the explicit supplement
in [`upstream-images.txt`](https://github.com/washu-tag/scout/blob/main/tooling/manifest/upstream-images.txt); its tag
references can be listed from the repository root with:

```bash
python3 tooling/manifest/resolve_upstream.py \
  tooling/manifest/upstream-images.txt ansible/group_vars/all/versions.yaml
```

That supplement covers Scout wrapper-chart dependencies and Valkey. It does not
enumerate all upstream-chart images, such as CNPG Postgres and the Temporal server,
so the release inventory alone is not the full site preload manifest. Scout does
not currently provide an automatic complete-site inventory generator; the rendered
BOM design is described in [ADR 0031](https://github.com/washu-tag/scout/blob/main/docs/internal/adr/0031-gitops-deployment-base.md).

## How It Works

### Harbor Pull-Through Proxy

Harbor acts as a transparent caching proxy for container registries:

1. Production pod requests an image (e.g., `docker.io/postgres:15`)
2. K3s containerd is configured to rewrite requests to Harbor (e.g., `staging.example.edu/dockerhub-proxy/postgres:15`)
3. Harbor checks its cache:
   - **Cache hit:** Returns cached image immediately
   - **Cache miss:** Downloads from internet, caches, returns to requester
4. Subsequent requests for the same image are served from Harbor cache

**Supported registries:**
- Docker Hub (`docker.io`)
- GitHub Container Registry (`ghcr.io`)
- Quay.io (`quay.io`)
- K8ssandra Container Registry (`cr.k8ssandra.io`)
- Kubernetes Registry (`registry.k8s.io`)
- Elastic Docker Registry (`docker.elastic.co`)
- NVIDIA GPU Cloud (`nvcr.io`)
- Apache Superset (`apachesuperset.docker.scarf.sh`)

### Squid Forward Proxy

Squid is installed as a system service on the staging node to provide outbound HTTPS access for services on the air-gapped production cluster that need to reach external APIs: Keycloak's calls to external identity providers (IdPs), cert-manager's ACME certificate requests, notebooks' and Open WebUI's calls to model gateways, and Forgejo's repository imports and pull mirrors.

**How it works:**

1. Squid listens on a separate port for each kind of client, each with its own strict domain allowlist, so a client can reach only the domains its port allows
2. Each client on the production cluster is configured to use its own port
3. Squid permits HTTPS CONNECT requests only to allowed domains, and only from the production cluster's nodes, denying all other traffic
4. Domains are matched by name only, so a request to a bare IP address is denied even if the address's reverse DNS name is an allowed domain

**Ports and allowed domains:**

| Port | Clients | Domains allowed |
|------|---------|-----------------|
| 3128 (`squid_port`) | Keycloak | `login.microsoftonline.com` and `graph.microsoft.com` when `keycloak_microsoft_client_id` is set; `github.com` and `api.github.com` when `keycloak_gh_client_id` is set; plus `squid_extra_allowed_domains` |
| 3129 (`squid_acme_port`) | cert-manager | The Let's Encrypt ACME hosts and your acme-dns host, when `tls_mode: cert_manager` |
| 3131 (`squid_llm_port`) | Notebooks, Open WebUI | `squid_llm_domains` |
| 3132 (`squid_forgejo_port`) | Forgejo, for repository imports and pull mirrors | `squid_forgejo_domains` |

Squid opens a port only when its allowlist has domains.

**Keycloak integration:**

When `air_gapped: true` and an external IdP is configured, the Keycloak Ansible role automatically configures Keycloak's `spi-connections-http-client-default-proxy-mappings` SPI to route IdP traffic through Squid. No manual configuration is needed.

**Model gateways and extra domains:**

List the model gateways that notebooks and Open WebUI call, such as a coding-agent gateway or an external OpenAI-compatible API, in `squid_llm_domains` in your staging inventory vars, along with the token endpoint of any gateway that needs one, such as `login.microsoftonline.com` for a gateway that takes Microsoft Entra ID tokens. `squid_extra_allowed_domains` adds domains to Keycloak's port only:

```yaml
staging:
  vars:
    squid_llm_domains:
      - aiapi.wustl.edu
```

A model gateway listed in `squid_extra_allowed_domains` before Squid had separate ports must move to `squid_llm_domains`; `make install-staging` warns when `squid_extra_allowed_domains` is set and `squid_llm_domains` isn't.

**Forgejo repository imports and pull mirrors:**

Forgejo imports and mirrors repositories from GitHub only, and never pushes to it. To allow them on an air-gapped site, list GitHub's domains for Forgejo's port, then set the Forgejo chart's `importProxy.url` to that port and `networkPolicy.importProxyCIDRs` to the staging node's addresses:

```yaml
staging:
  vars:
    squid_forgejo_domains:
      - .github.com
      - .githubusercontent.com
```

A leading dot allows the domain and its subdomains. With the list empty, the port stays closed, and imports and mirror syncs fail.

**Allowed clients:**

Squid serves only the production cluster's nodes; pods reach Squid from their node's IP. `make install-staging` finds each `k3s_cluster` node's address by running `ip route get` on it towards the staging node, so the cluster's machines must be reachable over SSH, though k3s needn't be installed yet. If a node can't be reached, the deploy stops and names it. After adding a node or changing a node's IP, rerun `make install-staging`; until then Squid refuses that node, and its log shows `TCP_DENIED` from the node's new address.

Where the staging node sees a different address, for example behind NAT, list the addresses yourself. Squid can't match hostnames here:

```yaml
staging:
  vars:
    squid_client_cidrs:
      - 10.27.107.11/32
      - 10.27.107.12/32
```

**Network requirements:**

Production cluster nodes must be able to reach the staging node on each port Squid opens (TCP): 3128, plus 3129 when cert-manager uses ACME, 3131 when `squid_llm_domains` is set and 3132 when `squid_forgejo_domains` is set. Add these to the network connectivity requirements alongside the existing Harbor registry access.

(staging-guard)=
### Staging Guard

Every pod reaches Squid from its node's address, so Squid can't tell pods apart. NetworkPolicies decide which pods reach the staging node at all: each namespace the deploy creates gets a `staging-guard` policy that allows egress anywhere but the staging node, and each client gets its own ports on it back:

| Pods | Staging node port |
|------|-------------------|
| Keycloak server, when an external IdP is set | Squid's IdP port (3128) |
| cert-manager controller | Squid's ACME port (3129) |
| Open WebUI, and its bootstrap Job and token-refresh CronJob | Squid's LLM port (3131) |
| Notebooks | Squid's LLM port; Nexus (443), when `package_proxy_mode: nexus` |
| XNAT, when plugins download from Nexus | Nexus (443) |
| Grafana | Harbor (443), for its plugins |

Squid keeps a port closed when its allowlist is empty. Image pulls are made by the nodes, not pods, so they need no port.

NetworkPolicies add up, so in a namespace whose own policies limit egress more tightly, the guard would widen them to everywhere but the staging node. A Pluggable App whose chart limits egress for every pod in its namespace, as Forgejo's and its runners' do, sets `own_egress_policy: true` in its `pluggable_apps` entry, and its namespace gets no guard. Its chart then decides which staging ports its pods reach, such as Squid's Forgejo port.

**Staging node addresses:** the guard has to block every address pods could reach the staging node at, not just the one its names resolve to. The deploy blocks, and prints:

- every IPv4 address the staging node's names resolve to on the first server node, which uses the same DNS as pods: the Squid host, `harbor.<staging host>` and `nexus.<staging host>`;
- the staging node's own addresses, read from it over SSH, such as a VPN's (Tailscale) that no name resolves to. Its Kubernetes pod and service networks (`staging_guard_ignore_cidrs`) are left out;
- `staging_guard_addresses`, for any route the staging node can't report, such as a NAT address:

```yaml
k3s_cluster:
  vars:
    staging_guard_addresses:
      - 203.0.113.10
```

Rerun the deploy after any of these change. A reverse proxy that forwards the staging node's Harbor or Nexus names (e.g. a site-wide HTTPS proxy) is another route, but its address serves other sites too, so don't block it here: make the proxy refuse the cluster's addresses, or stop it forwarding those names. To check a site, try each address from a pod in a guarded namespace; none should answer.

**Pods with their own egress policy:** policies combine as a union, so the guard would widen a pod whose own egress policy is tighter. Such pods carry the label `scout.xnat.org/own-egress-policy` to leave the guard, and their own rules leave out the staging node: notebooks and the XNAT role reconciler do. JupyterHub's hub and proxy allow every address by default, so their rules leave out the staging node too. In any other namespace, such as a Pluggable App's, the guard selects every pod and ignores the label; Scout's own namespaces are listed in `scout_namespaces`.

**Notebook egress:** with the guard, notebooks reach the staging node's ports from their own rule, so `jupyter_egress_allow_cidr` is needed only for other private hosts, and opens them on every port. It never opens the staging node: a CIDR that covers it leaves it out.

**Namespaces the deploy didn't create** have no guard. The Grafana alert *Namespace Without Staging Guard* fires for any namespace with running pods and no `staging-guard` policy, for example one created by hand or by an operator. Pods using the host's network aren't subject to NetworkPolicies and reach the staging node as their node.

A Pluggable App whose chart includes its own broad egress policy (for example to `0.0.0.0/0`) widens its pods past the guard, since policies combine as a union.

### K3s Artifact Distribution

In air-gapped mode, k3s installation artifacts are handled differently:

1. **Download phase** (on Ansible control node):
   - K3s binary downloaded from GitHub releases
   - Install script downloaded from `get.k3s.io`
   - SELinux RPMs downloaded via Kubernetes Job on staging cluster

2. **Distribution phase:**
   - Artifacts copied from control node to production nodes via SSH
   - Install script run with `INSTALL_K3S_SKIP_DOWNLOAD=true`
   - SELinux packages installed via `dnf`

### SELinux Package Download

SELinux packages are downloaded using a unique Kubernetes Job approach:

1. Ansible creates a Job on the staging cluster
2. Job runs a Rocky Linux 9 init container that:
   - Configures Rancher k3s yum repository
   - Downloads `k3s-selinux` and `container-selinux` with all dependencies
   - Saves RPMs to a shared volume
3. Main container keeps the pod running
4. Ansible extracts RPMs using `kubectl cp` from the pod
5. RPMs are fetched to control node and distributed to production nodes

This approach ensures correct package versions for Rocky Linux 9 without requiring yum repositories on air-gapped nodes.

## Limitations

### Version Upgrades

When upgrading k3s or other components:
1. Test the upgrade in your staging environment first
2. Use `-e` flag to override versions temporarily (see {ref}`testing-upgrades`)
3. Update `group_vars/all/versions.yaml` after validating the upgrade
4. Deploy to production

### Network Isolation

Air-gapped mode prevents production nodes from accessing the internet, but:
- Production nodes still need access to staging Harbor, and pods reach the staging node only as described in {ref}`staging-guard`
- Ansible control node needs access to K8s APIs
- This is not a completely isolated environment (no external network access)

### Operating System Support

Air-gapped installations only support **Rocky Linux 9** for production nodes due to SELinux package requirements. The staging node can run other distributions, but Rocky Linux 9 is recommended for consistency.

## Additional Information

- [Verifying Releases](verifying-releases.md) - checking cosign signatures on relocated artifacts offline
- [Creating the Ansible Inventory File](inventory.md)
- [K3s Air-Gapped Installation Docs](https://docs.k3s.io/installation/airgap)
- [Harbor Documentation](https://goharbor.io/docs/latest/)
- [Jump Node Architecture ADR](https://github.com/washu-tag/scout/blob/main/docs/internal/adr/0007-jump-node-architecture-adr.md) - Security rationale for separating staging and jump nodes
