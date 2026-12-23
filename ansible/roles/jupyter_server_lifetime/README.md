# jupyter_server_lifetime

Deploys the Jupyter server lifetime service (ADR 0052) from `helm/jupyter-server-lifetime` into `jupyter_namespace`. It stops each Code server at the time its user picked on the spawn page, sends bell notices an hour and fifteen minutes before and once it has stopped, and answers the launchpad's questions about the caller's own server.

Runs from `playbooks/jupyter.yaml` after the `jupyter` role, which registers the JupyterHub service `jupyter-server-lifetime` and creates its token Secret `jupyter-server-lifetime-hub-token`. With `jupyter_server_lifetime_enabled: false` the role removes the Helm release instead.

## Settings

| Variable | Default | Notes |
| --- | --- | --- |
| `jupyter_server_lifetime_enabled` | `true` | In `scout_common`, because the `jupyter` and `keycloak` roles read it too. The `keycloak` role adds the `jupyter-server-lifetime` audience to the launchpad's tokens when it is true, so run `make install-auth` after changing it. |
| `enable_notifications` | `false` | With the launchpad's notices on, the chart also ships the service's Keycloak client as a realm fragment with `sendNotifications`, the client's Secret `jupyter-server-lifetime-keycloak` (generated once and kept), and the sender registration. Without them, servers are stopped without notices. |
| `jupyter_server_lifetime_image_tag` | `latest` | Stamped at release. |
| `jupyter_server_lifetime_resources` | | Merged over `jupyter_server_lifetime_resources_default`. |
