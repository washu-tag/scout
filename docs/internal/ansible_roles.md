# Ansible Roles Structure

## Overview

Scout's Ansible deployment is transitioning from a playbook-based architecture to a role-based architecture. **This is a work in progress**: currently only the `postgres` playbook has been converted to use roles (`scout_common` and `postgres`). The remaining playbooks still use the traditional task-based approach.

Roles provide reusable, testable components with clear separation of concerns and centralized configuration management. Once complete, this transition will make the deployment more maintainable and easier to test.

**Note on Ansible Galaxy**: Scout roles are **not published to Ansible Galaxy**. The `meta/main.yaml` files contain only minimal metadata (role_name and namespace) required to satisfy Molecule validation. They are not intended for Galaxy distribution.

## Directory Structure

```
ansible/
├── roles/
│   ├── scout_common/                 # Shared tasks for all services
│   │   ├── defaults/main.yaml        # Common constants
│   │   ├── meta/main.yaml
│   │   └── tasks/
│   │       ├── namespace.yaml        # Create Kubernetes namespaces
│   │       ├── storage_dir.yaml      # Create host storage directories
│   │       └── storage_setup.yaml    # Configure K8s PV/StorageClass
│   └── postgres/                     # Service-specific role
│       ├── defaults/main.yaml        # Dev-friendly defaults
│       ├── meta/main.yaml            # Role dependencies
│       ├── tasks/
│       │   ├── main.yaml             # Entry point
│       │   ├── storage.yaml          # Node storage setup
│       │   └── deploy.yaml           # Kubernetes deployment
│       ├── templates/                # Jinja2 templates
│       └── molecule/                 # Molecule tests
├── inventory*.yaml                   # Host definitions and configuration
└── playbooks/
    └── postgres.yaml                 # Minimal playbook using role
```

## Configuration Hierarchy

Variables are resolved in order of precedence (lowest to highest):

1. **Role defaults** (`roles/<service>/defaults/main.yaml`)
   - Reasonable defaults suitable for development
   - Example: `postgres_storage_size: 1Gi`

2. **Inventory vars** (`inventory*.yaml` in `k3s_cluster.vars`)
   - Environment-specific configuration and overrides
   - Secrets (vault-encrypted)
   - Example: `postgres_storage_size: 500Gi`

3. **Extra vars** (`-e` command line flag)
   - Runtime overrides
   - Example: `ansible-playbook -e postgres_storage_size=200Gi ...`

## Existing Roles

### scout_common

Shared role providing common tasks used by multiple services:

- **namespace.yaml**: Creates Kubernetes namespaces, and air-gapped, their staging guard. The only way roles create a namespace; `deploy_helm_chart.yaml` calls it too
- **staging_client.yaml**: Lets one client's pods reach their ports on the staging node, past the guard
- **storage_dir.yaml**: Creates directories on cluster nodes for persistent storage
- **storage_setup.yaml**: Configures Kubernetes PersistentVolumes and StorageClasses

Used by: postgres, lake (minio, hive), orchestrator (temporal), monitoring, jupyter, orthanc, dcm4chee

### postgres

Deploys PostgreSQL cluster with Zalando operator:

