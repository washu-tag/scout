# data_explorer

Deploys Data Explorer (`data-explorer/`, chart `helm/data-explorer`) when `enable_data_explorer`
is true, with `make install-data-explorer` or as part of `make all`, after XNAT. It needs
`enable_xnat`, since the app browses XNAT as the signed-in user.

## What it creates

In the `data-explorer` namespace:

- A `data_explorer` database and owner on the platform Postgres, for shared worklists and the
  download log, and the Secret `data-explorer-database` with its URL.
- The chart's release `data-explorer`: the app at `data-explorer.<server_hostname>`, its Keycloak
  client as a realm fragment that the fragment reconciler applies (ADR 0037), its launchpad chip
  and a deep-link ingress. The ingress goes through oauth2-proxy like Scout's other services, so
  only approved Scout users reach the app, and a NetworkPolicy admits only Traefik.

## Required

- `data_explorer_db_password`, in Ansible Vault.

## Settings

The defaults in `defaults/main.yaml` describe each one:

- `data_explorer_reports`: show a session's report from the lake, read in Trino as the signed-in
  user, when the user asks.
- `data_explorer_llm_url`, `data_explorer_llm_model`, `data_explorer_llm_api`: the language model
  that reads Find requests. Without one, Find reads them by keyword matching.
- `data_explorer_processing_launch`: let Data Explorer launch and cancel XNAT Container Service
  commands, and project owners set their defaults.
- `data_explorer_processing_commands`: the Container Service commands Data Explorer offers, by
  wrapper or command name; empty offers every command Container Service lists.
- `data_explorer_max_json_bytes`: the largest single XNAT answer the app reads, such as a page of
  a search or a project list; 24 MiB by default.
- `data_explorer_show_downloads`, `data_explorer_merge_inactive_subjects`,
  `data_explorer_resources`.

With `enable_notifications`, the app tells a project's owners in the launchpad bell when someone
asks to join the project, and tells that person when an owner approves or declines. Turning notices on or off takes `make install-data-explorer` as well as
`make install-launchpad`.

## Turning it on

Data Explorer shows XNAT's viewer in a frame, so `enable_data_explorer` also adds its host to the
sites that may frame XNAT (`traefik_sameorigin_frame_ancestors`). That setting belongs to XNAT,
so run `make install-xnat` as well as `make install-data-explorer`, or `make all`.

A site that ran Data Explorer as a `pluggable_apps` entry named `data-explorer`, in namespace
`data-explorer` with database `data_explorer`, can switch without losing worklists: delete the
entry rather than setting `state: absent`, which would uninstall the release, set
`data_explorer_db_password` to the entry's database password, and run the role. It upgrades the
same release in place, so the Keycloak client and its secret stay.

## Removing it

Set `enable_data_explorer` to false, which stops `make all` from installing it, then uninstall
the release and delete the namespace (`data-explorer/README.md`). The fragment reconciler removes
the Keycloak client once the fragment is gone. The database stays until you drop it.
