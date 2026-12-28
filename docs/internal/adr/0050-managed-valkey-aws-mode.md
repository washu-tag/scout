# ADR 0050: Managed Valkey (ElastiCache) in aws Mode

**Date**: 2026-12
**Status**: Proposed.
**Decision Owner**: TAG Team

## Context

ADR 0036 made the PostgreSQL tier mode-selected: self-hosted CNPG on-prem, managed RDS on aws. It left
**Valkey** (ADR 0013) self-hosted in both modes. The deploy base runs two Valkey releases:

- `valkey`: Superset's Celery broker and results, oauth2-proxy sessions, and Open WebUI websocket state.
  Persistent; never evicts.
- `valkey-cache`: Superset and report-viewer query caches. Evicts least-recently-used keys.

They are separate instances because eviction is configured per instance, and an evicting instance would
drop Celery's queue.

The reasons ADR 0036 gave for moving postgres off-cluster in aws apply equally to Valkey:

- **Operational burden.** Patching, node replacement, and failover are ours when self-hosted. On aws, the
  platform offers the same engine as a managed service.
- **Blast radius.** Valkey lives in the cluster it serves, so a namespace deletion, a node recycle, or a
  cutover revert takes it down with the apps. The data is ephemeral, so the cost is an outage rather than
  data loss.
- **No HA.** ADR 0013 accepted a single instance because the data is ephemeral. A single instance has no
  failover, so once async queries or reports use Celery, a node failure or node maintenance will stall
  them until Valkey is rescheduled.

Valkey is also simpler to move than postgres was: there is no data to migrate (ADR 0013).

ADR 0011 (Accepted) already anticipated this. Its Redis service-mode table lists an `external` mode,
"External Redis/ElastiCache", that Scout does not deploy. ADR 0013 moved the self-hosted default to
Valkey but left `external` unbuilt. This ADR builds it for the deploy base. The mode is selected by
`service_mode` (ADR 0035), as 0036 did for postgres, rather than by a separate `redis_mode`. There is an
endpoint for each instance, because the cache split came after ADR 0011.

## Decision

**1. Valkey is mode-selected: in-cluster on-prem, ElastiCache on aws.**

On-prem runs the two Valkey releases as today. On aws there is no in-cluster Valkey. Consumers use two
ElastiCache node-based replication groups (Valkey engine, cluster mode disabled) that match the two
releases and their eviction policies. Valkey becomes a mode-provided gate, as `postgres-ready` is: the
releases on-prem, an inert marker on aws. The cluster-vars in Decision 2 ship in an earlier release than
the aws gate, so a site can move to ElastiCache while the in-cluster releases still run.

**2. Consumers find Valkey through cluster-vars.**

Consumers currently hard-code the in-cluster Service names and the `redis://` scheme. These become a host
cluster-var for each instance plus a scheme cluster-var. On-prem, they resolve to the in-cluster Service
names and `redis`. On aws, they resolve to each replication group's primary endpoint, which follows
failover, and to `rediss`.

Superset's Celery side reads `REDIS_HOST` and `REDIS_PROTO` from `superset-env`, as it reads its database
host (ADR 0036). Over `rediss`, every Superset Valkey client sets `ssl_cert_reqs`, which Celery requires
for a `rediss://` URL.

**3. aws caches use TLS and per-user passwords.**

ElastiCache only allows authentication on caches with in-transit encryption, hence `rediss`. Each
replication group gets RBAC users that mirror the in-cluster ACL users, so existing credentials and the
fixed-name Secrets (ADR 0031) carry over. IAM authentication is out of scope; it could follow the RDS IAM
opt-in pattern later.

As with RDS, the site provisions the caches. Scout only consumes their endpoints and Secrets.

## Consequences

- **aws runs one more managed service**: RDS and ElastiCache.
- **aws gains HA.** The main cache can run a replica with automatic failover, so node failure and
  maintenance won't stall Superset's async work once it uses Celery. The query cache can stay a single
  node, since losing it only means a cold cache.
- **No AOF on aws.** ElastiCache does not offer Valkey's append-only file. The replica takes over AOF's
  job of keeping queued Celery work across the loss of a node. Replication is asynchronous, so writes made
  just before a failover can be lost. This is acceptable for the same reason ADR 0013 accepted a single
  instance: the data is ephemeral.
- **Cutover spans two releases.** On a release that has the cluster-vars but still runs the in-cluster
  releases, an aws site drains Superset's Celery workers and points the cluster-vars at ElastiCache. The
  query caches start cold. Until the next upgrade, rollback is flipping the vars back. Upgrading to the
  release with the aws gate then removes the in-cluster releases. After that, rollback means pinning the
  previous `scout-config` release, which brings the in-cluster Valkey back empty.
- **on-prem is unchanged at runtime.** It sets the new cluster-vars to the in-cluster values.
- **Valkey dashboards are empty on aws.** The exporters go away with the in-cluster releases. Wiring in
  ElastiCache's CloudWatch metrics is a follow-up under ADR 0038.
- **Contract changes**: the new cluster-vars go in `required-vars.txt`. The in-cluster Valkey Secrets and
  storage size become on-prem only. `required-secrets.md` documents the caches an aws site provides.

## Alternatives considered

- **Keep self-hosting Valkey on aws** (status quo): rejected for the same reasons ADR 0036 rejected
  self-hosted postgres on aws.
- **ElastiCache Serverless**: rejected. It only runs in cluster mode, which Celery's Redis transport does
  not support.
- **One replication group for both uses**: rejected. Eviction is per instance, so the cache's policy would
  evict Celery's queue.
- **Amazon MemoryDB**: rejected. It pays for durability that ephemeral data does not need.
- **ElastiCache with the Redis OSS engine**: rejected. It puts aws on a different engine from on-prem and
  reopens the licensing question ADR 0013 settled.
