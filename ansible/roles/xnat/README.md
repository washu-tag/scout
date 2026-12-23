# xnat role

Deploys [XNAT](https://www.xnat.org/) (`ghcr.io/nrgxnat/xnat`) into Scout with one
or more plugins, behind oauth2-proxy, using the off-the-shelf
`xnat-openid-auth-plugin` for Keycloak SSO. Optional and **disabled by default**
(`enable_xnat: false`).

When `enable_xnat` is false the playbook end_plays before this role runs, so
nothing XNAT is created — and the Keycloak realm omits the `xnat` client and the
`xnat-access` role (gated on the realm's `enableXnat` value in
`helm/keycloak-config-cli/files/scout-realm.json`).

XNAT site roles (`Administrator`, plugin roles) follow Keycloak groups through the
`xnat_role_reconciler` role, which this playbook runs after XNAT (ADR 0044).

> **Toggle-off caveat:** flipping `enable_xnat` from true back to false leaves
> the `xnat` Keycloak client and its `xnat-access` role in Keycloak
> (keycloak-config-cli runs in no-delete mode). Deleting the client by hand
> orphans provisioned XNAT users. The toggle does remove the grant of
> `xnat-access` from the Keycloak groups `/scout-user` and `/scout-admin`, so
> Keycloak sign-in to an XNAT that still runs is refused. The Keycloak client
> `xnat_role_reconciler_svc` (the XNAT role reconciler's service account, with the
> realm-management role `view-users`) also stays until it is deleted by hand.

> **Authorization note:** oauth2-proxy admits approved Scout users at the edge,
> and the openid plugin then requires the `xnat-access` client role, both at
> browser sign-in and for bearer tokens. A user without it is refused and gets
> no XNAT account. The check runs only at sign-in: removing the role doesn't end
> an XNAT session the user already has, which ends only after
> `keycloak_token_lifespan` of inactivity (8 hours by default, via `sessionTimeout`
> in `prefs-override.ini`), and XNAT alias tokens they have already created keep
> working until they expire. ADR 0026 records the earlier posture, when the role
> was not enforced.
>
> Requests to `/data/`, `/REST/` and `/xapi/` whose `Authorization` headers are all
> bearer tokens skip oauth2-proxy, which doesn't accept bearer tokens, and go straight
> to XNAT with their cookies removed (the `xnat-bearer` IngressRoute), so XNAT
> authenticates them by the token alone. Desktop tools such as XNAT Workstation, and
> scripts, sign in through the realm's public `xnat-tools` client and call XNAT this way.
> Their tokens name XNAT twice in `aud`, as `xnat` and as `https://xnat.<server_hostname>`,
> so a desktop tool can check that a token is for this XNAT before it sends it. The plugin
> checks the `xnat` audience and the `xnat-access` role, and creates the user's XNAT
> account on their first request, as browser sign-in does. Only the `scout-user` group
> grants `xnat-access`, and it also grants the edge's `oauth2-proxy-user`, so a
> bearer request meets at least the edge's bar. The same route also serves the public
> `/.well-known/oauth-protected-resource` document, from which the Workstation learns
> the realm and its client ID; the openid plugin publishes it.

## How it deploys

1. **Chart**: the upstream chart is published as an OCI artifact
   (`oci://ghcr.io/nrgxnat/charts/xnat`, `xnat_chart_oci_ref`),
   pinned to `xnat_chart_version` (`group_vars/all/versions.yaml`). Helm pulls it
   directly from GHCR on the jump node — the `deploy_helm_chart` wrapper delegates
   to localhost for `oci://` refs. (Dev override: set `xnat_chart_path` to a local
   chart dir to deploy unpublished edits.)
2. **Secrets** (`create_secrets.yaml`): all Secrets are created by Ansible and
   referenced by name in the templated values — the chart owns no Secrets. This
   includes the first-boot `xnat-prefs-init`, the every-boot `xnat-prefs-override`
   (which pins the session timeout to the Scout SSO lifetime and the
   [mail](#mail) settings, and holds any [DICOM file name](#dicom-file-names)
   settings and other [preferences](#preferences) from inventory), the database
   credentials, per-plugin config Secrets, and any Pattern-A jar Secrets.
3. **Database** (`postgres.yaml`): XNAT's own CNPG cluster, outside the Helm
   release. See [Database](#database).
4. **Values** (`templates/values.yaml.j2`): templated from inventory, including
   the generated `plugins` / `authplugins` / `extraConfig` / `extraVolumes` blocks
   derived from `xnat_plugins_all`. The role writes no `initContainers` of its
   own — the chart renders one per plugin from the `plugins` map.
5. **Helm install** via the shared `deploy_helm_chart` wrapper, with a 20-minute
   `--wait` to cover Hibernate's first-boot DDL.
6. **Launchpad chip**: the `xnat-launchpad` ConfigMap puts XNAT in the launchpad's
   Research section, titled `xnat_site_name` and described by
   `xnat_launchpad_description`. Only users holding the Keycloak realm role
   `legacy-xnat` see it (the keycloak role's `keycloak_legacy_xnat_groups`), and only
   users with `xnat-access` can get in.

## Resources

The `xnat` container requests 500m CPU and 2Gi of memory and has no limits, which
suits development. Size production in inventory with `xnat_resources`, merged over
`xnat_resources_default`. XNAT's image caps its heap at 66% of the container's memory
limit (`-XX:MaxRAMPercentage=66.0`), or of the node's memory when there is no limit, so
give production a memory limit, and requests near what XNAT uses (`kubectl top pod
xnat-0 -n xnat`):

```yaml
xnat_resources:
  requests:
    cpu: 4
    memory: 32Gi
  limits:
    memory: 48Gi
```

## Database

XNAT uses its own CloudNativePG cluster, `xnat-postgres`, separate from Scout's
shared one; the chart's bundled database is turned off. It runs Scout's pinned
Postgres image (`postgres_image_tag`). The role defaults are sized for dev; size
prod in inventory with `xnat_postgres_storage_size`, `xnat_postgres_storage_class`
(default `xnat_storage_class`), `xnat_postgres_resources` (merged over
`xnat_postgres_resources_default`), `xnat_postgres_parameters` (replaces the
default dict) and `xnat_postgres_instances`. `inventory.example.yaml` has a
starting point. Set the storage size generously: local-path volumes can't be
enlarged later.

Each XNAT replica opens up to 40 database connections, so keep `max_connections`
above 40 × `xnat_replica_count` with some headroom. The database's metrics appear
on Grafana's CloudNativePG dashboard (namespace `xnat`).

An XNAT deployed with the chart's bundled database has to be wiped or migrated
before it moves to this one, because Helm deletes the bundled cluster on upgrade.
The role stops with the wipe steps if it finds one.

### Migrating the chart's database

To keep the data, hand the existing cluster to the role instead of wiping it:

1. Stop XNAT (`kubectl -n xnat scale statefulset xnat --replicas=0`) and back up
   the database: `pg_dump`, or hibernate the cluster (annotation
   `cnpg.io/hibernation=on`), copy its volume, and remove the annotation.
2. Take the cluster out of the Helm release so the next upgrade keeps it and the
   role's check passes: annotate the `xnat-postgres` Cluster and the chart's
   `xnat-postgres-app-credentials` Secret with `helm.sh/resource-policy=keep`, and
   remove the Cluster's `app.kubernetes.io/managed-by` label and its
   `meta.helm.sh/release-name` and `meta.helm.sh/release-namespace` annotations.
3. Upgrade Postgres in place to the major version of `postgres_image_tag`
   (CloudNativePG 1.26 or later). The upgrade needs the old and new images built
   on the same OS, and the chart's image is older, so first set the Cluster's
   `spec.imageName` to a Postgres image of the current major version on the same
   OS as `postgres_image_tag` (for example `15.20-system-trixie` before
   `18.3-system-trixie`) and wait for the cluster to be healthy. Then set it to
   `postgres_image:postgres_image_tag`.
4. Run `make install-xnat`. The role applies its spec to the cluster, with
   credentials in `xnat-postgres-credentials` (the same `xnat_postgres_password`),
   and brings XNAT back.

The chart's `xnat-postgres-app-credentials` Secret is unused afterwards and can be
deleted.

## Plugins

`xnat_plugins` (set in inventory) is **additive** over the role's
`xnat_plugins_default` (which carries the required `openid` plugin):

```
xnat_plugins_all = xnat_plugins_default + xnat_plugins
```

So you list only *your* plugins; the openid plugin is never repeated and can't
be accidentally dropped.

Each plugin entry:

```yaml
- name: my-plugin            # init-container name + Secret name suffix
  target: my-plugin.jar      # filename written into the plugins dir
  source:
    type: coordinates        # file | url | coordinates | s3 | image
    # type: file        -> secret: {name, key, from_file}   (from_file = jar path on the control node)
    # type: url         -> url: https://...
    # type: coordinates -> coordinates: <Maven -Dartifact coord>, plus optional repo_url
    # type: s3          -> s3_uri: s3://bucket/key.jar       (private bucket; see below)
    # type: image       -> repository, tag                       (chart-native plugins: map; no installer)
    # Maven -Dartifact format: groupId:artifactId:version[:packaging[:classifier]]
    # (a `-xpl.jar` is packaging `jar` + classifier `xpl`, hence `...:jar:xpl`).
    coordinates: org.example:my-xnat-plugin:1.2.3:jar:xpl
    # repo_url is OPTIONAL -- omit it for artifacts on Maven Central. Set it only
    # when the artifact lives elsewhere (e.g. the openid plugin in jfrog). It is
    # passed through as the chart's plugins.<name>.mavenUrl; air-gapped deploys
    # mirror ALL resolution through the Nexus group regardless.
    repo_url: https://repo.example.org/releases/
  config:                       # optional; one or more property files
    - mechanism: authplugins    # authplugins | file | extraConfig
      # authplugins: provider, entry (-> Secret xnat-plugin-<entry>), properties{}
      #              chart mounts it at config/auth/<provider>-provider.properties
      # file:        dest (path under /data/xnat/home/), properties{}
      # extraConfig: properties{} merged into xnat-conf.properties
      provider: openid
      entry: keycloak
      properties:
        some.key: value
  prefs:                        # optional; see "Preferences"
    my-plugin:                  # the plugin's preference tool ID
      somePreference: value
```

### Plugin delivery

Every source type goes into the chart's native `plugins:` map, and the chart
renders the init container: a stock curl image for `url` / `coordinates` / `file`
(it resolves the coordinate to a URL at render time, so the exact artifact is
visible in `helm template`), the AWS CLI for `s3` on a connected cluster, and the
plugin's own image for `image`. Jars are installed exactly as published — nothing
is unpacked or repackaged.

### Plugins from a private S3 bucket

```yaml
# all.vars
xnat_plugins:
  - name: my-plugin
    target: my-plugin.jar
    source:
      type: s3
      s3_uri: s3://my-bucket/plugins/my-plugin-1.0.0.jar
xnat_plugin_s3_region: us-east-2
xnat_plugin_s3_access_key_id: <vault-encrypted>
xnat_plugin_s3_secret_access_key: <vault-encrypted>
```

The entry is the same on every site; the role picks the route (ADR 0040):

- **Connected:** the keys go into the Secret `xnat-s3-plugin-credentials`, and the
  chart's installer downloads the jar from S3 at each pod start. This can't be
  combined with `xnat_dev_war` / `xnat_dev_plugins`, which need the chart's one S3
  setting for MinIO.
- **Air-gapped** (`package_proxy_mode: nexus`): `make install-staging` copies the
  jar into the Nexus raw repo `xnat-plugins` at `<bucket>/<key>`, unless it is
  already there, and the cluster installs it from that URL. Run it before the XNAT
  deploy, which fails early, naming the plugin, if the jar isn't in Nexus.

Publish each new build under a new key, e.g. with the version in it. An air-gapped
site keeps the first copy it made, so to replace a bad one, delete it from the
`xnat-plugins` repo and re-run `make install-staging`.

Because nothing rewrites the plugins' bundled logback configs any more, plugin
logs reach `kubectl logs` only if XNAT itself is told to log to the console: set
`XNAT_LOG_CONSOLE=plain` on the container (chart value `logConsole`). Without it,
plugin logs go to files under `$XNAT_HOME/logs` where nothing collects them.

### Air-gapped notes

- **coordinates** (Pattern D) is the air-gap-correct path: jars resolve through
  the Nexus maven proxy (`maven_proxy_url`), no egress. The role passes that URL
  as the chart's `plugins.<name>.mavenUrl` and names the staging CA Secret via
  `pluginInstaller.caCertSecret` (per ADR-0016) so the fetch trusts Nexus's
  self-signed HTTPS. Release versions only — a `-SNAPSHOT` coordinate is rejected
  at render time, since resolving one needs `maven-metadata.xml`.
- **s3** installs from the copy `make install-staging` puts in Nexus; see above.
- **url** needs egress today, so on air-gapped clusters use coordinates, image or
  file instead. The chart can rewrite url plugins onto a mirror
  (`pluginRepository.baseUrl` replaces a matching prefix, e.g. `https://github.com`),
  but Scout's Nexus defines Maven repositories only — a `raw` proxy of the upstream
  host would have to be added to the nexus role first. See ADR 0027.
- **image** pulls through Harbor like every other Scout image.

## Testing an unreleased WAR / plugins

To test an unreleased XNAT WAR or plugin build against a dev cluster without
publishing a custom image, set local paths in inventory:

```yaml
xnat_dev_war: /path/to/xnat-web-<ver>.war   # optional
xnat_dev_plugins:                            # optional
  - /path/to/<plugin>.jar
```

`make install-xnat` then stages them into MinIO (a throwaway pod copies them in
and uploads them) and the chart's `dev-war` / `dev-plugins` init containers pull
them into the pod at start-up, using its S3 support pointed at MinIO; a
`kubectl rollout restart` picks up a re-staged build with no redeploy. A
side-loaded plugin overrides a declared one of the same filename — `dev-plugins`
runs after the per-plugin installs — so a local build of a plugin already in
`xnat_plugins` wins without editing that list. Requires in-cluster MinIO and a
base image whose JDK matches the WAR (override `xnat_image_tag` via `-e` — it's
pinned above inventory). Full guide:
[`docs/internal/xnat-develop-testing.md`](../../../docs/internal/xnat-develop-testing.md).

## Container service

XNAT's container-service defaults to a local Docker socket (`/var/run/docker.sock`),
which doesn't exist in the pod. Set `xnat_container_service: true` to run it on a
**Kubernetes backend** instead. That does two things:

1. **Chart** `containerService: true` — provisions the CS `Role`/`RoleBinding`s and
   mounts the ServiceAccount token, so CS can launch containers as k8s Jobs.
2. **Post-deploy** (`tasks/configure_cs.yaml`, run by `make install-xnat`) —
   idempotently registers a `DockerServer` with `backend: kubernetes` via XNAT's
   REST API (a `GET` check makes re-runs a no-op). This is what stops the
   docker-socket lookup.

> **Storage / scheduling:** CS Job pods co-mount the `xnat-archive` / `xnat-build`
> PVCs with XNAT. With `ReadWriteOnce` local-path this works without a nodeSelector —
> the PVs' node affinity auto-schedules the Jobs onto XNAT's node, and RWO allows
> multiple pods on one node — but it confines all CS work to that single node (GPU
> CS jobs can't reach a separate GPU node). Only if CS Jobs must spread across nodes
> (or run on a different node than XNAT) do you need **ReadWriteMany** archive/build
> (NFS/beegfs), plus `xnat_cs_swarm_constraints` / `xnat_cs_kubernetes_tolerations`
> to place them.

## Multiple replicas

`replicaCount` is 1. If you scale up, the role has already patched a **Traefik
sticky-session cookie** onto the XNAT Service (deploy.yaml) — without it, the
session-based login bounces between pods and you get kicked back to the launchpad.
A real multi-replica deployment also needs **RWX** `archive`/`build` storage (see
the Container service note); on RWO local-path all replicas pin to one node.

For multi-node **message/event** testing, set `xnat_dev_activemq: true` — the role
deploys a standalone ActiveMQ Artemis broker and points every replica at it via
`spring.activemq.*`, so cluster events share one queue instead of each pod's
embedded broker. Dev/test only (one ephemeral broker, no HA/persistence). See the
runbook (`docs/internal/xnat-develop-testing.md`) for how to inspect delivery.

## Mail

XNAT's outbound email is off by default (`xnat_smtp_enabled: false`). Inside
Scout, what it sends is redundant or handled elsewhere:

- Account welcome emails, and new-user emails to XNAT administrators: Scout's
  approval emails already tell administrators about a new user, and the user
  about their approval.
- Error emails: Scout alerts its operators through Grafana.
- Project access-request and invitation emails from XNAT's own interface, and
  plugin emails: Scout's in-app notifications (ADR 0043) are its channel for
  notices to users.

`smtpEnabled` is in `prefs-override.ini`, so XNAT applies it on every restart
and an existing site follows the variable on its next deploy. With
`xnat_smtp_enabled: true`, XNAT sends through Scout's shared relay (MailHog in
dev, `xnat_smtp_host`/`_port` for an org relay), the same pattern as Keycloak and
Grafana. The host and port are in `prefs-override.ini` too, so a site that turns
mail on later, or changes relay, gets them without a reinstall. XNAT sends from
`xnat_admin_email`, so set a real address. The chart's bundled bokysan/postfix
subchart is disabled (`mail.enabled: false` in `values.yaml.j2`), so no per-XNAT
mail server runs.

> SMTP is configured in the `[notifications]` section with flat keys
> (`smtpEnabled`, `smtpHostname`, `smtpPort`, …), per XNAT's
> `NotificationsPreferences`, not a `smtpServer` map in `[siteConfig]`. The role
> sets only those three; set others, such as SMTP authentication, with
> [`xnat_prefs`](#preferences).

## DICOM receivers

`xnat_dicom_scp_receivers` declares XNAT's DICOM C-STORE receivers. After each
deploy, `tasks/configure_dicom_scp.yaml` makes every listed receiver match its
entry through XNAT's `/xapi/dicomscp` API, keyed on AE title + port: it creates a
missing one and updates only the fields that differ. Receivers you don't list are
left alone. The enabled receivers' ports are exposed on the `xnat-dicom-scp`
Service (`xnat_dicom_scp_service_type`, NodePort by default).

The default lists the `XNAT:8104` receiver that XNAT creates on first boot, so it
changes nothing. To turn that receiver off and add others:

```yaml
xnat_dicom_scp_receivers:
  - {ae_title: XNAT, port: 8104, enabled: false}
  - ae_title: MYAE
    port: 8105
    settings:                       # any other field of the /xapi/dicomscp API
      identifier: myObjectIdentifier
      customProcessing: true
```

## Site-wide anonymization

`xnat_site_anon_script_file` names a file holding XNAT's site-wide DicomEdit
script, which XNAT applies to every DICOM import, and `xnat_site_anon_enabled`
turns it on or off. After each deploy, `tasks/configure_site_anon.yaml` compares
them with XNAT's `/xapi/anonymize/settings` and writes only what differs. Either
one left unset keeps XNAT's current value, so by default the role changes nothing.

The file is read on the machine that runs Ansible. A relative path starts from the
directory that holds the inventory file; if the inventory is a symlink, from the
directory of the file it links to. A path that names no file fails the deploy
before anything is installed.

```yaml
xnat_site_anon_enabled: true
xnat_site_anon_script_file: ../../de-script/site-anon.das
```

## DICOM file names

XNAT names each DICOM file it receives from its `dicomFileNameTemplate`
preference, filled in from the file as received, before anonymization. XNAT's
default template starts with `${StudyInstanceUID}`, so a site whose anonymization
script replaces UIDs still stores the original Study Instance UID in every file
name. Such a site should set a template that keeps UIDs out of file names.

`xnat_dicom_file_name_template` sets the template, and
`xnat_use_sop_instance_uid_to_identify_dicom` sets
`useSopInstanceUidToUniquelyIdentifyDicom`. XNAT's
[DICOM Instance File Naming and Uniqueness](https://wiki.xnat.org/documentation/dicom-instance-file-naming-and-uniqueness)
page explains both, including the template syntax and why to identify files by
SOP Instance UID before changing the template.

```yaml
xnat_dicom_file_name_template: '${SeriesNumber}-${InstanceNumber}-${HashSOPClassUIDWithSOPInstanceUID}'
xnat_use_sop_instance_uid_to_identify_dicom: true
```

Both go in `prefs-override.ini`, so XNAT applies them on every restart. Unset,
they're left out and XNAT keeps its own values. XNAT stores what it applies, so
unsetting a variable later keeps the last value rather than restoring XNAT's
default. The role doesn't check the template; XNAT fails to start if it names a
tag that isn't a DICOM keyword.

## Preferences

`xnat_prefs` sets XNAT's own preferences, and a plugin entry's `prefs` sets
that plugin's. Both map a preference tool ID, such as `siteConfig`, to
preference names and values. A list or mapping is written as JSON, as XNAT's
own list and map preferences expect. For a preference that holds one item per
line, use a multi-line string (`|`).

```yaml
xnat_prefs:
  siteConfig:
    userRegistration: false
```

They go in `prefs-override.ini`, so XNAT applies them on every restart and
reverts a change made in XNAT's UI. They win over the preferences the role sets
itself. Removing one later keeps the last value XNAT applied.

## Environment variables

`xnat_extra_env` adds environment variables to the XNAT container, as
Kubernetes env entries. A `valueFrom` names a Secret or ConfigMap in XNAT's
namespace. For example, the time zone XNAT and its plugins use for local
times:

```yaml
xnat_extra_env:
  - name: TZ
    value: America/Chicago
```

XNAT stores times without a zone, so changing `TZ` on a running site shifts the
times it shows for everything stored before the change.

## Launchpad notices from plugins

A plugin that puts notices in the launchpad's Activity bell (ADR 0043) sends them
as its own Keycloak client. Each `xnat_notice_senders` entry creates that client,
whose service account can only send notices, registers it with the launchpad, and
gives XNAT the client's secret in an environment variable. A `client_id` has at
most 54 characters:

```yaml
xnat_notice_senders:
  - client_id: xnat-my-plugin
    client_secret: <vault-encrypted>
    secret_env: MY_PLUGIN_LAUNCHPAD_CLIENT_SECRET
    display_name: My Plugin
    subdomain: xnat           # optional; the default
    path_prefixes: [/]        # optional; the default
    categories: [job-finished]
```

`display_name`, `subdomain`, `path_prefixes` and `categories` are the
registration's fields in
[Send Notices to the Scout Launchpad](../../../docs/source/customize/launchpad-notifications.md).
The plugin's own [preferences](#preferences) tell it where to send: the launchpad
at `http://launchpad.{{ launchpad_namespace }}.svc.cluster.local:3000`, and
Keycloak's token endpoint at `{{ keycloak_oidc_token_url }}`. Inventory can use
both as written.

The launchpad shows notices only with `enable_notifications`. Removing an entry
leaves its client and registration in place; deleting its `<client_id>-notices`
ConfigMap stops its notices.

## Key variables

See `defaults/main.yaml`. Commonly set in inventory: `enable_xnat`,
`keycloak_xnat_client_secret`, `xnat_postgres_password`, `xnat_admin_password`,
`xnat_site_name`, `xnat_launchpad_description`, `xnat_site_id`, `xnat_admin_email`,
`xnat_smtp_host`, `xnat_plugins`, `xnat_prefs`, `xnat_extra_env`, `xnat_notice_senders`,
`xnat_dicom_scp_receivers`, `xnat_site_anon_script_file`, `xnat_resources`, and the
`xnat_postgres_*` sizing variables. Chart and image versions are pinned in
`group_vars/all/versions.yaml`.

Startup and readiness use the unauthenticated `/xapi/siteConfig/buildInfo`
endpoint; liveness checks the TCP listener.

`keycloak_xnat_client_secret`, `xnat_postgres_password`, and
`xnat_admin_password` are **required** when `enable_xnat` is true; the role
fails the deploy if any is unset. `xnat_admin_password` seeds XNAT's `admin`
account at first boot (`[system] defaultAdminPassword`), so the default
`admin:admin` never survives a fresh deployment.

XNAT's native startup encodes plaintext passwords. In XNAT 1.10.1, its
[startup migration](https://github.com/NrgXnat/xnat/blob/1.10.1/xnat-web/src/main/java/org/nrg/xnat/initialization/tasks/EncryptXnatPasswords.java#L39-L54)
skips values that resemble existing hashes. The role rejects those plaintext
shapes before deployment: exactly 64 hexadecimal characters, optionally followed
by a braced 64-character alphanumeric salt, or a `{id}` prefix whose ID matches
`[A-z0-9-]{3,7}`. This includes `{bcrypt}`. The `[A-z]` range deliberately mirrors
upstream, including the ASCII punctuation between `Z` and `a`. These shapes do
not prove a value is encoded; XNAT's heuristic can misinterpret a plaintext
password. Choose a different plaintext password rather than supplying a hash.

`xnat_admin_password` is also the plaintext credential used for administrative
API access. Validation runs on every deployment, including initialized sites.
If an initialized site uses a rejected password, rotate it through XNAT's admin
UI or REST API and update inventory to match before rerunning provisioning.
Editing the first-boot seed does not rotate the existing administrator account.

After each deploy the role gives `admin` XNAT's `non_expiring` role when it lacks
it. XNAT expires local passwords, by default a year after they are set, and then
redirects the account's API calls to its change-password page, which would stop
the role's own calls. An `admin` whose password has already expired gets the same
redirect, so change its password in XNAT before the deploy.

> **Set `enable_xnat` AND `xnat_plugins` in `all.vars`, not a cluster group.** In
> air-gapped deployments the staging Nexus role derives one `scout-maven` Maven
> proxy per distinct coordinate-plugin `repo_url` (from the shared plugin list,
> including the openid default), gated on `enable_xnat`. The staging host does not
> inherit `k3s_cluster` group vars, so scoping either there leaves the proxies out
> of the group and the affected init container can't resolve its plugin
> (`CrashLoopBackOff`). Because the proxies are built from `xnat_plugins`,
> **re-run `make install-staging` after changing that list** before the XNAT
> deploy; the deploy's air-gapped preflight fails with guidance otherwise. The
> XNAT secrets/site config remain cluster-scoped.