- **storage.yaml**: Creates host directories on k3s nodes
- **deploy.yaml**: Deploys PostgreSQL operator and cluster via Kubernetes resources
- **templates/postgres_init/**: SQL initialization scripts for databases

Features:
- Automatic database initialization for Hive Metastore, Superset, HL7 ingestion
- Configurable resources, parameters, and storage
- Molecule tests for role validation

### harbor

Deploys Harbor container registry as a proxy cache for air-gapped deployments:

- **deploy.yaml**: Deploys Harbor via Helm chart with Traefik ingress, configures proxy cache projects

Features:
- Traefik ingress with TLS termination via wildcard certificate
- Proxy cache projects for Docker Hub, GHCR, Quay, and other registries
- API-based configuration of registry endpoints and proxy projects
- external_url support for Tailscale/cross-network access
- Automatic Harbor readiness checks
- Idempotent deployment (handles already-exists scenarios)
- Molecule tests for role validation

Configuration:
- `external_url`: Optional Tailscale hostname or DNS name (overrides inventory_hostname)
- `harbor_admin_password`: Admin password (vault-encrypted in inventory)

The Harbor role disables Helm's atomic failure handling because database
migrations cannot be downgraded automatically. Failed installs and upgrades remain
in place for operator recovery. Before upgrading, back up Harbor's database,
persistent data and release configuration. If an upgrade fails, stop Harbor and
restore the pre-upgrade backup with the previous chart and images; a Helm rollback
alone is unsupported. See [Harbor's Helm upgrade guide](https://goharbor.io/docs/2.15.0/administration/upgrade/helm-upgrade/).

Used by: Staging node deployment when `use_staging_node: true`

### hive

Deploys the write and readonly Hive metastores from Scout's `hive-metastore` image.

The write metastore upgrades the `hive` database schema when it starts, and the
upgrade can't be reversed, so the role disables Helm's atomic failure handling, as
the Harbor role does. Back up the `hive` database before upgrading Scout to a release
with a new Hive version. If the upgrade fails, restore that backup with the previous
release; a Helm rollback alone leaves the old metastore on the new schema.

### nexus

Deploys Sonatype Nexus Repository CE as a pull-through proxy for conda, PyPI, and Maven packages in air-gapped environments:

- **deploy.yaml**: Deploys Nexus via Helm chart with Traefik ingress, configures proxy repositories

Features:
- Conda proxy repositories (conda-forge, defaults)
- PyPI proxy repository
- Maven Central (ships pre-configured in Nexus CE)
- Separate blob stores per package format with configurable soft quotas
- Automatic cleanup of packages not downloaded in 90 days
- Anonymous read access for transparent proxying
- Optional EULA acceptance via API
- Traefik ingress with TLS termination
- Helm values defined in `templates/values.yaml.j2`

Configuration:
- `nexus_root_password`: Admin password (vault-encrypted in inventory, required)
- `nexus_storage_size`: PVC size (default: 20Gi)
- `nexus_blob_stores`: Blob store definitions with soft quotas
- `nexus_conda_repos` / `nexus_pypi_repos`: Proxy repository definitions
- `accept_nexus_eula`: Accept Sonatype CE EULA automatically (default: false)

Used by: Staging node deployment alongside Harbor (ADR 0017)

### jupyter

Deploys JupyterHub for interactive data analysis.

#### Server Culling Configuration

Scout uses [jupyterhub-idle-culler](https://github.com/jupyterhub/jupyterhub-idle-culler) to automatically shut down long-running notebook servers. Key settings:

| Setting | Default | Description |
|---------|---------|-------------|
| `jupyter_cull_enabled` | `true` | Enable/disable automatic server culling |
| `jupyter_cull_max_age` | Longest Server lifetime choice (2 days) | Shut down servers running longer than this |
| `jupyter_cull_every` | `600` (10 min) | How often to check for servers to cull |

> **Note:** We intentionally set the culler's `timeout` (idle timeout) equal to `maxAge` because we cannot disable the `timeout` option. It's very easy for a notebook to be in an active state (e.g. open tab, running kernels (even if the notebook is closed)) so it's not a particularly reliable option anyways. Using `maxAge` for both ensures predictable behavior based on total runtime rather than unreliable activity signals.

## Writing Playbooks

Playbooks using roles are concise and declarative:

```yaml
---
- name: Create storage directories for Postgres
  hosts: k3s_cluster
  gather_facts: false
  tasks:
    - name: Create storage directories
      ansible.builtin.include_role:
        name: postgres
        tasks_from: storage

- name: Deploy Postgres
  hosts: server
  gather_facts: false
  environment:
    KUBECONFIG: '{{ kubeconfig_yaml }}'
    K8S_AUTH_KUBECONFIG: '{{ kubeconfig_yaml }}'
  roles:
    - postgres
```

## Variable Scope and Delegation

**Key principle**: Kubernetes operations run on `hosts: server` (which is in the `k3s_cluster` group) to ensure proper variable resolution from inventory.

- Variables defined in `k3s_cluster.vars` are only accessible to hosts in that group
- Most Kubernetes operations run directly on `server` host without delegation
- Block-level delegation used only when needed (e.g., Helm chart installs from local filesystem)

## Kubeconfig Configuration

Tasks that interact with Kubernetes need access to a kubeconfig file. The approach differs based on where the task runs:

### Cluster Node Execution (Default)

Most playbooks run on `hosts: server` and set the environment at the play level:

```yaml
- name: Deploy service
  hosts: server
  environment: '{{ cluster_k8s_environment }}'  # Defined in scout_common/defaults
  roles:
    - my_service
```

The `cluster_k8s_environment` variable (defined in `scout_common/defaults/main.yaml`) sets both `KUBECONFIG` and `K8S_AUTH_KUBECONFIG` to the cluster's kubeconfig path (`/etc/rancher/k3s/k3s.yaml`).

### Jump Node Execution (delegate_to: localhost)

For tasks that must run from the Ansible control node (jump node), use `delegate_to: localhost` with the `local_kubeconfig_yaml` path:

**Single task** - use `kubeconfig:` module parameter:
```yaml
- name: Create ConfigMap from local file
  delegate_to: localhost
  kubernetes.core.k8s:
    state: present
    kubeconfig: '{{ local_kubeconfig_yaml }}'
    definition:
      # ...
```

**Block with multiple tasks** - use `environment:` on the block:
```yaml
- name: Configure resources from localhost
  delegate_to: localhost
  environment:
    K8S_AUTH_KUBECONFIG: '{{ local_kubeconfig_yaml }}'
  block:
    - name: Create first resource
      kubernetes.core.k8s:
        # ...
    - name: Create second resource
      kubernetes.core.k8s:
        # ...
```

### Convention Summary

| Scenario | Approach |
|----------|----------|
| Play runs on cluster node | `environment: '{{ cluster_k8s_environment }}'` at play level |
| Single task from localhost | `kubeconfig:` parameter on the module |
| Block of tasks from localhost | `environment: K8S_AUTH_KUBECONFIG` on the block |

**Why two approaches for localhost?**
- Module parameter is explicit and self-contained for single tasks
- Environment variable avoids repetition when a block has multiple `kubernetes.core` tasks

## Benefits of Role-Based Structure

1. **Reusable**: Roles can be used across multiple environments and projects
2. **Testable**: Molecule framework enables automated role testing
3. **Maintainable**: Logic centralized in roles, not scattered across playbooks
4. **Clear dependencies**: Declared in `meta/main.yaml`
5. **Minimal inventory files**: Only connection params, secrets, and overrides
6. **Self-documenting**: Role structure makes organization obvious

## Testing Roles

Roles can be tested with Molecule:

```bash
cd ansible/roles/postgres
uvx molecule test           # Full test cycle
uvx molecule converge       # Deploy only
uvx molecule verify         # Run verification tests
```

See individual role `molecule/` directories for test configuration.
