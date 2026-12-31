# Creating the Ansible Inventory File

This guide walks you through creating the `inventory.yaml` file required for deploying Scout using Ansible. The inventory file defines your infrastructure, including server nodes, configuration variables, and secrets needed for deployment.

## Overview

The `inventory.yaml` file is an Ansible inventory that tells Scout where to deploy services and how to configure them. It contains:

- **Host definitions**: Server, worker, and GPU nodes that form your K3s cluster
- **Connection parameters**: SSH credentials and authentication methods
- **Storage paths**: Directory locations for persistent data
- **Resource allocations**: CPU, memory, and storage sizes for services
- **Secrets**: Encrypted passwords, tokens, and credentials
- **Service configuration**: Component-specific settings and overrides

## Quick Start

1. Copy the example inventory file:
   ```bash
   cd ansible
   cp inventory.example.yaml inventory.yaml
   ```

2. Edit `inventory.yaml` to customize for your environment

3. Encrypt secrets using Ansible Vault (see {ref}`Configuring Secrets <configuring-secrets>`)

4. Deploy Scout:
   ```bash
   make all
   ```

## Infrastructure Requirements

### Minimum Setup

For testing or small deployments:
- 1 server node (control plane + worker)
- 16 CPU cores
- 64GB RAM
- 500GB storage

### Recommended Setup

For production deployments:
- 1 server node (control plane)
- 2+ worker nodes
- GPU node(s) for AI/ML workloads (optional)
- Dedicated staging node for air-gapped deployments (optional)

### Storage Recommendations

Default storage allocations (can be customized in `inventory.yaml`):
- MinIO: 750Gi (data lake storage)
- Cassandra: 300Gi (Temporal persistence)
- Elasticsearch: 100Gi (Temporal visibility)
- PostgreSQL: 100Gi (application databases)
- Prometheus: 100Gi (metrics)
- Loki: 100Gi (logs)
- Jupyter: 250Gi (user notebooks)
- Ollama: 200Gi (AI models)
- Open WebUI: 100Gi (chat interface data)

The optional Data Generator service uses **host paths** (e.g., BeeGFS, NFS) rather than Kubernetes PVs — see {ref}`Data Generator <data-generator-config>` for setup.

## Inventory Structure

The inventory file is organized into host groups and variables. Here's the basic structure:

```yaml
all:
  vars:
    # Global variables (SSH, authentication)

staging:
  hosts:
    # Staging node for air-gapped deployments

server:
  hosts:
    # Control plane node(s)

workers:
  hosts:
    # Worker nodes

gpu_workers:
  hosts:
    # GPU-enabled worker nodes

agents:
  children:
    workers:
    gpu_workers:

minio_hosts:
  children:
    # Nodes where MinIO will run

k3s_cluster:
  children:
    server:
    agents:
  vars:
    # Cluster-wide configuration
```

## Host Groups

### Global Settings (`all`)

Define SSH connection and privilege escalation settings that apply to all hosts:

```yaml
all:
  vars:
    ansible_user: 'your-ssh-username'
    ansible_become: true
    ansible_become_method: sudo
    ansible_become_user: root
    ansible_become_password: !vault |
          $ANSIBLE_VAULT;1.1;AES256
          ...encrypted password...
```

**Key variables:**
- `ansible_user`: SSH username for connecting to nodes
- `ansible_become`: Enable privilege escalation. Note: This should _not_ be set to `true` when running air-gapped installs as a non-privileged user on a remote host.
- `ansible_become_method`: How to escalate privileges (typically `sudo`)
- `ansible_become_password`: Encrypted sudo password

A few feature variables must also live at the `all` level (not under a cluster group) because the **staging** node evaluates them and does not inherit `k3s_cluster` vars:

- `enable_xnat`: toggles the optional XNAT service. The staging Nexus role gates the XNAT plugin Maven proxies on it.
- `xnat_plugins`: extra XNAT plugins, additive over the required openid plugin. The staging Nexus role derives one Maven proxy per distinct coordinate `repo_url` from this list, so air-gapped deploys can resolve the plugin artifacts. Because of this, **after changing `xnat_plugins` you must re-run `make install-staging`** (to rebuild the Nexus proxies) before re-running the XNAT deploy. The XNAT deploy includes an air-gapped preflight that fails with guidance if a plugin's repo isn't reachable through the Nexus group. Plugin repos are release-only by default; set `snapshots: true` on a plugin's `source` to opt that repo into `-SNAPSHOT` resolution (enables snapshots in `settings.xml` and makes the repo's Nexus proxy `versionPolicy: MIXED`). Maven Central is release-only and not configurable here (it never hosts snapshots).

