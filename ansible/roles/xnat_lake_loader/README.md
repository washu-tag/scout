# xnat_lake_loader

Copies XNAT into the lake: installs the XNAT data contract in XNAT's database, then deploys the
loader. What the loader does, how to check on it and its settings are in
`docs/source/operate/xnat-lake.md`.

Runs from `playbooks/xnat.yaml` after the `xnat` role (`make install-xnat`), so wherever `enable_xnat`
is true.

## What it needs

| Inventory variable | Meaning |
|---|---|
| `xnat_lake_reader_password` | Vault-encrypted password of the read-only database role (`scout_reader`) the loader signs in with. The `xnat` role declares the role on XNAT's Postgres cluster. |

Also re-run `make install-trino` (or `make all`) the first time it deploys: the loader registers its
tables through `trino-rw`, and the row filters for the `research` and `access` schemas ship with the OPA
policy, which that target deploys too.

## What it does

1. **Contract.** Releases the loader's chart in XNAT's namespace with only its contract Job, which
   creates the contract views as XNAT's database owner, grants them to the reader, and checks as the
   reader that it can read nothing else. A failed check fails the deploy.
2. **Reader credentials.** Copies the reader's Secret to the loader's namespace. The owner's
   credentials never leave XNAT's namespace.
3. **Archive.** Looks up the volume behind XNAT's archive claim and mounts the same storage
   read-only in the loader: the same folder on the same node (the loader is then pinned to that
   node), or the same NFS export. For other storage, create a read-only claim in the loader's
   namespace and set `xnat_lake_loader_archive_volume` to it.
4. **Loader.** Releases the worker next to the lake's other writers. It creates its own Temporal
   schedules.

## Removing it

It deploys with XNAT and has no switch of its own. To remove it by hand:
`helm -n <extractor namespace> uninstall xnat-lake-loader`, `helm -n <xnat namespace> uninstall
xnat-data-contract`, delete the two Temporal schedules (`xnat-lake-incremental`,
`xnat-lake-reconcile`), and drop the `scout` schema and the reader role from XNAT's database.
