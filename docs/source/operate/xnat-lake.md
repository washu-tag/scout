(xnat_lake_ref)=
# XNAT Lake Loader

The XNAT lake loader copies an XNAT's catalog into Scout's lake and keeps the copy current: its
projects, subjects, image sessions and scans, the DICOM header of each series, and who may read what.
The tables it writes are described in {ref}`Research Tables <research_tables_ref>`. XNAT stays the
record. The copy can be thrown away and rebuilt.

## How it reads XNAT

The loader reads XNAT's PostgreSQL database, and only through the **data contract**: a set of views in
a schema named `scout`, which are the one place that knows XNAT's table layout. It signs in as a
read-only role that has been granted the views and nothing else. Two things have to exist in XNAT's
database before the loader starts, and both belong to whoever deploys XNAT:

1. **The reader role.** A login role (by default `scout_reader`) with no privileges of its own.
2. **The contract.** Installed by a Job from the loader's chart (`contract.install`), which runs as
   XNAT's database owner on every install and upgrade. It creates or replaces the views, grants them to
   the reader, and then signs in as the reader to check that the contract is readable and XNAT's own
   tables are not. A failed check fails the Job. On RDS, the owner can sign in with an RDS IAM token
   instead of a password (the chart's `contract.ownerIamUser`, below).

The loader refuses to run against a contract version other than the one it was built for, so upgrade
the contract and the loader together.

For DICOM headers the loader reads one file of each series from XNAT's archive, which must be mounted
read-only in the loader's pod at the same path XNAT uses for it. The pod has to run as a user or group
that can read XNAT's files.

## Deploying it

The loader deploys with XNAT: wherever `enable_xnat` is true. It needs one more secret in the
inventory, with the other XNAT secrets: a vault-encrypted `xnat_lake_reader_password`. On a site that
already runs XNAT, add it and run `make install-trino`, which also deploys the access policy, and
`make install-xnat` (or `make all`). The XNAT deploy creates the reader role on XNAT's database, installs and checks the
contract, and deploys the loader with XNAT's archive mounted read-only. The first scheduled run loads
everything.

On an XNAT with a single database instance the loader reads the primary. Where XNAT's database has a
replica, set `xnat_lake_loader_xnat_db_host` to its read-only service.

## What runs, and when

One Temporal workflow, `XnatLakeSyncWorkflow` on task queue `xnat-lake-loader`, runs in three modes:

| Mode | What it does | When |
|---|---|---|
| `incremental` | Loads the sessions and subjects XNAT changed since the last run, including deletions, and refreshes projects and grants. | A schedule, every 5 minutes by default. |
| `reconcile` | Compares every session and subject with XNAT, removes what XNAT no longer has, then compacts the tables. Anything it changes is something the incremental runs missed. | A schedule, nightly by default. |
| `bulk` | Rewrites everything without comparing. | By hand. The first incremental run on an empty lake does this by itself. |

The worker creates both schedules (`xnat-lake-incremental`, `xnat-lake-reconcile`) when it starts and
keeps their timing in line with its settings. Pausing a schedule in Temporal survives worker restarts.

Only one run writes at a time. A scheduled incremental run that finds another run in progress ends at
once with the result `skipped`; a reconcile or bulk run waits for the running one to finish.

A run registers any table the catalog doesn't have yet, through the write-capable Trino. An
incremental run connects to that Trino only while a table is not yet recorded as registered, so it
keeps loading when that Trino is down. A reconcile or bulk run always checks, and registers again
anything the catalog has lost.

To start a run by hand:

```shell
kubectl exec -n temporal -i deployment/temporal-admintools -- temporal workflow start \
  --task-queue xnat-lake-loader \
  --type XnatLakeSyncWorkflow \
  --input '{"mode": "reconcile"}'
```

## How current the copy is

A change in XNAT reaches the lake on the next incremental run, so within the schedule's interval plus
the run's own time. That includes access: a user removed from a project in XNAT can still read that
project's rows in the lake until the next run.

XNAT stamps a change when it is saved, not when it is committed, so a run also re-reads the 10 minutes
before the newest change it has already loaded. It stops doing so once that newest change is itself
10 minutes old, and re-read rows that have not changed are not rewritten. On a quiet XNAT a run reads
the change feeds, finds nothing, and writes nothing.

## Checking on it

The loader keeps its own records in the ingest database, in schema `xnat_lake`, so they outlive
Temporal's workflow history:

| Table | Holds |
|---|---|
| `xnat_lake.runs` | One row per finished run: mode, status (`completed` or `failed`), start and finish times, and `stats`, the units read and the rows inserted, updated, deleted or rewritten per table. |
| `xnat_lake.watermarks` | Per feed, the newest XNAT change time already loaded. |
| `xnat_lake.lease` | The run that is writing now, if any. |
| `xnat_lake.registered_tables` | The lake tables last seen registered with the catalog. |

Useful questions to ask of `xnat_lake.runs`:

- **Is it running?** The newest `completed` row should be no older than a few schedule intervals.
- **Is it missing changes?** A `reconcile` row whose `stats` show inserted, updated or deleted rows
  found drift. Small numbers right after busy periods are changes that arrived between runs; numbers
  that persist night after night are not.

Every row in the lake also carries `loaded_at`, the time it was last written.

## Settings

| Environment variable | Default | Meaning |
|---|---|---|
| `XNAT_DB_HOST`, `XNAT_DB_PORT`, `XNAT_DB_NAME`, `XNAT_DB_USER`, `XNAT_DB_PASSWORD` | port `5432` | XNAT's database, as the reader role. Point it at a replica where there is one. |
| `XNAT_STATEMENT_TIMEOUT` | `300s` | Longest any one query may run on XNAT's database. |
| `XNAT_AUTH_METHOD`, `XNAT_AUTH_PROVIDER` | empty | The identity provider link (XNAT's auth method and provider ID, for example `openid` and `keycloak`) whose usernames grants are published under. Only accounts linked to it get grants. Left empty, grants are published under XNAT logins. |
| `DB_HOST`, `DB_PORT`, `DB_NAME`, `DB_USER`, `DB_PASSWORD` | port `5432` | The ingest database, for the loader's own records. |
| `DB_IAM_USER`, `XNAT_DB_IAM_USER` | empty | For RDS: a role to sign in as with an RDS IAM token, made for each connection, in place of the user and password, over verify-full TLS against `PGSSLROOTCERT` (default `/etc/rds/global-bundle.pem`). The pod's AWS role must allow `rds-db:connect` as the role. `DB_IAM_USER` is the state database's; only the contract Job reads `XNAT_DB_IAM_USER`, for the owner. |
| `LAKE_ROOT` | | Where the tables are written, for example `s3://lake/delta`. Object storage settings come from the standard `AWS_*` variables. |
| `TRINO_HOST`, `TRINO_PORT`, `TRINO_CATALOG` | port `8080`, catalog `delta` | The write-capable Trino, used to register the tables. Left empty, tables are not registered. |
| `TEMPORAL_ADDRESS`, `TEMPORAL_NAMESPACE`, `TASK_QUEUE` | | Temporal. |
| `INCREMENTAL_EVERY_SECONDS` | `300` | Interval of the incremental schedule. |
| `RECONCILE_CRON` | `0 8 * * *` | When the reconcile schedule runs (UTC). |
| `BATCH_UNITS` | `5000` | Sessions or subjects per batch. |
| `OVERLAP_MINUTES` | `10` | How far before the newest loaded change an incremental run re-reads, and for how long. |
| `PARSE_WORKERS` | `4` | Processes reading DICOM headers. |
| `VACUUM_RETENTION_HOURS` | `168` | How long replaced files are kept before the reconcile run removes them. |