See [Ansible connection parameters](https://docs.ansible.com/ansible/latest/inventory_guide/intro_inventory.html#connecting-to-hosts-behavioral-inventory-parameters) for additional options.

### Server Group

The control plane node(s) for your K3s cluster:

```yaml
server:
  hosts:
    leader.example.edu:
      ansible_connection: local  # If running on this node
      ansible_host: leader       # SSH hostname
      ansible_python_interpreter: /usr/bin/python3
      k3s_control_node: true
      external_url: scout.example.edu  # External access URL
```

**Per-host variables:**
- `ansible_connection`: Use `local` if running Ansible on this node, omit for SSH
- `ansible_host`: Hostname for SSH connection (optional if FQDN works)
- `ansible_python_interpreter`: Path to Python interpreter on remote host
- `k3s_control_node`: Set to `true` for control plane nodes
- `external_url`: Public URL for accessing Scout services (optional, defaults to FQDN)

### Workers Group

Worker nodes that run Scout workloads:

```yaml
workers:
  hosts:
    worker-1.example.edu:
      ansible_host: worker-1
      ansible_python_interpreter: /usr/bin/python3
    worker-2.example.edu:
      ansible_host: worker-2
      ansible_python_interpreter: /usr/bin/python3
```

### GPU Workers Group

Worker nodes with NVIDIA GPUs for accelerated workloads:

```yaml
gpu_workers:
  hosts:
    gpu-1.example.edu:
      ansible_host: gpu-1
      ansible_python_interpreter: /usr/bin/python3
```

The NVIDIA GPU Operator will be automatically deployed on these nodes.

By default, every host in `gpu_workers` is tainted with `nvidia.com/gpu=present:NoSchedule` so the node stays reserved for workloads that need it (Ollama, Jupyter singleuser) and cluster-wide storage that spans every node by design (MinIO). Set `enable_gpu_node_taint: false` in `k3s_cluster.vars` to disable — useful for small or dev clusters where the GPU node's spare capacity should be available to general workloads.

### MinIO Hosts Group

Nodes where MinIO object storage will run. MinIO requires direct disk access:

```yaml
minio_hosts:
  children:
    server:
    workers:
```

**Important:** If `minio_hosts` contains more than one node, you must set `minio_volumes_per_server` to 2 or greater in the `k3s_cluster` vars section, or MinIO will fail to start.

### Staging Group

For air-gapped deployments, define a staging node with internet access (Ansible automatically deploys K3s, Harbor, and Nexus on this node):

```yaml
staging:
  hosts:
    staging.example.edu:
      ansible_host: staging
      ansible_python_interpreter: /usr/bin/python3
  vars:
    staging_k3s_token: !vault |
          $ANSIBLE_VAULT;1.1;AES256
          ...encrypted token...
    harbor_admin_password: !vault |
          $ANSIBLE_VAULT;1.1;AES256
          ...encrypted password...
    harbor_storage_size: 100Gi
    nexus_root_password: !vault |
          $ANSIBLE_VAULT;1.1;AES256
          ...encrypted password...
    # Accept the Sonatype Nexus CE EULA (https://links.sonatype.com/products/nxrm/ce-eula).
    # If false, you must manually log in to Nexus and accept the EULA during setup.
    accept_nexus_eula: true
```

See {ref}`Air-Gapped Deployment <air-gapped-deployment>` for details.

## Cluster Configuration (`k3s_cluster` vars)

The `k3s_cluster` vars section contains the bulk of your Scout configuration:

```yaml
k3s_cluster:
  children:
    server:
    agents:
  vars:
    # Storage configuration
    # Service secrets
    # Resource allocations
    # Component-specific settings
```

### Storage Configuration

#### Storage Sizes

Define persistent volume sizes for each service:

```yaml
postgres_storage_size: 100Gi
cassandra_storage_size: 300Gi
elasticsearch_storage_size: 100Gi
jupyter_hub_storage_size: 15Gi
jupyter_singleuser_storage_size: 250Gi
jupyter_singleuser_ephemeral_storage_limit: 10Gi
loki_storage_size: 100Gi
grafana_storage_size: 50Gi
minio_storage_size: 750Gi
ollama_storage_size: 200Gi
open_webui_storage_size: 100Gi
```

#### Storage Classes

Scout uses Kubernetes dynamic volume provisioning to automatically create persistent volumes for services. There are two configuration approaches:

1. **Default (recommended for most deployments):** All services use the cluster's default storage class
2. **Multi-disk on-premise:** Configure multiple storage classes mapped to different filesystem paths for I/O isolation

##### Default Configuration (Cloud and Single-Disk On-Premise)

For cloud deployments and single-disk on-premise servers, leave all storage class variables empty to use the cluster's default storage class:

```yaml
# All per-service storage class variables empty (use cluster default)
postgres_storage_class: ""
temporal_storage_class: ""
cassandra_storage_class: ""
elasticsearch_storage_class: ""
minio_storage_class: ""
jupyterhub_storage_class: ""
jupyter_singleuser_storage_class: ""
prometheus_storage_class: ""
loki_storage_class: ""
grafana_storage_class: ""
orthanc_storage_class: ""
dcm4chee_storage_class: ""
ollama_storage_class: ""
open_webui_storage_class: ""

# No custom storage classes defined
onprem_local_path_multidisk_storage_classes: []
```

**Platform-specific default storage classes:**

- **k3s** (local development, on-premise): `local-path` (Rancher local-path-provisioner, built-in)
- **AWS EKS**: cluster default (typically `gp3`, requires EBS CSI driver addon)
- **Google GKE**: `standard-rwo` (Google Persistent Disk, HDD) or `premium-rwo` (SSD)
- **Azure AKS**: `managed-csi` (Azure Managed Disks)

##### Multi-Disk Configuration (On-Premise I/O Isolation)

For k3s on-premise deployments with multiple physical disks, you can configure custom storage classes to isolate I/O-intensive workloads across different disks:

```yaml
# Define custom storage classes (k3s on-prem multi-disk only)
onprem_local_path_multidisk_storage_classes:
  - name: "local-database"
    path: "/mnt/disk1/k3s-storage"
  - name: "local-objectstorage"
    path: "/mnt/disk2/k3s-storage"
  - name: "local-monitoring"
    path: "/mnt/disk3/k3s-storage"

# Assign services to storage classes
# Database services
postgres_storage_class: "local-database"
cassandra_storage_class: "local-database"
elasticsearch_storage_class: "local-database"

# Object storage and data processing
minio_storage_class: "local-objectstorage"
jupyterhub_storage_class: "local-objectstorage"
jupyter_singleuser_storage_class: "local-objectstorage"

# Monitoring and logging
prometheus_storage_class: "local-monitoring"
loki_storage_class: "local-monitoring"
grafana_storage_class: "local-monitoring"

# AI/ML services
ollama_storage_class: "local-objectstorage"  # Large model files
open_webui_storage_class: "local-database"   # User data and chat history

# Other services
orthanc_storage_class: "local-database"
dcm4chee_storage_class: "local-database"
temporal_storage_class: ""  # Uses Cassandra for persistence
```

**When to use multiple storage classes:**
- k3s on-premise deployment with 2+ separate physical disks
- Observing I/O contention or high iowait times
- Performance-critical databases need isolation from bulk storage operations
- Different storage tiers (NVMe for databases, HDD for bulk storage)

**Note:** This feature is k3s-specific for on-premise multi-disk deployments only. Cloud deployments and single-disk k3s installations should leave `onprem_local_path_multidisk_storage_classes` empty to use cluster defaults.

**Note:** Dynamic provisioning automatically manages node affinity for local volumes and creates storage in provisioner-managed locations.
**Note:** `extractor_data_dir` is still used for the HL7 log input directory (not managed by Kubernetes persistent volumes).

(configuring-secrets)=
### Configuring Secrets

Scout uses [Ansible Vault](https://docs.ansible.com/ansible/latest/vault_guide/index.html) to encrypt sensitive values like passwords, tokens, and API keys.

#### 1. Create a Vault Password Script

Store your vault password securely using a password manager:

```bash
mkdir -p vault
cat > vault/pwd.sh <<'EOF'
#!/bin/bash
# Retrieve vault password from your password manager
# Example using Bitwarden:
if [ -z "$BW_SESSION" ]; then
  echo "Error: BW_SESSION is not set. Please log in to Bitwarden first." >&2
  exit 1
fi
bw get password "AnsibleVault" 2>/dev/null
EOF
chmod 755 vault/pwd.sh
```

Add `vault/` to `.gitignore` to prevent committing secrets.

#### 2. Generate Encrypted Secrets

Generate and encrypt passwords using `ansible-vault encrypt_string`:

```bash
# Generate a random password
openssl rand -hex 32 | ansible-vault encrypt_string --vault-password-file vault/pwd.sh

# Encrypt an existing password from environment variable
echo $MY_PASSWORD | ansible-vault encrypt_string --vault-password-file vault/pwd.sh

# Encrypt with a label (recommended)
openssl rand -hex 32 | ansible-vault encrypt_string --vault-password-file vault/pwd.sh --name 'postgres_password'
```

#### 3. Add Encrypted Values to Inventory

Paste the encrypted output into your `inventory.yaml`:

```yaml
postgres_password: !vault |
      $ANSIBLE_VAULT;1.1;AES256
      66386439653966636331633265613234383830636161343532313361356438346533636630666364
      ...more encrypted data...
```

### Resource Allocations

Override default resource allocations for each service. All services have development-scale defaults defined in their role's `defaults/main.yaml`, but you can override them for your environment.

#### Partial Resource Overrides

Most services support **partial resource overrides**. You only need to specify the values you want to change; unspecified values will use the role defaults:

```yaml
# Override only limits (requests use defaults)
temporal_resources:
  limits:
    cpu: 4
    memory: 8Gi

# Override a single value
prometheus_resources:
  limits:
    memory: 4Gi
```

**Services supporting partial overrides:** temporal, postgres, minio, hive, prometheus, grafana, loki, superset, superset_statsd, jupyter_hub, hl7log_extractor, redis_operator, redis_cluster_node, orthanc, dcm4chee, ollama, open_webui, cassandra_system_logger, data_generator, xnat_postgres

**Services NOT supporting partial overrides** (use flattened variables instead): Trino coordinator/worker, Cassandra (main container), Elasticsearch, HL7 Transformer. These services use individual variables (e.g., `cassandra_max_heap`, `trino_worker_cpu_limit`) because JVM heap sizes drive memory calculations with different multipliers for requests vs limits. Note: Cassandra's system logger sidecar (Vector) does support partial overrides via `cassandra_system_logger_resources`.

#### PostgreSQL

```yaml
postgres_resources:
  requests:
    cpu: 4
    memory: 64Gi
  limits:
    cpu: 6
    memory: 96Gi

postgres_parameters:
  max_connections: '120'
  shared_buffers: '16GB'
  effective_cache_size: '48GB'
  maintenance_work_mem: '2GB'
  work_mem: '2GB'
```

#### Cassandra (JVM-based)

```yaml
cassandra_init_heap: 6G
cassandra_max_heap: 12G
cassandra_cpu_request: 2
cassandra_cpu_limit: 4
# System logger sidecar (Vector) - supports partial overrides
cassandra_system_logger_resources:
  limits:
    memory: 512Mi
```

Memory is computed automatically from heap size (requests = 1x heap, limits = 2x heap). The system logger sidecar (Vector) uses the standard partial override pattern with `cassandra_system_logger_resources` (defaults: 100m/128Mi requests, 500m/256Mi limits).

#### Elasticsearch (JVM-based)

```yaml
elasticsearch_max_heap: 3G
elasticsearch_cpu_request: 1
elasticsearch_cpu_limit: 3
```

Memory is computed automatically from heap size (requests = 2x heap, limits = 4x heap to allow burst).

#### Trino (JVM-based)

```yaml
trino_worker_count: 2  # Number of worker replicas
trino_worker_max_heap: 8G
trino_coordinator_max_heap: 4G
trino_worker_cpu_request: 2
trino_worker_cpu_limit: 6
trino_coordinator_cpu_request: 1
trino_coordinator_cpu_limit: 3
# Optional: Override query memory allocation (default 0.3 = 30% of heap)
# trino_per_node_query_memory_fraction: 0.3
# Optional: Longest query text Trino accepts, in characters (default 3,000,000)
# trino_query_max_length: 3000000
```

Memory is computed automatically from heap size (requests = 1x heap, limits = 2x heap).

**Query Memory Limits:**
- `query.max-memory-per-node` is set to `heap_size × trino_per_node_query_memory_fraction` (default 30%)
- `query.max-memory` (cluster-wide) is calculated as `worker_count × worker_heap × trino_per_node_query_memory_fraction`
- These limits scale automatically with worker count and heap size changes
- Only override `trino_per_node_query_memory_fraction` if you understand [Trino's memory management](https://trino.io/docs/current/admin/properties-resource-management.html)

**Query Length Limit:**
- `trino_query_max_length` sets Trino's `query.max-length`, the longest query text it accepts, in characters. Longer queries fail with `QUERY_TEXT_TOO_LARGE`.
- The default, 3,000,000 characters, leaves room for queries listing many IDs: about 200,000 accession numbers. Trino's own default is 1,000,000.
- The coordinator keeps each finished query for at least 15 minutes, and a long query holds roughly 28 times its length in coordinator heap: about 85 MB at 3,000,000 characters, or about 280 MB at 10,000,000. The default 1 GB coordinator heap has room for several queries at the default limit. **Raise `trino_coordinator_max_heap` before raising this limit**: with a 1 GB heap, a second 10,000,000-character query runs the coordinator out of memory, which restarts Trino and fails every running query. A 3 GB heap handled six such queries in a row.
- Very long `IN` lists also take longer to plan, and planning runs on the coordinator.
- GitOps sites set it as `trino_query_max_length` in `cluster-vars`; it defaults to 3,000,000 when unset.

#### MinIO

```yaml
minio_resources:
  requests:
    cpu: 2
    memory: 8Gi
  limits:
    cpu: 4
    memory: 8Gi
```

#### Loki

```yaml
loki_resources:
  requests:
    cpu: 250m
    memory: 1Gi
  limits:
    cpu: 2
    memory: 4Gi

# Memcached cache configuration (optional - has dev-friendly defaults)
# Loki uses memcached for two caching layers:
# - chunksCache: Caches log chunks to reduce S3 fetches
# - resultsCache: Caches query results for repeated queries
# Values are in MB. Pod memory is computed as allocatedMemory * 1.2
# Role defaults: 512MB chunks, 256MB results (adequate for most deployments)
# Uncomment to override for large-scale production:
# loki_chunks_cache_allocated_memory: 1024  # MB
# loki_results_cache_allocated_memory: 512  # MB
```

#### JupyterHub

```yaml
# JupyterHub profiles for user-selectable resource configurations
# Default provides "CPU Only" profile with Small/Medium/Large options
# See ansible/README.md "Customizing JupyterHub Profiles" for details

# Example: Add GPU profile alongside default CPU profile
jupyter_profiles:
  - "{{ jupyter_cpu_profile }}"  # Include default CPU profile
  - display_name: "GPU"
    slug: "gpu"
    description: "GPU environment for ML/AI workloads"
    profile_options:
      resource_allocation:
        display_name: "Resource Size"
        choices:
          medium:
            display_name: "Medium (8 CPU, 32Gi RAM, 1 GPU)"
            default: true
            kubespawner_override:
              cpu_guarantee: 4
              cpu_limit: 8
              mem_guarantee: '16G'
              mem_limit: '32G'
              extra_resource_guarantees:
                nvidia.com/gpu: '1'
              extra_resource_limits:
                nvidia.com/gpu: '1'
          large:
            display_name: "Large (16 CPU, 64Gi RAM, 1 GPU)"
            kubespawner_override:
              cpu_guarantee: 8
              cpu_limit: 16
              mem_guarantee: '32G'
              mem_limit: '64G'
              extra_resource_guarantees:
                nvidia.com/gpu: '1'
              extra_resource_limits:
                nvidia.com/gpu: '1'

# Hub resources
jupyter_hub_resources:
  requests:
    cpu: 500m
    memory: 1G
  limits:
    cpu: 2
    memory: 2G

# Optional site-wide env for notebook pods, e.g. an LLM gateway for coding agents.
# A key here replaces Scout's own value for that variable, such as HF_HOME. Its
# ANTHROPIC_* keys, other than credentials, are also written to Claude Code's managed
# settings, so users cannot override them. See ansible/README.md "VS Code and Coding
# Agents" for air-gapped requirements.
jupyter_singleuser_environment:
  ANTHROPIC_BASE_URL: 'https://llm-gateway.example.org/anthropic'
  ANTHROPIC_DEFAULT_OPUS_MODEL: 'claude-opus-5-5-direct'
  ANTHROPIC_DEFAULT_SONNET_MODEL: 'claude-sonnet-5-direct'
  ANTHROPIC_DEFAULT_HAIKU_MODEL: 'claude-haiku-4-5-direct'
  # Other Claude Code settings that are env vars belong here too, not in a starter file.
  CLAUDE_CODE_AUTO_CONNECT_IDE: 'true'

# Optional Claude Code model allowlist, written to the managed settings as
# availableModels, which users cannot override. Entries match by prefix. This limits
# Claude Code only; restrict models on the gateway to cover every client.
jupyter_claude_available_models:
  - claude-opus-5-5-direct
  - claude-sonnet-5-direct
  - claude-haiku-4-5-direct

# Optional Codex requirements, mounted at /etc/codex/requirements.toml, which users
# cannot override. Pin the gateway provider here rather than in a starter config.toml,
# so a changed URL reaches every user. Users' keys are exported into env_key's variable.
# Scout adds its own additional_developer_instructions, so leave that key out.
jupyter_codex_requirements: |
  model_provider = "gateway"

  [model_providers.gateway]
  name = "LLM gateway"
  base_url = "https://llm-gateway.example.org/v1"
  env_key = "LLM_GATEWAY_KEY"
  wire_api = "responses"

# Optional VS Code chat models, in chatLanguageModels.json's format. Whenever VS Code
# starts, the Scout extension merges them into each user's file, replacing providers of
# the same name and keeping the user's own, and puts the user's key in place of
# REPLACE_WITH_YOUR_GATEWAY_KEY. Changes here reach every user.
jupyter_vscode_chat_models:
  - name: 'LLM gateway'
    vendor: customendpoint
    apiKey: 'REPLACE_WITH_YOUR_GATEWAY_KEY'
    apiType: responses
    models:
      - id: gpt-5.4-mini
        name: 'GPT-5.4 mini (gateway)'
        url: https://llm-gateway.example.org/v1/responses
        apiType: responses
        toolCalling: true
        requestHeaders:
          x-api-key: 'REPLACE_WITH_YOUR_GATEWAY_KEY'

# Optional starter files for each user's home directory, keyed by path relative to home.
# Each is copied in at pod start only when the user has no file at that path, so users
# own it after that: changes here reach new users only. Dicts and lists are written as
# JSON, strings as-is. Use them for per-user values such as key placeholders, which users
# replace with their own keys. Put shared values such as gateway URLs in
# jupyter_singleuser_environment, jupyter_codex_requirements and
# jupyter_vscode_chat_models instead.
jupyter_user_starter_files:
  .claude/settings.json:
    env:
      ANTHROPIC_AUTH_TOKEN: 'REPLACE_WITH_YOUR_GATEWAY_KEY'
  .codex/auth.json:
    OPENAI_API_KEY: 'REPLACE_WITH_YOUR_GATEWAY_KEY'
  .codex/config.toml: |
    model = "gpt-5.4-mini"

# Starter VS Code keybindings. The default unbinds the terminal's paste command so the
# browser's own paste reaches the terminal, which works in every browser. Like other
# starter files, it is copied only for users without a keybindings.json. To ship no
# file:
# jupyter_vscode_keybindings: []
```

#### Other Services

```yaml
prometheus_resources:
  requests:
    cpu: 2
    memory: 8Gi
  limits:
    cpu: 4
    memory: 8Gi

loki_resources:
  requests:
    cpu: 2
    memory: 8Gi
  limits:
    cpu: 4
    memory: 8Gi

grafana_resources:
  requests:
    cpu: 1
    memory: 2Gi
  limits:
    cpu: 2
    memory: 4Gi

temporal_resources:
  requests:
    cpu: 1
    memory: 4Gi
  limits:
    cpu: 2
    memory: 8Gi

superset_resources:
  requests:
    cpu: 1
    memory: 4Gi
  limits:
    cpu: 2
    memory: 8Gi

hive_resources:
  requests:
    cpu: 1
    memory: 4Gi
  limits:
    cpu: 2
    memory: 4Gi

ollama_resources:
  requests:
    cpu: 4
    memory: 32Gi
  limits:
    cpu: 16
    memory: 64Gi

open_webui_resources:
  requests:
    cpu: 1
    memory: 2Gi
  limits:
    cpu: 4
    memory: 4Gi

data_generator_resources:
  requests:
    cpu: 1
    memory: 4Gi
  limits:
    memory: 16Gi
```

### Service-Specific Configuration

#### K3s

```yaml
# Cluster join token for servers and agents to authenticate (required, no default)
k3s_token: !vault |
      $ANSIBLE_VAULT;1.1;AES256
      ...encrypted...

# K3s version to install (leave unset to auto-detect latest stable)
k3s_version: v1.30.0+k3s1

# Additional arguments for k3s server (e.g., for containers)
k3s_extra_args: '--snapshotter=native'

# K3s data directory (default: /var/lib/rancher/k3s/storage)
base_dir: /var/lib/rancher/k3s/storage

# Linux group for kubectl access (default: root)
kubeconfig_group: docker
```

##### CoreDNS Customization

Scout can customize CoreDNS behavior by managing a `coredns-custom` ConfigMap in `kube-system`. This is primarily needed in air-gapped deployments where CoreDNS forwards unknown domains to `/etc/resolv.conf`, which may point to an upstream resolver (e.g., Tailscale MagicDNS) that gets overwhelmed with failing requests. It can also be used in non-air-gapped environments for DNS overrides.

The configuration uses a three-layer model:

**Layer 1 (automatic):** When `air_gapped: true`, CoreDNS automatically gets a deny-all NXDOMAIN default plus server blocks for `cluster.local` and reverse DNS, ensuring internal Kubernetes DNS resolution continues to work while blocking external lookups.

**Layer 2 (structured variable):** Use `coredns_forward_map` to forward domains to specific DNS destinations. Each entry creates a CoreDNS server block:

```yaml
# Map forwarding destinations to domain lists
coredns_forward_map:
  /etc/resolv.conf:
    - wustl.edu
    - wusm.wustl.edu
  100.100.100.100:
    - ts.net
```

:::{deprecated} coredns_forward_domains
`coredns_forward_domains` (list) is deprecated. It is automatically converted to forward all listed domains to `/etc/resolv.conf`. Setting both `coredns_forward_domains` and `coredns_forward_map` is an error.
:::

**Layer 3 (escape hatch):** Use `coredns_extra_server_blocks` for arbitrary CoreDNS server blocks. This works with or without air-gapped mode. Keys are descriptive names; the `.server` suffix is auto-appended to form the ConfigMap data key.

```yaml
coredns_extra_server_blocks:
  scout-override: !unsafe |
    app.example.com:53 {
      template IN A app.example.com {
        answer "{{ .Name }} 60 IN A 198.51.100.10"
      }
    }
```

:::{note}
Values containing Go template syntax (e.g., `{{ .Name }}`) must use the `!unsafe` YAML tag to prevent Ansible from interpreting them as Jinja2 expressions.
:::

**ConfigMap key naming:** Keys ending in `.server` are loaded as additional CoreDNS server blocks. Keys ending in `.override` are loaded into the default server block. The air-gapped layer uses both (`airgap.override` and `airgap.server`), while domain lists and extra blocks use `.server` keys.

#### Traefik Ingress

```yaml
tls_cert_path: '/path/to/cert.pem'  # Optional TLS certificate
tls_key_path: '/path/to/key.pem'    # Optional TLS key
```

#### MinIO

```yaml
minio_volumes_per_server: 2  # Must be >= 2 if minio_hosts has > 1 node
```

(valkey-config)=
#### Valkey

Scout runs two Valkey instances. The shared one holds data that must not be
lost under memory pressure (oauth2-proxy sessions, Superset's Celery queue, Open
WebUI); it persists to disk and never evicts. The cache instance, `valkey-cache`,
holds only evictable query results (Report Viewer's cache and Superset's query
caches); it never writes to disk and evicts least-recently-used entries once
full. Each needs its passwords, the cache one per ACL user:

```yaml
valkey_password: $(openssl rand -hex 32 | ansible-vault encrypt_string --vault-password-file vault/pwd.sh)
valkey_cache_password: $(openssl rand -hex 32 | ansible-vault encrypt_string --vault-password-file vault/pwd.sh)
valkey_cache_report_viewer_password: $(openssl rand -hex 32 | ansible-vault encrypt_string --vault-password-file vault/pwd.sh)
valkey_cache_superset_password: $(openssl rand -hex 32 | ansible-vault encrypt_string --vault-password-file vault/pwd.sh)
```

Size the cache instance with `valkey_cache_memory_mib` (default 2048). It sets the
pod's memory request and limit, so the node reserves what the cache can grow to,
and Valkey's `maxmemory` is three quarters of it:

```yaml
valkey_cache_memory_mib: 4096
```

Three Grafana alerts watch them:
- the shared instance above 75% of its memory limit (`valkey-high-memory-usage-alert.json.j2`);
- the cache instance evicting constantly, a sign it is too small (`valkey-cache-evictions-alert.json.j2`);
- the cache pod above 90% of its memory limit (`valkey-cache-memory-alert.json.j2`).

#### Grafana Alerting

Configure alert notifications via Slack or email:

```
grafana_alert_contact_point: slack  # or 'email'

# Slack configuration:
slack_token: !vault |...
slack_channel_id: !vault |...

# Email configuration:
grafana_smtp_host: 'smtp.example.com:587'
grafana_smtp_user: !vault |...
grafana_smtp_password: !vault |...
grafana_smtp_from_address: 'scout@example.com'
grafana_smtp_from_name: 'Scout Alerts'
grafana_smtp_skip_verify: false
grafana_email_recipients: ['admin@example.com']
```

#### Documentation Links

Services that link to the Scout documentation (Launchpad, the sign-in error
page, the JupyterHub spawn page, and the quickstart notebooks) default to the
latest published docs. Pin them to the docs for your deployed release so users
aren't shown features they don't have yet:

```yaml
# Base URL for documentation links (no trailing slash)
scout_docs_url: https://washu-scout.readthedocs.io/en/v4.0.0
```

#### Site Name, Platform Name and Launchpad Credit

Users see the site's name, `scout_env`, in the launchpad, on the sign-in, Terms of Use
and sign-in error pages, in account and alert emails, and in report-viewer. The
launchpad's home page shows the platform's name, `product_name`, beside it. A site
without a name shows the platform's name, XNAT unless `product_name` renames it.
Renaming either doesn't ask users to accept the Terms of Use again.

Both names may hold only ASCII letters, digits, spaces and `. , - ( )`, must start
with a letter or digit, and may be at most 64 characters; the deploy stops on any
other name. Leading and trailing spaces are dropped, and an empty `product_name` is
XNAT.

The launchpad's home page credits Washington University in St. Louis in its footer.
`launchpad_show_developer_credit: false` hides the credit; `deployer_name` still
shows as "Deployed by".

```yaml
# The site's name (default: the platform's name)
scout_env: Example Imaging Center
# The platform's name (default: XNAT)
product_name: Example Imaging
# Show "Developed at Washington University in St. Louis" on the launchpad's home
# page (default: true)
launchpad_show_developer_credit: false
```

Run `make install-auth`, `make install-launchpad`, `make install-report-viewer` and
`make install-monitor` to apply a new name, and `make install-launchpad` for the credit.

#### Superset Dashboards

Scout ships its Superset dashboards via a separate Helm chart
(`helm/scout-dashboards/`). The Scout main dashboard is always installed;
two additional dashboards are opt-in per inventory.

```yaml
# Built-in dashboard bundles to install. The Scout core dashboard always
# ships. Add bundle names to install more.
#   core      - Scout main dashboard (default)
#   quality   - Quality & TAT dashboard
scout_dashboard_bundles:
  - core
  - quality
```

Removing a bundle stops **new** installs from receiving its assets, but
**does not** delete already-imported assets from existing Superset
installations (the import Job is one-way; drop unwanted assets via the
Superset UI). For site-specific dashboards see the README in
`helm/scout-dashboards/`.

#### Report Viewer

Report-viewer requires two secrets with no default — the deploy fails without either:
its database password, and its cache Valkey password (see {ref}`Valkey <valkey-config>`):

```yaml
report_viewer_db_password: $(openssl rand -hex 32 | ansible-vault encrypt_string --vault-password-file vault/pwd.sh)
valkey_cache_report_viewer_password: $(openssl rand -hex 32 | ansible-vault encrypt_string --vault-password-file vault/pwd.sh)
```

It also caches each user's search cohorts, charts and accession lists in the cache
Valkey, as that instance's `report-viewer` user (`valkey_cache_report_viewer_password`,
see {ref}`Valkey <valkey-config>`), so reopening a search or clicking one of its action buttons
skips the Trino query. A change to the user's permissions or the access policy makes
older entries unreachable as soon as OPA has the change, and a write to any Delta table
the query reads does within about a minute; otherwise an entry is served for up to
`report_viewer_cache_ttl_seconds`. Set it to `0` to turn caching off:

```yaml
report_viewer_cache_ttl_seconds: 14400  # 4 hours (default); 0 disables the cache
```

The search-detail toolbar (Explain Search, Download CSV, and any site-added buttons) is
also configured from inventory: gate a built-in to a Keycloak client role or disable it,
and add custom buttons of your own.

```yaml
report_viewer_explain_search:
  requiredRole: report-viewer-admin
report_viewer_download_csv:
  enabled: false
report_viewer_custom_actions:
  - id: pacs-viewer
    title: Open in PACS
    url: https://pacs.example.org/
    requiredRole: report-viewer-admin
```

A separately installed app can also publish its own button, which report-viewer
discovers at runtime. `report_viewer_action_discovery` controls that, for example to
limit it to certain namespaces:

```yaml
report_viewer_action_discovery:
  namespace: my-app,other-app
```

See [Add or Gate a Report-Viewer Search Action](../customize/report-viewer-actions.md)
for the full field reference, including the `backend-call` action type and its
two-secret auth scheme. This feature — and report-viewer's browser-facing UI in
general — only works in on-prem mode when deployed through Ansible, because the role
ships no aws-mode Ingress (ADR 0035). The GitOps config artifact ships one.

(launchpad-sections)=

#### Launchpad Sections

The launchpad defines four sections itself: `core` (Clinical), `imaging` (Research),
`admin` (Admin Tools) and `more` (More). `launchpad_groups` changes any of their
[group fields](../customize/launchpad-chips.md#groups-defining-a-section), keyed by
group id. What you set merges over the defaults one field at a time, and `null` removes
a field. For example, to show `core` as a full-width Core Services section with a link
to the documentation:

```yaml
launchpad_groups:
  core:
    title: Core Services
    description: Essential tools for data exploration and analysis
    maxColumns: null
    width: null
    railTitle: null
    footerLink:
      text: New to Scout? Check out our documentation
      url: '{{ scout_docs_url }}'
```

Then run `make install-launchpad`. `launchpad_imaging_group_title` and
`launchpad_imaging_group_description` still set the Research section's title and
description, and win over `launchpad_groups` when they aren't empty, unless
`launchpad_groups` sets `imaging: null`, which removes the section.

On a GitOps site, set the same map as `catalog.groups` in the `launchpad` HelmRelease's
values, with a JSON patch in the `launchpad` Flux Kustomization's `patches`. A
strategic merge patch drops the `null`s.

```yaml
patches:
  - target:
      kind: HelmRelease
      name: launchpad
    patch: |
      - op: add
        path: /spec/values/catalog/groups
        value:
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

(launchpad-app-logins)=

#### App Logins on a Shared Browser

Superset, JupyterHub, Grafana, Chat and the other apps each keep a login of their own in
the browser, beside the user's Scout sign-in. An app login can outlive the Scout sign-in,
so the next user of the same browser could open an app as the earlier user. The launchpad
therefore clears the app logins after its own sign-in when the user of the browser has
changed, before the new user can open an app, and before it opens a host that it has not
cleared for the user. A browser that the launchpad has not cleared before counts as a
change of user. A clear also empties what the apps stored in the browser, such as unsent
drafts and display settings. The launchpad does not clear before the sign-in, at Sign out,
or when the same user signs in again. Dashboards, notebooks and files on the server are
not touched.

A failed clear ends the Scout sign-in. The page then shows
`You are signed out. <site name> could not clear an earlier sign-in from <hosts>.` with a
button "Try again", or `You may still be signed in.` when Keycloak did not end the session. This
applies to the host of every tile and footer link, every listed JupyterHub, the notebook
hosts of the earlier and the new user, the hosts in `auth.clearHosts`, and the hosts that the
earlier user opened. When the launchpad could not tell what to clear, or could not clear
another host that the user opens for the first time, the sign-in stays, the app does not
open, and the page shows `<site name> couldn't prepare <app>. Try again.` with a button
"Retry".

A clear waits up to 20 seconds for a host, because Chrome needs several seconds to empty a
large cache. It needs Chrome or Edge 120, Firefox 126 or Safari 17, or a later version.

Clearing does not protect against:

- a person who changes the browser, for example with its developer tools;
- a Scout user who runs hostile code on a Scout host, such as their own notebook host,
  for example to set a cookie for another Scout host;
- an app page that the earlier user left open in a tab of its own;
- on aws, requests that do not pass the launchpad: for up to 5 minutes after the earlier
  user's Keycloak session ended, the load balancer still accepts that user's cookie.

Clearing is on by default, except on a GitOps site with `service_mode: aws`. The settings:

```yaml
# Turn clearing off:
# launchpad_clear_app_logins: false

# JupyterHubs whose logins the launchpad clears. The Ansible default is Scout's own
# JupyterHub; a site without JupyterHub sets [].
launchpad_jupyter_hubs:
  - host: 'jupyter.{{ server_hostname }}'
    # Each user's notebook server has its own host, <username>.jupyter.<server_hostname>.
    userHosts: true

# Login cookies that an app sets for a path other than /. Such a cookie is cleared only
# when it is listed; a cookie with the path / needs no entry. The default names Chat's
# refresh_token. A list here replaces the default
# (ansible/roles/launchpad/defaults/main.yaml), so copy its entry.
# launchpad_app_cookies:
#   - host: 'my-app.{{ server_hostname }}'
#     name: my_app_session
#     path: /api/session
```

Run `make install-launchpad` to apply a change of any setting in this section. A listed
JupyterHub must run with `cookie_host_prefix_enabled`, as Scout's own does: every login
cookie of the hub and of a notebook server then has the path `/`, which the launchpad can
clear. With `userHosts: true` it must also take `preferred_username` as its username and
keep JupyterHub's default `subdomain_hook`.

- **The clear route.** The launchpad clears an app's login through the path
  `/.scout/clear-login` on that app's host. `make install-launchpad` creates the clear
  route, a Traefik IngressRoute named `launchpad-clear-login`, which sends this one path to
  the launchpad. The clear route covers every host under `server_hostname`; the launchpad
  clears none of Keycloak's and OAuth2 Proxy's. To check a host, run
  `curl -X POST -H "Origin: https://<server_hostname>" https://grafana.<server_hostname>/.scout/clear-login`,
  which should answer `{"cleared":true}`.
- **Upgrade with `make all`.** Grafana, Superset and Temporal each get a second Ingress,
  for the requests that their pages send in the background (`grafana-api`, `superset-api`,
  `temporal-web-api`). Without it, an app page that is left open in a tab of its own ends
  the next user's Scout sign-in. `make all` lets the apps' roles add these Ingresses
  together with the launchpad. An on-prem GitOps site gets all three
  from the same artifact as the launchpad.
- **The first sign-in in each browser after the upgrade** clears every app login and
  everything the apps stored in that browser. Tell users beforehand to finish or save drafts.
- **A notebook server that runs during the upgrade** keeps a login that the launchpad cannot
  clear until the server stops, by default after 48 hours at most (`jupyter_cull_max_age`).
  While its owner's Keycloak session lasts, for example on another computer, and for some
  minutes after, the next user of a browser can open it at its own address. To end this at
  once, stop the running servers, which ends the work in them:
  `kubectl delete pod -n <scout_analytics_namespace> -l component=singleuser-server`.
- **"You are signed out. … could not clear an earlier sign-in from …"** names the hosts
  that the launchpad could not clear. Run the `curl` check for each. A different answer
  means that the request does not reach the launchpad: check that the IngressRoute
  `launchpad-clear-login` exists in the launchpad's namespace. With the right answer, the
  browser could not empty what the app stored, for example while another tab of the app is
  open: close that tab and choose "Try again". A named host that no longer exists was
  opened in that browser by an earlier user: set `launchpad_clear_markers_since` as described
  under "Turn clearing on again", so that browsers forget such hosts. Do the same whenever you
  remove an app's DNS name.
- **Every user's notebook host must reach the clear route**, also of a user who never opened a
  notebook: `<username>.jupyter.<server_hostname>` needs a DNS name and a certificate for
  `*.jupyter.<server_hostname>`. Run the `curl` check for `check.jupyter.<server_hostname>`. A
  site without notebooks sets `launchpad_jupyter_hubs: []` instead.
- **Every tile's host must reach the clear route**, also `superset.<server_hostname>` of
  the built-in tile Analytics on a site that does not run the app. A host that does not
  answer the `curl` check signs out every user who loads the launchpad, administrators
  included: make the host reach the clear route, or remove a tile that the site added by
  deleting its ConfigMap with `kubectl`. The built-in Notebooks tile shows only
  while `launchpad_jupyter_hubs` lists a JupyterHub.
- **"… couldn't prepare …. Try again."** means that the launchpad could not read or save
  which app logins are cleared, or could not clear a host that the user opens for the first
  time. When the
  launchpad's log says `clearing app logins: the edge names no user` (written once after
  each start of the pod), the Traefik middleware `oauth2-proxy-auth` does not pass on the
  header `X-Auth-Request-Preferred-Username`; run `make install-auth`. Otherwise check that
  the launchpad pod is running, and run the `curl` check for the host.
- **Turn clearing off** with `launchpad_clear_app_logins: false`. `make install-launchpad`
  then keeps the clear route, which the launchpad does not use while clearing is off.
- **Turn clearing on again**, also after a rollback to a release without clearing, by
  removing `launchpad_clear_app_logins: false` and, in the same change, setting
  `launchpad_clear_markers_since` to the current time in UTC as a quoted string, the output
  of `date -u +%Y-%m-%dT%H:%M:%SZ`. The launchpad keeps a cookie in each browser that
  records whose app logins may remain there. It is out of date after a time without
  clearing, so the launchpad ignores every such cookie from before that time. The launchpad then
  does not know the earlier user, and clears that user's notebook host only when someone opens
  it from the launchpad.

Each host in `launchpad_jupyter_hubs` and `launchpad_app_cookies` must be in lower case and
under `server_hostname`, and each `path` must start with `/`. With a list that the launchpad
cannot read, no app opens or every change of user ends the sign-in, and the launchpad's log
has the line `LAUNCHPAD_<SETTING> is not a valid list`. `make install-launchpad` fails when
`launchpad_clear_markers_since` has another form or is a time in the future.

The launchpad also clears the login of a [Pluggable App](../customize/index.md) that has a
launchpad tile and a host directly under `server_hostname`.
[Authenticate Users to Your Service](../customize/service-authentication.md) says which of
its login cookies the site must list in `launchpad_app_cookies`, which ones the launchpad
cannot clear, and which Ingress the app needs.

On a GitOps site, `launchpad_clear_app_logins` is a cluster-var (`"true"` or `"false"`), and
the other settings are values of the `launchpad` HelmRelease: `auth.jupyterHubs`,
`auth.appCookies`, `auth.clearHosts` and `auth.clearMarkersSince`. The GitOps base lists
Scout's own JupyterHub, Chat's cookie and, on aws, the report viewer's host. A site adds to
a list with a JSON patch in the `launchpad` Flux Kustomization's `patches`. The patch
replaces the whole list, so restate the base's entries:

```yaml
patches:
  - target: { kind: HelmRelease, name: launchpad }
    patch: |
      - op: add
        path: /spec/values/auth/clearHosts
        value: ['report-viewer.${server_hostname}', 'my-app.${server_hostname}']
```

`auth.clearHosts` names the hosts to clear that have no launchpad tile. On aws list every
such host there, because the load balancer signs in on each host: without an entry, an app
that opens inside another app can show the earlier user, without an error. On-prem the artifact creates the
clear route and the `oauth2-proxy-auth` middleware. On aws clearing is off until the site
takes the edge with the clear routes and turns it on (`deploy/README.md`, "App hosts on
aws").

(launchpad-notices)=

#### Launchpad Notices (optional)

The launchpad can show notices from Scout services and Pluggable Apps under a bell in
its rail ([Send Notices to the Scout Launchpad](../customize/launchpad-notifications.md)).
They are off by default. Turning them on gives the launchpad a database on the platform
Postgres:

```yaml
enable_notifications: true
launchpad_postgres_password: $(openssl rand -hex 32 | ansible-vault encrypt_string --vault-password-file vault/pwd.sh)
```

Then run `make install-launchpad`. It creates a `launchpad` role owning a `launchpad`
database, puts the connection URL in the `launchpad-db-secret` Secret in the launchpad's
namespace, and adds a sidecar that collects apps' sender registrations. The launchpad
creates its tables when it starts. An app sends with a Keycloak service account that
its fragment asks for, which needs the realm (`make install-auth`) and the fragment
reconciler of the same release.

- **Connect directly.** The URL names the Postgres primary (`db_host`). Don't point it
  at a transaction-pooling proxy, such as PgBouncer in transaction mode or RDS Proxy:
  each launchpad replica keeps a `LISTEN` connection open to hear about notices sent
  through the others.
- **Serve HTTP/2.** Each open Scout tab holds a stream to the launchpad. Over HTTP/1.1
  a browser allows six connections to a host across all its tabs, so the seventh tab
  stalls. Traefik offers HTTP/2 on its TLS entrypoint by default, and so do AWS ALBs; a
  proxy in front of them that terminates TLS must offer it as well.
  `curl -sI --http2 https://<server_hostname>/favicon.ico` should answer `HTTP/2 200`.
- **Back it up.** The database lives in the platform Postgres, so whatever backs up that
  cluster at your site covers it; Scout doesn't configure Postgres backups itself. It
  records who was sent which notice and when they read it, so handle it like the
  platform's other PHI-adjacent data. Notices are deleted after 90 days.
- **Turn off one sender.** `launchpad_notification_disabled_senders` takes
  comma-separated Keycloak client ids. The launchpad refuses their sends and hides the
  notices they already sent. Taking a client off the list shows its notices again.
- **Limit how often an app calls.** `launchpad_notification_rate_limit` is the sends
  and withdrawals each app may make a minute, across all launchpad replicas (default
  60). Past it the launchpad answers `429` with `Retry-After`.
- **Turn notices off.** Set `enable_notifications: false` and re-run
  `make install-launchpad`. The bell goes away. The database and `launchpad-db-secret`
  stay, so turning notices on again keeps what was there; drop them by hand to remove
  them.

On a GitOps site these are cluster-vars of the same names (`enable_notifications`,
`launchpad_notification_disabled_senders`, `launchpad_notification_rate_limit`), with
`launchpad_postgres_password` in the site's secret values; an aws site creates the
database in RDS itself (`deploy/required-secrets.md`).

(pluggable-apps-trino)=
#### Pluggable Apps' Access to Trino

A Pluggable App can query Trino as its signed-in user, or as itself through
[app views](data_authorization.md#app-views), which it reads unfiltered. Installing the app
is the approval, so both are offered to every app by default. Narrow either offer
site-wide:

```yaml
# Client scopes a fragment may ask for. trino-audience lets an app query as its user;
# drop it to stop that. Default: trino-audience, plus xnat-audience and legacy-xnat
# with enable_xnat.
keycloak_fragment_reconciler_offered_client_scopes: [trino-audience]
# App views an app may read as itself, unfiltered: ALL (the default), a list, or [].
keycloak_fragment_reconciler_offered_app_views: [patient_id_links]
```

Then run `make install-auth`. An app that names something the site
no longer offers keeps its Keycloak client but loses that access.

On a GitOps site, `keycloak_fragment_reconciler_offered_app_views` is a cluster-var:
`ALL`, a comma-separated list, or empty for none.

#### Ollama Models

Specify which AI models to pull automatically:

```yaml
ollama_models:
  - gpt-oss:120b
  - llama2
  - codellama

# Scout custom model (gemma4-31b-long:latest) is created by default
# Set to false to skip Scout model creation
scout_model_create: true

# For air-gapped deployments: shared NFS path for model storage
# Models are pulled to NFS on staging, mounted read-only on production
ollama_nfs_path: /mnt/nfs/ollama
```

See [Ollama model library](https://ollama.com/library) for available models.

#### HL7 Extractor

The hl7-transformer chart bundles a default modality mapping file (`helm/extractor/hl7-transformer/files/modality_mapping_codes.csv`) used to derive the `modality` column in the Delta Lake table. The chart mounts it as a Kubernetes ConfigMap into the hl7-transformer container at `/config/modality_mapping_codes.csv`, so a map change ships as a chart version bump.

The default mapping is based on WashU's exam codes. Sites using custom extractors would typically customize this file as part of their implementation. Sites using the standard extractor can override the mapping by setting `modality_map_source_file` in `inventory.yaml` to a custom CSV file on the Ansible controller, which Ansible passes to the chart as an override.

As stated in the [Kubernetes documentation](https://kubernetes.io/docs/concepts/configuration/manage-resources-containers/#how-pods-with-resource-limits-are-run),
"The memory request is mainly used during (Kubernetes) Pod scheduling", so we recommend setting it to a small but viable value where the extractor could run
such as the one below to allow it to be scheduled. `hl7log_extractor_jvm_heap_max_ram_percentage` is passed into the container via `-XX:MaxRAMPercentage`. When in
a production setting with ample resources, there is more memory that can be allocated to the heap proportionally. The `75Gi` limit below was chosen by noting that
a large scale production instance took around 60GB of memory for the pod. If we make the assumption to be safe that all of that would go to the heap, that gives us
`60/0.8 = 75` to derive an appropriate limit.

```yaml
extractor_data_dir: /ceph/input/data  # Input directory for HL7 logs
# modality_map_source_file: /path/to/custom_modality_mapping.csv  # Optional: override default modality mapping

hl7log_extractor_resources:
  requests:
    cpu: 2
    memory: 4Gi
  limits:
    cpu: 4
    memory: 75Gi
hl7log_extractor_jvm_heap_max_ram_percentage: 80

hl7_transformer_spark_memory: 16G
hl7_transformer_cpu_request: 2
hl7_transformer_cpu_limit: 4
```

(data-generator-config)=
#### Data Generator

The Data Generator is an optional service that produces synthetic HL7 radiology reports for testing and benchmarking Scout's ingestion pipeline. It deploys as a Temporal worker that calls a user-supplied LLM (OpenAI-compatible — Azure OpenAI, a local Ollama deployment, etc.) to generate report bodies. The LLM endpoint, model, and any per-run parameters are supplied at workflow submission time, not in inventory.

It connects to the Temporal frontend in `scout_extractor_namespace`, so it must be deployed after the extractor stack.

```yaml
# Required: enable the optional service (default: false)
enable_data_generator: true

# Required: host paths for the data-generator's input/output
data_generator_workspace: /beegfs/shared/data-generator-input   # Scratch/work dir
data_generator_output:    /beegfs/shared/data-generator         # Generated reports land here

# Required when calling a hosted LLM that needs authentication.
# Keys here are exposed to the container as environment variables of the
# same name (via envFrom on a Kubernetes Secret).
data_generator_secrets:
  AZURE_OPENAI_KEY: !vault |
        $ANSIBLE_VAULT;1.1;AES256
        ...encrypted...

# Optional: number of worker replicas (each handles workflows in parallel)
data_generator_replicas: 1

# Optional: container image overrides (rarely needed)
data_generator_image_repository: ghcr.io/washu-tag/data-generator
data_generator_image_tag: latest
data_generator_pull_policy: IfNotPresent

# Optional: JVM tuning. Defaults to using 75% of the pod memory limit as heap.
data_generator_java_tool_opts: '-XX:MaxRAMPercentage=75.0'
```

**Storage:** `data_generator_workspace` and `data_generator_output` are mounted as `hostPath` volumes (not Kubernetes-managed PVs). They must exist on every node where data-generator pods may schedule, or you must constrain scheduling via `nodeSelector`/affinity. A shared filesystem (e.g., BeeGFS, CephFS, NFS) is recommended for multi-replica deployments so any worker can pick up any job.

**Secrets format note:** values in `data_generator_secrets` are passed verbatim into a Kubernetes `Secret` (via `stringData:`) and exposed as environment variables in the worker pod. Whatever keys you put in the dict become the env-var names — make sure they match what the data-generator code expects.

#### Package Proxy (Conda and pip)

In air-gapped environments, Jupyter notebook users cannot install conda or pip packages directly from the internet. Scout supports routing package installations through a proxy so that users can install packages on demand.

```yaml
# Options: none, nexus, external
package_proxy_mode: nexus
```

**Modes:**
- **`none`** (default): No package proxy. Users can only use packages baked into the notebook image.
- **`nexus`**: Route conda and pip traffic through the Sonatype Nexus proxy deployed on the staging node. This is the recommended mode for air-gapped deployments. When set, `conda_channel_alias` and `pip_proxy_url` are automatically computed from the staging node's hostname — no manual URL configuration is needed. The staging node's self-signed TLS certificate is also automatically distributed to Jupyter pods.
- **`external`**: Route traffic through a user-provided proxy. Set `conda_channel_alias` and `pip_proxy_url` manually:

```yaml
package_proxy_mode: external
conda_channel_alias: 'https://my-proxy.example.com/repository'
pip_proxy_url: 'https://my-proxy.example.com/repository/pypi-proxy/simple'
```

Nexus itself is configured in the `staging` vars section of the inventory (see {ref}`Staging Group <air-gapped-deployment>`). The `nexus_root_password`, `accept_nexus_eula`, and optional `nexus_storage_size` variables are set there.

:::{note}
`package_proxy_mode` is set in the `all.vars` section of the inventory because it affects both the staging node (whether Nexus is deployed) and the production cluster (Jupyter pod configuration). The `external` mode overrides (`conda_channel_alias`, `pip_proxy_url`) remain in the `k3s_cluster` vars section since they only affect the production cluster.
:::

#### Notebook Egress Network Policy

By default, JupyterHub's network policy blocks notebook pod egress to private IP ranges (`10.0.0.0/8`, `172.16.0.0/12`, `192.168.0.0/16`) while allowing public internet access. When the staging node is on a private network, notebook pods cannot reach the Nexus proxy, or the Squid proxy that carries their outbound HTTPS in air-gapped deployments with a coding-agent gateway configured, without an explicit egress allowance. In that case the Jupyter deploy fails until this is set.

```yaml
# CIDR notation required — use /32 for a single IP
jupyter_egress_allow_cidr: '10.27.107.0/24'
```

Set this to the staging node's IP (`/32`) or subnet CIDR to allow notebook pods to connect to the package and Squid proxies. Leave empty (default) when the staging node is reachable via a public or non-private IP.

#### JupyterLab Extension Manager

Control whether users can install and manage JupyterLab and VS Code extensions:

```yaml
# Extension Manager configuration
# Controls whether users can install/manage JupyterLab extensions
jupyter_extension_manager_mode: 'disabled'  # Options: 'disabled', 'readonly', 'enabled'
```

**Extension Manager Modes:**
- **`disabled`** (Scout default, recommended): Completely hides the Extension Manager icon from JupyterLab. Users cannot see or access extension installation UI. This is the recommended setting for air-gapped and production environments where extension installation is not desired.
- **`readonly`**: Shows the Extension Manager UI with a list of installed extensions. Users can enable or disable extensions that are already installed in the image, but cannot install new ones from PyPI.
- **`enabled`**: Full extension management capabilities. Users can search for, install, and manage extensions from PyPI. Only recommended for development environments with internet access and where users need to customize their JupyterLab environment.

The same setting covers VS Code. In `disabled` and `readonly`, VS Code loads only the extensions built into the image (Claude Code, Python, Jupyter); installing from the marketplace or from a `.vsix` file fails, and extensions a user installed earlier stop loading. In `enabled`, users can install VS Code extensions into their home directory, including by uploading a `.vsix` file.

:::{note}
In air-gapped environments, users cannot install extensions anyway due to lack of PyPI access. The `disabled` mode provides a cleaner user experience by hiding the non-functional Extension Manager UI.
:::

:::{warning}
Even with the Extension Manager disabled, users with terminal access can still run `jupyter labextension` commands. However, in air-gapped environments, these commands will fail due to lack of internet connectivity. The Extension Manager setting primarily controls the UI, not a comprehensive security lockdown.
:::

#### XNAT (optional)

XNAT is an optional service, gated by `enable_xnat` (default `false`) and deployed with `make install-xnat` (or as part of `make all`). It is installed using the `xnat-openid-auth-plugin` for auth, which runs an authorization-code flow against Keycloak (callback `/openid-login`); XNAT still sits behind oauth2-proxy as the edge approval gate, the same posture as every other Scout service.

A user who already has a Scout session lands in XNAT without seeing its login page, and logging out of XNAT signs them out of Scout. XNAT's user session timeout is pinned to `keycloak_token_lifespan`, the Scout-wide session length (8 hours by default), and reapplied every time XNAT starts, so change that variable rather than the setting in XNAT's admin UI.

When `enable_xnat` is `false`, **nothing** XNAT is created — no namespace, no deploy, and the Keycloak realm omits the `xnat` client and the `xnat-access` role (mapped onto the `scout-user` group). Set it to enable the feature:

```yaml
enable_xnat: true
```

> **Note:** toggling `enable_xnat` from `true` back to `false` deletes the `xnat` Keycloak client on the next auth deploy (keycloak-config-cli reconciles the realm), orphaning any provisioned XNAT users.

The confidential client requires a secret — required only when `enable_xnat` is `true`:

```yaml
keycloak_xnat_client_secret: $(openssl rand -hex 16 | ansible-vault encrypt_string --vault-password-file vault/pwd.sh)
```

XNAT runs its own Postgres cluster, separate from Scout's shared one, which also needs a password when enabled:

```yaml
xnat_postgres_password: $(openssl rand -hex 16 | ansible-vault encrypt_string --vault-password-file vault/pwd.sh)
```

Its defaults are sized for development. For production, set `xnat_postgres_storage_size`, `xnat_postgres_resources` and `xnat_postgres_parameters` (and optionally `xnat_postgres_storage_class`, which defaults to `xnat_storage_class`); `inventory.example.yaml` has a starting point. Size storage generously, because local-path volumes can't be enlarged later.

So does `xnat_admin_password`, which seeds XNAT's built-in `admin` account on first boot via the `[system] defaultAdminPassword` preference, replacing XNAT's insecure `admin:admin` default. **The deploy fails if it is unset**, so a deployed XNAT never ships with the default admin credentials. Set a strong, vault-encrypted value:

```yaml
xnat_admin_password: $(openssl rand -hex 16 | ansible-vault encrypt_string --vault-password-file vault/pwd.sh)
```

XNAT itself is sized for development too: it requests 500m CPU and 2Gi of memory, with no limits. For production, set `xnat_resources` with requests near what XNAT uses and a memory limit, because XNAT's heap can grow to 66% of that limit, or of the node's memory when there is none. `inventory.example.yaml` has a starting point.

XNAT's outbound email is off by default (`xnat_smtp_enabled: false`). It covered account welcome emails and new-user emails to XNAT administrators, which duplicate Scout's own approval emails; error emails, for which Scout uses Grafana alerts; and project access-request and invitation emails from XNAT's own interface, and plugin emails, for which Scout uses its in-app notifications. XNAT reapplies the setting every time it starts, so an existing XNAT stops sending mail on its next deploy. To turn mail on, set `xnat_smtp_enabled: true`. XNAT then sends through the relay set by `xnat_smtp_host` and `xnat_smtp_port` (below), from `xnat_admin_email`; set that to a real address, because the default placeholder `admin@{{ server_hostname }}` may not exist.

XNAT site roles such as `Administrator`, and roles that XNAT plugins define, follow Keycloak groups through the XNAT role reconciler (ADR 0044), which
`make install-xnat` deploys after XNAT. By default members of `/scout-admin` get
`Administrator`, and lose it about a minute after they leave the group, are disabled or
are offboarded. The reconciler uses its own local XNAT account and Keycloak client, which
need two more vault-encrypted values when `enable_xnat` is `true`:

```yaml
keycloak_xnat_role_reconciler_svc_client_secret: $(openssl rand -hex 16 | ansible-vault encrypt_string --vault-password-file vault/pwd.sh)
xnat_role_reconciler_xnat_password: $(openssl rand -hex 16 | ansible-vault encrypt_string --vault-password-file vault/pwd.sh)
```

The reconciler runs live: it removes `Administrator` from every XNAT account linked to
Keycloak whose user is not a direct member of `/scout-admin`. When you add it to an XNAT
that already has XNAT site roles granted by hand, set `xnat_role_reconciler_dry_run: true`
first: the reconciler then logs the changes it would make and applies none. Review them on
the Grafana dashboard "XNAT role sync" or in its log, then set dry-run back to false.
Setting the mapping list replaces the whole default list:

```yaml
xnat_role_reconciler_mappings:
  - { keycloak_group: /scout-admin, xnat_role: Administrator }
  - { keycloak_group: /xnat-form-manager, xnat_role: CustomFormManager }
```

A mapped group other than `/scout-admin` and `/scout-user` has to exist in Keycloak. Declare it in
`keycloak_site_groups` and `make install-auth` creates it, and administrators then add and
remove its members from the user console on the launchpad:

```yaml
keycloak_site_groups:
  - name: xnat-form-manager
    display_name: Form managers                               # optional
    description: Can build and publish custom forms in XNAT   # optional
```

A name is lowercase letters, digits and hyphens, and cannot start with `scout-`. Removing a
group from the list leaves it in Keycloak; delete it in the Keycloak admin console.

Only members of the groups in `keycloak_legacy_xnat_groups` see XNAT's own pages: the Legacy
XNAT chip on the launchpad and Data Explorer's links into them. The list defaults to
`[scout-admin]`. Add a site group, or `scout-user` to show them to everyone; `make install-auth`
gives those groups the Keycloak realm role `legacy-xnat`. This hides links only: who can sign
in to XNAT doesn't change. The launchpad reads the role at sign-in, so a user sees a change
there, including the first deploy of this setting, after they next sign in.

```yaml
keycloak_legacy_xnat_groups: [scout-admin, data-manager]
```

The reconciler can also create, disable and enable XNAT accounts so that an XNAT account
is enabled only while its user is enabled in Keycloak and a direct member of `/scout-user`
or `/scout-admin` (account sync, ADR 0049). Account sync is off by default. When it is on,
the reconciler creates an XNAT account for each such user who has none, disables the
account of a user who leaves both groups or is disabled in Keycloak, and enables the
account again when the user meets both conditions again, even if an XNAT administrator
disabled the account by hand. Account sync can disable the XNAT account of any user who
signs in through Keycloak, so switch it on in this order:

1. In XNAT's database, set every NULL in the column `enabled` of the table `xdat_user` to 1
   (the command is in the role README, section "Tools for the account sync runbook").
   XNAT's sign-in treats an account with a NULL as enabled, but account sync never
   disables that account.
2. Set the two settings below and run `make install-xnat`. The deploy stops unless
   `xnat_plugins_all` has exactly one Keycloak provider with `openid.keycloak.usernamePattern`
   `[preferred_username]`. The reconciler then logs each account change it would make
   (`event=account_planned`) and makes none:

   ```yaml
   xnat_role_reconciler_account_sync: true
   xnat_role_reconciler_account_sync_dry_run: true
   ```

3. When the dry-run plan is complete (the role README, section A17, says how to tell),
   review the planned changes on the Grafana dashboard "XNAT role sync" or in the
   reconciler's log, then set `xnat_role_reconciler_account_sync_dry_run: false` and run
   `make install-xnat` again.

The `xnat_role_reconciler` role README has the details and the runbook for its alerts.

Plugins beyond the bundled openid plugin are **additive**: entries in `xnat_plugins` are installed *in addition to* the role's `xnat_plugins_default` (which carries the required openid plugin), so you never repeat or risk dropping it. Each entry names a source (`file`, `url`, `coordinates`, `s3`, or `image`) and optional config files — see the `xnat` role README.

A plugin published to a private S3 bucket uses `type: s3` with `s3_uri: s3://bucket/key.jar`, and needs read access to the bucket. The entry is the same on connected and air-gapped sites: a connected cluster downloads the jar from S3, and an air-gapped one installs a copy that `make install-staging` puts in Nexus, so run that first. Publish each new build under a new key; an air-gapped site keeps the first copy it made.

```yaml
xnat_plugin_s3_region: us-east-2
xnat_plugin_s3_access_key_id: $(echo -n AKIA... | ansible-vault encrypt_string --vault-password-file vault/pwd.sh)
xnat_plugin_s3_secret_access_key: $(echo -n ... | ansible-vault encrypt_string --vault-password-file vault/pwd.sh)
```

The remaining XNAT variables have sane defaults and only need to be set to override them:

```yaml
# The name Scout shows users for this XNAT (default: Legacy XNAT)
xnat_site_name: Legacy XNAT

# The description on XNAT's launchpad chip, which is titled xnat_site_name. The
# chip sits in the launchpad's Research section, which launchpad_imaging_group_title
# and launchpad_imaging_group_description rename.
xnat_launchpad_description: Store, organize, and process imaging studies

# Site config seeded on XNAT's first boot (skips the setup wizard). The site ID
# prefixes XNAT-generated IDs: a letter, then letters, digits and underscores,
# at most 24 characters.
xnat_site_id: SCOUT

# Namespace where XNAT is deployed (default: xnat)
xnat_namespace: xnat

# XNAT Helm chart version to deploy from GHCR (default: 5.0.1)
xnat_chart_version: 5.0.1

# ghcr.io/nrgxnat/xnat image tag (default: 1.10.1)
xnat_image_tag: '1.10.1'

# XNAT image repository. GHCR only; the Docker Hub xnatworks/xnat-web images
# are no longer used (default: ghcr.io/nrgxnat/xnat)
xnat_image_repository: ghcr.io/nrgxnat/xnat

# Outbound mail, off by default. When on, it goes through this relay (in-cluster
# MailHog by default; point at your org relay for prod)
xnat_smtp_enabled: false
xnat_smtp_host: mailhog-service.mailhog
xnat_smtp_port: '1025'
```

`xnat_namespace` is independent of the six consolidated `scout_*_namespace` variables — XNAT runs in its own namespace.

#### Data Explorer (optional)

Data Explorer browses XNAT projects, subjects, sessions and scans, finds sessions, and works through them in worklists. It is gated by `enable_data_explorer` (default `false`), needs `enable_xnat`, and is deployed with `make install-data-explorer` (or as part of `make all`). Shared worklists live in a database on the platform Postgres, which needs a password:

```yaml
enable_data_explorer: true
data_explorer_db_password: $(openssl rand -hex 32 | ansible-vault encrypt_string --vault-password-file vault/pwd.sh)
```

The `data_explorer` role README lists the other settings, such as a language model for Find.

### Namespace Customization

Scout uses 6 consolidated namespaces to organize services by function. Default namespaces are defined in `roles/scout_common/defaults/main.yaml`. Override them if needed:

```yaml
k3s_cluster:
  vars:
    # Consolidated Scout namespaces (defaults shown)
    scout_core_namespace: scout-core           # PostgreSQL, Redis, Keycloak, OAuth2-Proxy, Launchpad
    scout_data_namespace: scout-data           # MinIO, Hive Metastore
    scout_extractor_namespace: scout-extractor # Cassandra, Elasticsearch, Temporal, Extractors
    scout_analytics_namespace: scout-analytics # Trino, Superset, JupyterHub, Chat/Open WebUI
    scout_operators_namespace: scout-operators # CloudNativePG, MinIO, K8ssandra, ECK, GPU operators
    scout_monitoring_namespace: scout-monitoring # Prometheus, Loki, Grafana

    # System namespaces
    traefik_namespace: kube-system            # Traefik (K3s system ingress)
    harbor_namespace: harbor                  # Harbor registry (air-gapped only)
```

Individual services inherit namespaces from these consolidated variables (e.g., `postgres_cluster_namespace: "{{ scout_core_namespace }}"`).
You can also override namespaces at the service level if you want to put a service into a different scout namespace or in its own dedicated namespace:

```yaml
k3s_cluster:
  vars:
    minio_tenant_namespace: "{{ scout_core_namespace }}"
    postgres_cluster_namespace: postgres
```

See `roles/scout_common/defaults/main.yaml` for the complete namespace mapping.

**Important:** Orchestration services (Temporal, Cassandra, Elasticsearch) must share the same namespace for proper operation. They cannot be separated into different namespaces because cross-namespace secret access is not supported. These services always use `scout_extractor_namespace`.

(air-gapped-deployment)=
## Air-Gapped Deployment

Scout supports air-gapped deployments for environments without internet access on production nodes.

**Important:** Air-gapped deployments require Rocky Linux 9 on production k3s nodes due to SELinux package dependencies.

Ansible automatically deploys K3s and Harbor on a staging node when air-gapped mode is enabled. You only need to define the staging host in your inventory and run the playbooks.

For complete air-gapped deployment documentation, see [Air-Gapped Deployment Guide](air-gapped.md).

### Quick Setup

1. Set `air_gapped: true` in inventory
2. Define staging node in inventory (see [Air-Gapped Deployment Guide](air-gapped.md))
3. Run playbooks: `make all`

See [Air-Gapped Deployment Guide](air-gapped.md) for detailed instructions.

## Configuration Hierarchy

Scout uses Ansible's variable precedence system. Understanding this helps you know where to set values:

1. **Role defaults** (lowest precedence)
   - `roles/scout_common/defaults/main.yaml` - Shared defaults
   - `roles/*/defaults/main.yaml` - Role-specific defaults
   - **Can be overridden by inventory.yaml** ✓

2. **Inventory vars** (medium precedence) ← **Your overrides go here**
   - `inventory.yaml`
   - Environment-specific config, secrets, resource sizes
   - **Overrides all role defaults** ✓
   - **Cannot override group_vars** ✗

3. **Group vars** (higher precedence)
   - `group_vars/all/versions.yaml` - Component versions
   - Managed centrally (e.g., by Renovate)
   - **Cannot be overridden by inventory** ✗
   - Override with `-e` flag for testing

4. **Extra vars** (highest precedence)
   - Command line: `-e variable=value`
   - Overrides everything

### Best Practices

- Put configuration in `inventory.yaml`
- Don't try to override versions in inventory (they're in `group_vars/all/versions.yaml`)
- Use `-e` flag to test different versions temporarily:
  ```bash
  ansible-playbook -e "k3s_version=v1.30.0+k3s1" playbooks/k3s.yaml
  ```

(testing-upgrades)=
### Testing Upgrades

**Always test version upgrades in your staging environment before applying them to production.** This practice minimizes the risk of unexpected issues and allows you to validate compatibility before impacting production workloads.

**Recommended upgrade workflow:**

1. **Test in staging:** Use the `-e` flag to override versions in your staging environment
   ```bash
   # Example: Testing k3s upgrade
   ansible-playbook -i inventory.staging.yaml -e "k3s_version=v1.35.0+k3s1" playbooks/k3s.yaml

   # Example: Testing multiple component upgrades
   ansible-playbook -i inventory.staging.yaml \
     -e "k3s_version=v1.35.0+k3s1" \
     -e "temporal_version=0.68.0" \
     playbooks/main.yaml
   ```

2. **Validate staging deployment:** Verify that all services start correctly, run integration tests, and check for compatibility issues

3. **Update versions centrally:** Once validated, update `group_vars/all/versions.yaml` to apply the new versions to all environments

4. **Deploy to production:** Run the standard deployment without version overrides (uses versions from `group_vars/all/versions.yaml`)
   ```bash
   ansible-playbook -i inventory.yaml playbooks/k3s.yaml
   ```

This approach ensures that version changes are thoroughly tested before they reach production, reducing the likelihood of failed upgrades or service disruptions.

## Validating Your Inventory

### Check Configuration Loading

Verify Ansible can parse your inventory and load variables:

```bash
# List all hosts and groups
ansible-inventory -i inventory.yaml --list

# Show variables for a specific host
ansible-inventory -i inventory.yaml --host leader.example.edu

# Check syntax
ansible-inventory -i inventory.yaml --list > /dev/null
```

### Test Connectivity

Verify SSH connectivity and privilege escalation:

```bash
# Test SSH connection
ansible -i inventory.yaml all -m ping

# Test sudo access
ansible -i inventory.yaml all -m shell -a "whoami" --become
```

### Common Issues

**Vault decryption fails:**
- Ensure `vault/pwd.sh` is executable and returns the correct password
- Set `ANSIBLE_VAULT_PASSWORD_FILE` environment variable:
  ```bash
  export ANSIBLE_VAULT_PASSWORD_FILE=vault/pwd.sh
  ```

**SSH connection fails:**
- Verify `ansible_user` has SSH key access to nodes
- Check `ansible_host` resolves correctly
- Test manual SSH: `ssh ansible_user@ansible_host`

**Sudo password fails:**
- Verify `ansible_become_password` is encrypted correctly
- Test manual sudo: `ssh ansible_user@ansible_host sudo whoami`

## Next Steps

After creating your `inventory.yaml`:

1. **Test connectivity:** Run `ansible -i inventory.yaml all -m ping`
2. **Review the deployment:** Check `ansible/README.md` for deployment commands
3. **Deploy Scout:** Run `make all` from the `ansible/` directory
4. **Monitor deployment:** Check pod status with `kubectl get pods -A`

For more information, see:
- `ansible/README.md` in the Scout repository
- [Ansible Inventory Documentation](https://docs.ansible.com/ansible/latest/inventory_guide/intro_inventory.html)
- [Ansible Vault Documentation](https://docs.ansible.com/ansible/latest/vault_guide/index.html)
