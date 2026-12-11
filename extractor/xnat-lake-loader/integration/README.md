# XNAT lake loader integration test

Runs the loader against a real XNAT, and reads what it wrote through Trino with the repo's OPA policy.
It needs Docker and nothing outside this repo. The unit tests (`uv run --extra test pytest` in the
package) do not run it. CI runs it in the `xnat-lake-loader-integration` job when the loader or the
Trino policy changes.

```shell
./run.sh          # bring the stack up, run the tests, remove the stack
./run.sh --keep   # leave the stack up afterwards
```

A run takes about three and a half minutes on an arm64 laptop: two for XNAT to start (its image is
published for amd64 only, so it is emulated there) and one for the tests. The first run also pulls
about 5 GB of images and builds the loader's.

## What runs

`docker-compose.yml` starts, as project `xnat-lake-it`:

| Service | Image | Role |
|---|---|---|
| `xnat`, `db` | `ghcr.io/nrgxnat/xnat:1.10.2.1`, `postgres:18-alpine` | The XNAT release Scout deploys, and its database, which also holds the loader's own records. |
| `trino-rw` | `trinodb/trino:484` | Trino with no access control, as Scout's write-capable Trino: registers the tables, and reads every row for the tests. |
| `trino`, `opa` | `trinodb/trino:484`, `openpolicyagent/opa:1.21.4` | Trino behind OPA, which loads `helm/scout-opa/files/*.rego` from this checkout and the users in `opa/data.json`. |
| `tests` | built from `../Dockerfile` | The loader's image. The tests run in it, with XNAT's archive mounted read-only at XNAT's own path and XNAT's group. |

`fixture.py` builds a small synthetic XNAT through its REST API: six projects (public, protected and
private), ten subjects, 21 image sessions of two modalities with generated DICOM files, shares, a
session with no Study Instance UID, two sessions that share one UID, and users in each project role.

`harness.py` runs a sync in-process: the steps of `XnatLakeSyncWorkflow` in its order, on a `Loader`
wired as the worker's activities wire it, with a `DeltaSink`, a `PostgresState` and the loader's own
table registration. Temporal is not part of this test; the workflow has unit tests.

## What it checks

`test_xnat_lake.py`, in order, each test building on the ones before:

1. The contract installs as XNAT's database owner and `contract check` passes as a reader role that
   was created with no privileges.
2. A first sync copies every subject, session, scan, header, project and share: row counts equal
   XNAT's.
3. One change of each kind made in XNAT reaches the lake on the next incremental run: a scan edited,
   added and deleted; a session shared, unshared, relabeled, deleted, created and moved to another
   project; a member added and removed; a project made public; a file added to a scan.
4. Each user reads through Trino and OPA exactly what XNAT lets them read: sessions and shares
   against XNAT's own access function, subjects and projects against its REST API. A user OPA has no
   record of is refused, and so is a user's read of a table's metadata tables.
5. A reconcile run removes a session deleted in XNAT and changes nothing else, a second reconcile
   finds no drift, and an incremental run with nothing to do writes nothing.
6. With the table-registering Trino unreachable, an incremental run still loads a change, and a
   reconcile run fails.

With `--keep`, XNAT is at <http://localhost:18640> (`admin` / `admin`) and the Trino behind OPA at
`localhost:18641`. Running `./run.sh` again starts from an empty stack. To remove a kept stack:
`docker compose down --volumes`.
