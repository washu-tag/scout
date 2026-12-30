# Required secrets (ADR 0031)

The `deploy/` base references Kubernetes Secrets by **fixed name only**, never their
values. A site materializes each one; how depends on the deployment mode:

- **Cloud** (AWS estates): the site's IaC (Terraform) writes the backing values to a
  secrets manager (AWS Secrets Manager under a site-chosen prefix, e.g. `/scout/*`),
  and External Secrets Operator pulls them in via a `ClusterSecretStore`. Values are
  never in git.
- **Air-gapped / on-prem**: the artifact renders the Secrets below (all but the
  optional `keycloak-client-secrets-site`) from `base/secrets-on-prem`, filling them
  from **one** site Secret, `scout-secret-values` in `flux-system`, whose keys are listed
  in `required-secret-values.txt`. By default the site keeps it SOPS-encrypted in its
  repo and Flux's kustomize-controller decrypts it (ADR 0031 §3); another backend can
  write the same Secret if it applies the same value rules. See
  [On-prem: the values Secret](#on-prem-the-values-secret).

Names and keys are the same in both modes; only materialization differs, **except the
object-store credentials**, which are mode-specific (see `scout-data` below). This is
the secret analog of `required-vars.txt`. Namespaces below are the base's logical ones
(`${scout_*_namespace}` etc.), resolved per site.

## scout-core (postgres / keycloak / valkey)
| secret | keys | consumed by |
| --- | --- | --- |
| `superuser-secret` | `username`, `password` | CNPG `Cluster.superuserSecret` (on-prem only; `username` is exactly `postgres`) |
| `cnpg-role-{hive,hive-readonly,keycloak,superset,extractor,temporal,report-viewer}` | `username`, `password` | CNPG managed roles (on-prem only; `username` equals the role name: `hive`, `hive_readonly`, `keycloak`, `superset`, `${postgres_user}`, `temporal`, `report_viewer`) |
| `keycloak-db-secret` | `username`, `password` | Keycloak CR datasource (= the keycloak role; plus `iam-username` = `keycloak_iam` under [RDS IAM auth](#rds-iam-database-auth-aws-opt-in)) |
| `keycloak-admin-secret` | `username`, `password` | Keycloak bootstrap admin + config-cli |
| `keycloak-client-secrets` | `oauth2_proxy`, `superset`, `superset_svc`, `jupyterhub`, `grafana`, `temporal`, `launchpad_client`, `minio`, `open_webui`, `report_viewer_svc`, `fragment_reconciler_svc`; `github_client_id`/`github_client_secret` (when `github.enabled`); `microsoft_client_id`/`microsoft_client_secret`/`microsoft_tenant_id` (when `microsoft.enabled`); `xnat` and `xnat_role_reconciler_svc` (when `enableXnat`) | config-cli realm import (`envFrom`; keys are the `$(env:...)` var-substitution names). `fragment_reconciler_svc` is also read pod-side by the fragment reconciler, which is the one key with a second consumer |
| `keycloak-client-secrets-site` | any keys a site IdP document names (`deploy/README.md`) | config-cli realm import, **optional**. Read before `keycloak-client-secrets`, which wins on a name clash, so don't reuse its key names |
| `valkey-auth` | `password`, `password-file` | Valkey chart + exporter |
| `valkey-cache-auth` | `password`, `password-file`, `report-viewer-password`, `superset-password` | cache Valkey chart + exporter (`password`/`password-file` for the default ACL user, one key per other ACL user) |
| `launchpad-keycloak-secret` | `client-secret` | launchpad OIDC login (pod-side; = the realm's `launchpad_client` value, not that key) |
| `launchpad-nextauth-secret` | `secret` | launchpad next-auth session signing (generate-once) |
| `launchpad-db-secret` | `url` | launchpad notices database, read only while `enable_notifications` is `"true"` (ADR 0043; plus `iam-url` under [RDS IAM auth](#rds-iam-database-auth-aws-opt-in)). A `postgresql://` URL that reaches Postgres directly, not a transaction pooler; on-prem it is `postgresql://launchpad:<launchpad_postgres_password>@${postgres_host}:${db_port}/launchpad?sslmode=no-verify` |
| `launchpad-db-owner` | `username`, `password` | on-prem only: the `launchpad-db-init` Job, which creates the `launchpad` role and database while `enable_notifications` is `"true"` (= the password in `launchpad-db-secret`) |
| `opa-bundle-writer` | `access-key`, `secret-key` | Keycloak OPA bundle publisher (on-prem: MinIO creds; aws: present with **empty** values, else they shadow IRSA) |
| `alb-oidc-keycloak` | `clientID`, `clientSecret` | aws only: ALB-native OIDC on launchpad (also in `${scout_analytics_namespace}` for superset, report-viewer and JupyterHub, and `${scout_extractor_namespace}` for the Temporal UI); the `oauth2-proxy` client |

## scout-data (minio / hive)
**Mode-specific.** Cloud uses AWS S3 + IRSA (no access-key Secrets); the MinIO-user
credential Secrets below exist only when the base runs its **in-cluster MinIO** (the
air-gapped storage mode). The cloud/air-gapped storage flip is tracked separately.

| secret | keys | consumed by |
| --- | --- | --- |
| `hive-metastore-secret` / `-readonly-secret` | `S3_SECRET_KEY`, `HIVE_METASTORE_PASSWORD` | hive-metastore Deployments (aws: `S3_SECRET_KEY` present but empty; `HIVE_METASTORE_PASSWORD` unused under [RDS IAM auth](#rds-iam-database-auth-aws-opt-in)) |
| `superuser-secret` | `username`, `password` | `hive-db-init` grant Job (both modes; aws = the RDS master; not read under [RDS IAM auth](#rds-iam-database-auth-aws-opt-in)) |
| `minio-scout-env-configuration` | `config.env` (root creds + region/OIDC) | MinIO `Tenant.configSecret` (in-cluster MinIO only) |
| `${s3_*}-creds` (lake r/w, loki-writer, opa-bundle r/w) | `CONSOLE_ACCESS_KEY`, `CONSOLE_SECRET_KEY` | `bootstrap-minio-iam` Job (in-cluster MinIO only) |

## scout-extractor (extractor / temporal / trino-rw)
| secret | keys | consumed by |
| --- | --- | --- |
| `s3-secret` | `AWS_ACCESS_KEY_ID`, `AWS_SECRET_ACCESS_KEY` | hl7log-extractor + hl7-transformer (lake-writer; cloud = IRSA instead) |
| `postgres-secret` | `DB_PASSWORD` (+ DB coords) | extractor datasource and hl7-transformer (= the extractor role; keep `DB_PASSWORD` under [RDS IAM auth](#rds-iam-database-auth-aws-opt-in)) |
| `temporal-db-secret` | `password` | Temporal server + schema Job (= the temporal CNPG role; not read under [RDS IAM auth](#rds-iam-database-auth-aws-opt-in)) |
| `temporal-web-oidc` | `client-secret` | Temporal UI OIDC login, both modes (= the realm's `temporal` value in `keycloak-client-secrets`) |
| `alb-oidc-keycloak` | `clientID`, `clientSecret` | aws only: ALB-native OIDC on the Temporal UI (see scout-core) |
| `trino-rw-s3` | `S3_ACCESS_KEY`, `S3_SECRET_KEY` | trino-rw (lake-writer; cloud = IRSA instead) |

## scout-analytics (superset / opa / trino-ro / report-viewer / jupyter)
| secret | keys | consumed by |
| --- | --- | --- |
| `trino-s3` | `S3_ACCESS_KEY`, `S3_SECRET_KEY` | trino-ro (lake-reader; cloud = IRSA instead) |
| `trino-authz-env` | `KEYSTORE_PASSWORD`, `INTERNAL_SHARED_SECRET` | trino-ro + cert-manager (generate-once) |
| `superset-env` | DB + Redis + OIDC client secrets + `SUPERSET_SECRET_KEY`; plus `DB_IAM_USER` under [RDS IAM auth](#rds-iam-database-auth-aws-opt-in) | superset server + dashboards |
| `superset-valkey-auth` | `REDIS_PASSWORD`, `VALKEY_CACHE_PASSWORD` | scout-dashboards import Job (`VALKEY_CACHE_PASSWORD` = the cache Valkey's `superset-password`; `superset-env` carries it too) |
| `opa-bundle-reader` | `AWS_ACCESS_KEY_ID`, `AWS_SECRET_ACCESS_KEY`, `AWS_REGION` | scout-opa bundle reader (on-prem only; aws = IRSA) |
| `report-viewer-env` | `database_url`, `trino_client_secret` | report-viewer (`secretEnv`): a `postgresql://` URL of the `report_viewer` database as the `report_viewer` role (on-prem `postgresql://report_viewer:<report_viewer_db_password>@${postgres_host}:${db_port}/report_viewer`), and the realm's `report_viewer_svc` value in `keycloak-client-secrets` |
| `report-viewer-valkey-auth` | `password` | report-viewer's query-result cache (= the cache Valkey's `report-viewer-password` in `valkey-cache-auth`) |
| `jupyterhub-secrets` | `clientSecret`, `metricsApiToken` | JupyterHub: `clientSecret` = the realm's `jupyterhub` value in `keycloak-client-secrets`; `metricsApiToken` = the hub's `prometheus` service token (generate-once, `openssl rand -hex 32`), which the monitoring stack's JupyterHub scrape presents |
| `alb-oidc-keycloak` | `clientID`, `clientSecret` | aws only: ALB-native OIDC on superset, report-viewer and JupyterHub (see scout-core) |

## kube-system (oauth2-proxy, on-prem only)
| secret | keys | consumed by |
| --- | --- | --- |
| `oauth2-proxy` | `client-id`, `client-secret`, `cookie-secret` | oauth2-proxy (cookie-secret generate-once) |
| `oauth2-proxy-redis` | `redis-password` | oauth2-proxy session store (= valkey password) |

## scout-monitoring (prometheus / loki / alloy / grafana, on-prem only)
All in `${prometheus_namespace}`. The aws mode set ships no monitoring.
| secret | keys | consumed by |
| --- | --- | --- |
| `grafana-admin-credentials` | `admin-user` (`admin`), `admin-password` | Grafana admin, used only by the sidecars' reload API calls (the login form is off) |
| `keycloak-grafana-client-secret` | `client-secret` | Grafana OIDC login (= the realm's `grafana` value in `keycloak-client-secrets`) |
| `grafana-ingest-db` | `password` | Grafana's `ingest-db` datasource, through `$__env{INGEST_DB_PASSWORD}` (= the extractor role, `postgres_password`) |
| `smtp-grafana` | `password` | Grafana SMTP, read only when a site turns SMTP on in `grafana-site-values` (`deploy/README.md`); empty unless `grafana_smtp_password` is set |
| `grafana-trusted-ca` | `ca.crt` | **Optional**, site-made: the CA Grafana trusts for Keycloak's URL when a site sets `tls_client_ca` (`deploy/README.md`) |
| `loki-secrets` | `AWS_ACCESS_KEY_ID`, `AWS_SECRET_ACCESS_KEY` | Loki's S3 client (= the MinIO `loki-writer` user, `s3_loki_writer` / `s3_loki_writer_secret`) |
| `jupyterhub-metrics-api-token` | `metrics-api-token` | Prometheus's bearer token for the JupyterHub `/hub/metrics` scrape (= the token the jupyter role registers for its metrics service) |

Contact points and the notification policy are site-provided, not templated here: see
[Grafana alert routing](#grafana-alert-routing-on-prem).

## xnat (the optional XNAT component, on-prem only)
All in `${xnat_namespace}`, rendered by the component's `xnat-secrets` Kustomization from
the same `scout-secret-values`, plus its own `components/xnat/required-secret-values.txt`.
| secret | keys | consumed by |
| --- | --- | --- |
| `xnat-postgres-credentials` | `username` (`xnat`), `password` | the `xnat-postgres` Cluster's initdb owner, and XNAT's datasource |
| `xnat-prefs-init` | `prefs-init.ini` | XNAT's first boot: site ID, admin email and `defaultAdminPassword` (= `xnat_admin_password`) |
| `xnat-plugin-keycloak` | `openid-provider-properties` | the openid plugin's provider (`openid.keycloak.clientSecret` = the realm's `xnat` value in `keycloak-client-secrets`) |
| `xnat-admin` | `password` (= `xnat_admin_password`) | the `xnat-setup` Job's REST API calls as admin |
| `xnat-role-reconciler-xnat` | `password` (= `xnat_role_reconciler_xnat_password`) | the role reconciler's local XNAT account, which the `xnat-setup` Job creates and keeps at this password |
| `xnat-role-reconciler-keycloak` | `client-secret` (= `keycloak_xnat_role_reconciler_svc_client_secret`, the realm's `xnat_role_reconciler_svc` value) | the role reconciler's Keycloak client |

## data-generator (the optional data-generator component, on-prem only)
Site-provided, not from `scout-secret-values`: the keys are whatever environment variables
the site's LLM provider needs.
| secret | keys | consumed by |
| --- | --- | --- |
| `data-generator-site-secret-values` (`${scout_data_namespace}`, optional) | `values.yaml`: `env.secrets.<NAME>: <value>`, one per environment variable (Ansible's `data_generator_secrets`) | the `data-generator` release's last `valuesFrom`; the chart copies them into its own `data-generator-auth` Secret, which the workers read as environment variables |

Label it `reconcile.fluxcd.io/watch: Enabled` so a change upgrades the release at once,
then restart the Deployment: the workers read the keys only at start.

## hl7-listener (the optional HL7 listener component, on-prem only)
None of its own. The batcher signs in to MinIO with lake-writer's keys from the base's
`s3-secret` in `${scout_extractor_namespace}` (above), as the extractor does; Ansible's
`hl7-batcher-s3-creds` is not rendered. A rotated `s3_lake_writer_secret` reaches it when
the `hl7-batcher` Deployment restarts.

## data-explorer (the optional Data Explorer component, on-prem only)
Rendered by the component's `data-explorer-secrets` Kustomization from the same
`scout-secret-values`, plus its own `components/data-explorer/required-secret-values.txt`
(`data_explorer_db_password`, Ansible's name).
| secret | keys | consumed by |
| --- | --- | --- |
| `cnpg-role-data-explorer` (in `${postgres_cluster_namespace}`) | `username` (`data_explorer`), `password` | the `data-explorer` DatabaseRole; `cnpg.io/reload` applies a new password at once |
| `data-explorer-database` (in `${data_explorer_namespace}`) | `database-url` | the app: `postgresql://data_explorer:<password>@${postgres_host}:${db_port}/data_explorer?sslmode=require` |

The chart makes its own Keycloak client Secret (`data-explorer-keycloak-client`) and
session Secret, and keeps them across upgrades.

## chat (the optional chat component, on-prem only)
Rendered by the component's `chat-secrets` Kustomization from the same
`scout-secret-values`, plus its own `components/chat/required-secret-values.txt`.
| secret | keys | consumed by |
| --- | --- | --- |
| `open-webui-secrets` (in `${scout_analytics_namespace}`) | `WEBUI_SECRET_KEY` (= `open_webui_secret_key`), `OAUTH_CLIENT_SECRET` (= the realm's `open_webui` value in `keycloak-client-secrets`), `REDIS_URL` (`redis://default:<valkey_password>@valkey.${valkey_namespace}:6379`), `DATABASE_URL` (`postgresql://openwebui:<open_webui_postgres_password>@${postgres_host}:${db_port}/openwebui`), `BOOTSTRAP_PASSWORD` (= `open_webui_bootstrap_password`) | Open WebUI and the `open-webui-bootstrap` Job (`envFrom`, whole) |
| `cnpg-role-open-webui` (in `${postgres_cluster_namespace}`, `kubernetes.io/basic-auth`) | `username` (`openwebui`), `password` | the `openwebui` DatabaseRole (`cnpg.io/reload` applies a change at once) |
| `open-webui-connection-secrets` (in `${scout_analytics_namespace}`) | the names `openaiConnections` gives as `apiKeyEnv`, `headersFromEnv` and `oauth2.clientIdEnv`/`clientSecretEnv` | **Optional**, site-made: the bootstrap Job and its token-refresh CronJob, for external model APIs (Ansible's `open_webui_openai_connection_secrets`) |

## Not site-provided (generated in-cluster or shipped, listed so they aren't double-provisioned)
- `trino-tls`: cert-manager `Certificate`
- `superset-config`: rendered config (CI / chart), not credentials
- `oauth2-proxy-logo`: the sign-in logo, a `secretGenerator` in `base/oauth2-proxy`
- `${postgres_cluster_name}-{ca,server,replication,app}`: minted by the CNPG operator
- `data-generator-auth` (in `${scout_data_namespace}`): the data-generator chart's own Secret, rendered from `env.secrets` (above)
- `hub` (in `${scout_analytics_namespace}`): the jupyterhub chart's own Secret, holding the cookie secret and the auth-state CryptKeeper key it generates once and keeps (a `cryptKey` in `jupyterhub-secrets` is not read)

## On-prem: the values Secret
`scout-secret-values` (Secret, `flux-system`) holds the keys in
`required-secret-values.txt`. Its annotations mark the conditional keys, set exactly
while their realm flag is `"true"`. The `secrets-ready` Kustomization substitutes it, with
`cluster-vars`, into the Secrets above; postgres, MinIO and valkey wait on it. Flux must
meet the on-prem floor in `deploy/README.md`, or a missing required key renders empty.

Generate it with `tooling/deploy/gen_secret_values.py --values <site values JSON>
--cluster-vars-values <the gen_cluster_vars.py --values file> -o <file>` (plus
`--component <name>` for each [optional component](README.md#optional-components) the
site enables), then encrypt
that owner-only file in place (e.g. `sops --encrypt --in-place --encrypted-regex
'^(data|stringData)$'`). The Kustomization that applies it must set `spec.decryption`:
without it, kustomize-controller applies the file without decrypting it, ciphertext as
the values, and `secrets-ready` copies that ciphertext into every Secret above. The
admission guard in `deploy/README.md` (Site prerequisites) rejects such a Secret. The
tool fails closed, never prints a value, and enforces these rules, which keep a value
intact through Flux and its consumers. Another backend must apply them too; running
the tool's validation on the values first is the simplest way.
- every value uses only `A-Z a-z 0-9 . _ ~ + / = -`, which passes intact through the
  single-quoted templates, Flux substitution, the realm JSON config-cli parses and the
  `config.env` sh sources (`openssl rand -hex` and `-base64` output fits);
- `valkey_password`, `superset_postgres_password`, `launchpad_postgres_password`,
  `report_viewer_db_password`, `data_explorer_db_password` and
  `open_webui_postgres_password` also leave out `+ / =`, because the superset chart and
  the `launchpad-db-secret`, `report-viewer-env`, `data-explorer-database` and
  `open-webui-secrets` templates build connection URLs from them (and valkey's also sits
  in the exporter's `password-file` JSON);
- MinIO: `s3_password` and each `s3_*_secret` at least 8 characters. `config.env` also
  reads two cluster-vars: `s3_username` (default `minio`) follows the same character
  rule with at least 3 characters, and `minio_oidc_enabled` (default `on`; `off` where
  MinIO can't trust Keycloak's certificate) is `on`, `off`, `true` or `false`;
- `oauth2_proxy_cookie_secret` is 16, 24 or 32 bytes, raw or base64url-encoded;
- `xnat_admin_password` is not 64 hex digits (`openssl rand -hex 32`), which XNAT takes
  for a password hash;
- a conditional key is set exactly while its flag is on. The templates default these
  keys to empty, so strict substitution can't catch a flag turned on without its
  values: re-run the tool whenever a flag changes. For
  `keycloak_xnat_role_reconciler_svc_client_secret` the realm import Job also stops
  before the import when `enableXnat` is on and the value is empty, because Keycloak
  issues a token for an empty `client_secret` to a client whose stored secret is
  empty;
- `hive_namespace` differs from `postgres_cluster_namespace` (each gets a
  `superuser-secret`);
- `grafana_smtp_password` follows the character rule too, so an SMTP password outside
  it needs replacing (most providers issue app passwords that fit).

The tool labels the Secret `reconcile.fluxcd.io/watch: Enabled`, so an edit re-renders
the Secrets at once, and annotates it `kustomize.toolkit.fluxcd.io/substitute: disabled`,
so a site Kustomization with `postBuild` never expands `${...}` inside a value.

Keys the templates assemble from several inputs:
- `superset-env` also carries the non-secret DB and Redis coordinates, the service client
  ID, the token URL and `TRINO_CA_CERT`.
- `minio-scout-env-configuration` `config.env` carries the Ansible role's `export` lines,
  double-quoted, plus `MINIO_IDENTITY_OPENID_ENABLE_PRIMARY_IAM` from
  `minio_oidc_enabled` (Ansible omitted the OIDC lines instead).
- `valkey-auth` `password-file` is `{"redis://localhost:6379": "<valkey_password>"}`.

**Rotation.** Most values are re-applied on the next render, but on-prem has no
Reloader, so env consumers need a restart. CNPG re-sets role and superuser passwords
itself (`cnpg.io/reload`); a client secret needs a realm re-import (`flux reconcile hr
keycloak-config-cli -n <keycloak namespace> --force`) and an app restart; MinIO needs a
tenant restart and a `bootstrap-minio-iam` re-run. Three values are persisted and must
not change casually: `keycloak_bootstrap_admin_password` (change it in Keycloak first),
`superset_secret` (`superset re-encrypt-secrets` with the old key) and
`trino_keystore_password` (re-issue `trino-tls`).

**Adopting an Ansible site.** Copy each value from the live cluster Secrets and
cross-check the vault. Postgres may hold an older password than the vault, and CNPG
`ALTER`s every role to the seeded value on its first reconcile. A vault value made with
`encrypt_string` from a pipe ends in a newline, which the tool rejects: strip it, and
treat a stripped persisted value (above) as a rotation. Four Secrets were chart-owned
under Ansible (`launchpad-keycloak-secret`, `launchpad-nextauth-secret`, `superset-env`,
`oauth2-proxy`): their templates carry `helm.sh/resource-policy: keep`, and
`secrets-ready` reconciles before those releases, so Helm keeps them when Flux takes the
releases over. The base fixes the database role and database names, so rename any an
inventory renamed, and rotate a `valkey_password`, `superset_postgres_password`,
`report_viewer_db_password` or `open_webui_postgres_password` outside the URL-safe set
first. report-viewer's
`report_viewer_db_password` keeps Ansible's name; its chart-rendered `report-viewer`
Secret goes away when Flux takes the release over, since the base reads
`report-viewer-env` instead.
Monitoring adds three Ansible leftovers to delete before the first reconcile, listed
in `deploy/README.md` (Monitoring).

## Grafana alert routing (on-prem)
The artifact's alert rules carry no receiver, because Grafana rejects a rule that
names a contact point it doesn't have. A site routes them with two provisioning files
it keeps itself, in `${prometheus_namespace}`, each in a ConfigMap or Secret labeled
`grafana_alert: "1"` so Grafana's alerts sidecar loads it. Put a file holding a token
or password in a Secret. Until a site adds them, rules still evaluate and show in
Grafana but notify nobody.

A contact point, here Ansible's Slack one (a bot token with `chat:write`):
```yaml
apiVersion: v1
kind: Secret
metadata:
  name: slack-contact-point
  namespace: <prometheus_namespace>
  labels:
    grafana_alert: "1"
stringData:
  slack-contact-point.json: |
    {"apiVersion": 1, "contactPoints": [{"orgId": 1, "name": "slack", "receivers": [{
      "uid": "slack_scout_contact_point_01", "type": "slack",
      "settings": {"recipient": "<channel ID>", "token": "<bot token>",
        "title": "{{ template \"slack_title\" . }}",
        "text": "{{ template \"slack_message\" . }}"},
      "disableResolveMessage": false}]}]}
```
For email, a receiver of `"type": "email"` with `"settings": {"addresses":
"<a@x,b@y>", "singleEmail": true}`, plus SMTP in `grafana-site-values`
(`deploy/README.md`). The `slack_title` and `slack_message` templates ship with the
rules. The notification policy names the contact point; it is one tree,
so provision all of it in one file:
```yaml
apiVersion: v1
kind: ConfigMap
metadata:
  name: notification-policy
  namespace: <prometheus_namespace>
  labels:
    grafana_alert: "1"
data:
  notification-policy.yaml: |
    apiVersion: 1
    policies:
      - orgId: 1
        receiver: slack
        group_by: [grafana_folder, alertname]
        group_wait: 30s
        group_interval: 5m
        repeat_interval: 48h
```
These are Ansible's `contact-points/` and `notification-policy.yaml.j2` in
`ansible/roles/grafana/templates`, so an adopted Ansible site already has both objects
(Flux doesn't own them). Move them into the site repo.

## aws mode: IRSA roles
Each aws-edge ServiceAccount is annotated `${irsa_role_prefix}-<suffix>`; the site's IaC
creates the role with a trust for exactly that `namespace:serviceaccount`. Where a bucket
defaults to SSE-KMS, each role also needs `kms:Decrypt` (+ `kms:GenerateDataKey` to write).

| role suffix | namespace | ServiceAccount | S3 access |
| --- | --- | --- | --- |
| `-hive-metastore` | `${hive_namespace}` | `hive-metastore` | lake read/write; `rds-db:connect` for `hive_iam` under [RDS IAM auth](#rds-iam-database-auth-aws-opt-in) |
| `-hive-metastore-readonly` | `${hive_namespace}` | `hive-metastore-readonly` | none; `rds-db:connect` for `hive_readonly_iam` under [RDS IAM auth](#rds-iam-database-auth-aws-opt-in) |
| `-hive-db-init` | `${hive_namespace}` | `hive-db-init` | none; only under [RDS IAM auth](#rds-iam-database-auth-aws-opt-in), `rds-db:connect` for `hive_iam` |
| `-trino` | `${scout_analytics_namespace}` | `trino` | lake read |
| `-trino-rw` | `${scout_extractor_namespace}` | `trino-rw` | lake read/write |
| `-hl7log-extractor` | `${scout_extractor_namespace}` | `hl7log-extractor` | HL7 source read; lake + scratch read/write; `rds-db:connect` for `${postgres_user}_iam` under [RDS IAM auth](#rds-iam-database-auth-aws-opt-in) |
| `-hl7-transformer` | `${scout_extractor_namespace}` | `hl7-transformer` | lake read/write; scratch read; `rds-db:connect` for `hl7_transformer_iam` under [RDS IAM auth](#rds-iam-database-auth-aws-opt-in) |
| `-opa-bundle-writer` | `${keycloak_namespace}` | `keycloak-opa-bundle-writer` | OPA bundle bucket write; `rds-db:connect` for `keycloak_iam` under [RDS IAM auth](#rds-iam-database-auth-aws-opt-in) |
| `-opa-bundle-reader` | `${scout_analytics_namespace}` | `opa-trino` | OPA bundle bucket read |
| `-launchpad` | `${scout_core_namespace}` | `launchpad` | none; `rds-db:connect` for `launchpad_iam` under [RDS IAM auth](#rds-iam-database-auth-aws-opt-in) |
| `-superset` | `${scout_analytics_namespace}` | `superset` | none; `rds-db:connect` for `superset_iam`, only under [RDS IAM auth](#rds-iam-database-auth-aws-opt-in) |
| `-temporal` | `${scout_extractor_namespace}` | `temporal` | none; `rds-db:connect` for `temporal_iam` under [RDS IAM auth](#rds-iam-database-auth-aws-opt-in) |

`hive-metastore-readonly` does no S3 I/O (no storage authorization listener, SELECT-only DB
role), so its role needs no S3 grant; it needs the role only under RDS IAM auth.

## Notes for cloud setups
- Provision the backing values with your IaC; keep them out of git. A typical AWS estate
  does this with Terraform into AWS Secrets Manager, consumed by ESO.
- **Data tier is managed in aws (ADR 0036).** postgres = RDS: no CNPG deploy
  (`postgres-ready` is an inert marker), consumers reach it via the `${postgres_host}` site
  var, and the DB credential Secrets are materialized from RDS (same fixed names) instead of
  the operator. Temporal runs on Postgres (no Cassandra/Elasticsearch), so its history +
  visibility databases live in RDS too.
- **report-viewer.** Create a `report_viewer` role owning a `report_viewer` database in
  RDS, as for the other app databases, and materialize `report-viewer-env` with its URL
  and `report-viewer-valkey-auth` with the cache Valkey's `report-viewer-password`.
- **Valkey can be managed in aws (ADR 0050).** Consumers reach Valkey through the
  `${valkey_host}` (shared instance) and `${valkey_cache_host}` (query cache) site vars over
  `${valkey_scheme}`; the defaults are the in-cluster Services over `redis`. A site moving to
  ElastiCache provides two node-based replication groups, Valkey engine, cluster mode
  disabled, with in-transit encryption on:
  - shared: `maxmemory-policy noeviction` (it holds Superset's Celery queue);
  - query cache: `maxmemory-policy allkeys-lru`;
  - port 6379 reachable from the cluster's nodes or pods;
  - a `VALKEY` RBAC user group per replication group that mirrors the in-cluster ACL users
    (`default` on the shared one; `default`, `superset` and `report-viewer` on the query
    cache), with the passwords the Secrets above already carry.

  It then sets the two host vars to the replication groups' primary endpoints and
  `${valkey_scheme}` to `rediss`, and `superset-env` to `REDIS_HOST` = the shared primary
  endpoint and `REDIS_PROTO` = `rediss`. In aws mode nothing reads `${valkey_host}`:
  Superset's shared connection (its Celery broker and results) moves only through the
  site's `superset-env`. Update that Secret first, then restart Superset once it has
  refreshed, since Superset reads it only at startup; a stale Secret leaves Celery on the
  in-cluster Valkey without any error. Superset checks the server's certificate and hostname
  on every Valkey connection. Clients the site configures itself (such as Open WebUI's
  `REDIS_URL`) use the same `rediss://` endpoints, with `?ssl_check_hostname=true` for
  redis-py clients.
- **Launchpad notices (`enable_notifications`).** Off by default, and nothing reads
  `launchpad-db-secret` until a site turns them on. An aws site that does creates a
  `launchpad` role owning a `launchpad` database in RDS, as it does the other app
  databases, and materializes `launchpad-db-secret` pointing at the instance itself,
  not at an RDS Proxy: the launchpad holds a `LISTEN` connection.
- Several values are shared across secrets (e.g. one Postgres role password appears in
  its `cnpg-role-*` and in the app's DB secret; one lake credential appears under
  several key names). Provision the value once and template it into each Secret.
- Generate-once values with no natural source (`SUPERSET_SECRET_KEY`, the oauth2-proxy
  `cookie-secret`, `trino-authz-env`, the launchpad `launchpad-nextauth-secret`, the
  `jupyterhub-secrets` `metricsApiToken`) should be created once and stored, not rotated
  casually (some are consumed at TLS-issue time).
- Rotating a `keycloak-client-secrets` value does not by itself re-run the config-cli
  import (the Job reads it via `envFrom` by name); it applies on the next realm/chart
  upgrade, or force it with `flux reconcile hr keycloak-config-cli -n <ns> --force`.
- Every enabled component's key must be present. config-cli fails the whole realm
  import on an unresolved `$(env:...)` (`undefined-is-error` defaults to true), so a
  missing key blocks every realm change. Provision `keycloak-client-secrets`
  fail-closed (an ExternalSecret that errors if a source key is absent), and only enable
  an IdP or the XNAT client once its key exists.

## RDS IAM database auth (aws, opt-in)
An aws site can move Postgres clients to passwordless RDS IAM auth, one component at a
time. Nothing in the base turns it on: a client keeps its password login until the site
flips it as below.

- **Login roles.** For each owner role `R` whose client flips, create a separate login role
  `R_iam` with no password, and point the client's username at it:
  `CREATE ROLE R_iam LOGIN; GRANT R TO R_iam; GRANT rds_iam TO R_iam; ALTER ROLE R_iam SET role = 'R';`.
  Sessions then act as `R`, so objects stay owned by `R`. `R` keeps its password during the
  cutover, so rollback is switching the client's username back to `R`. Keeping it is a
  supported setup; a site that wants IAM-only access can retire it after the soak
  ([optional](#optional-retire-the-owners-password)).
- **Never grant `rds_iam` to a role the RDS master user is a member of** (the owner roles,
  typically), and never make the master a member of an `R_iam`. RDS makes any login role
  that reaches `rds_iam` through membership IAM-only, so the master would lose its password
  login. On PG 16+ that includes a grant held only `WITH ADMIN OPTION` (no INHERIT, no SET).
  Unlike vanilla PG 16+, RDS gives the master no grant on the roles it creates, yet the
  master can still grant them (RDS records the grant as `rdsadmin`'s; the recipe was run as
  the master on RDS PostgreSQL 18.6), so the recipe above leaves the master out.
  `SELECT pg_has_role('<master>', 'rds_iam', 'MEMBER')` must stay false.
- **TLS.** RDS accepts IAM tokens over TLS only. Clients use `sslmode=verify-full` against a
  site-provided ConfigMap `rds-global-bundle` (key `global-bundle.pem`, from
  `https://truststore.pki.rds.amazonaws.com/global/global-bundle.pem`) in each namespace with
  a client on `verify-full`, mounted at `/etc/rds` (the steps below mount it).
- **IRSA.** The client's ServiceAccount role needs `rds-db:connect` on
  `arn:aws:rds-db:<region>:<account>:dbuser:<DbiResourceId>/R_iam`. The DbiResourceId
  changes when the instance is restored from a snapshot.

| client | login role | ServiceAccount (namespace) | flip |
| --- | --- | --- | --- |
| Keycloak | `keycloak_iam` | `keycloak-opa-bundle-writer` (`${keycloak_namespace}`) | `keycloak-db-secret` key `iam-username: keycloak_iam`, then the CR patch below |
| Launchpad notices | `launchpad_iam` | `launchpad` (`${scout_core_namespace}`) | `launchpad-db-secret` key `iam-url`, then the HelmRelease patch below |
| Superset metadata DB | `superset_iam` | `superset` (`${scout_analytics_namespace}`) | `superset-env` key `DB_IAM_USER: superset_iam`, then the `valuesFrom` op below |
| Temporal | `temporal_iam` | `temporal` (`${scout_extractor_namespace}`) | site var `temporal_db_auth: iam` (below) |
| Hive metastores | `hive_iam`, `hive_readonly_iam` | `hive-metastore`, `hive-metastore-readonly` (`${hive_namespace}`) | `dbAuth: iam` on both HelmReleases (below) |
| `hive-db-init` grant Job | `hive_iam` | `hive-db-init` (`${hive_namespace}`) | `hive-db` Kustomization path `./base/hive/db-iam` (below) |
| hl7log-extractor | `${postgres_user}_iam` | `hl7log-extractor` (`${scout_extractor_namespace}`) | datasource URL and username, [below](#hl7log-extractor-and-hl7-transformer) |
| hl7-transformer | `hl7_transformer_iam` | `hl7-transformer` (`${scout_extractor_namespace}`) | env `DB_IAM_USER`, [below](#hl7log-extractor-and-hl7-transformer) |

### Keycloak
The scout keycloak image ships the AWS Advanced JDBC Wrapper in
`providers/`, unused unless `db-driver` selects the wrapper. `db-driver` is a build-time
option, so the CR also needs `startOptimized: false`: Keycloak re-augments at each start
(a few seconds; `/opt/keycloak/lib` must stay writable, as in the stock image). Left on
`--optimized`, a changed `db-driver` makes Keycloak exit at startup. Append this JSON6902
patch to the `keycloak-instance` Flux Kustomization's `spec.patches`:

```yaml
- target: {kind: Keycloak, name: keycloak}
  patch: |
    - op: add
      path: /spec/startOptimized
      value: false
    - op: add
      path: /spec/db/url
      value: jdbc:aws-wrapper:postgresql://${postgres_host}:5432/keycloak?wrapperPlugins=iam&sslmode=verify-full&sslrootcert=/etc/rds/global-bundle.pem
    - op: replace
      path: /spec/db/usernameSecret/key
      value: iam-username
    - op: remove
      path: /spec/db/passwordSecret
    - op: add
      path: /spec/additionalOptions/-
      value: {name: db-driver, value: software.amazon.jdbc.Driver}
    - op: add
      path: /spec/unsupported/podTemplate/spec/volumes
      value: [{name: rds-ca, configMap: {name: rds-global-bundle}}]
    - op: add
      path: /spec/unsupported/podTemplate/spec/containers
      value: [{name: keycloak, volumeMounts: [{name: rds-ca, mountPath: /etc/rds, readOnly: true}]}]
```

- `db.url` overrides the CR's host/port/database. `${postgres_host}` resolves in that
  Kustomization's postBuild (write `$${postgres_host}` if the manifest carrying the patch is
  itself substituted). Use the instance's RDS endpoint, not a CNAME: `verify-full` matches
  the certificate's RDS hostnames, and the wrapper takes the token's region from it.
- `op: add` on a list path replaces the list. `/spec/additionalOptions/-` appends to the list
  the base CR always sets; replacing it would drop the metrics and OPA-bundle options. If the
  site already patches `podTemplate.spec.volumes` or `containers` (a keystore, say), append
  to those lists too (`/volumes/-`, and the mount on the existing `keycloak` entry).
- Keep `wrapperPlugins=iam` explicit: the wrapper's default plugins target Aurora failover and
  open extra monitoring connections (on Aurora add `failover2`, as Keycloak's docs advise).
- The pod runs as `keycloak-opa-bundle-writer`, so the `rds-db:connect` grant for
  `keycloak_iam` goes on that SA's role (`${irsa_role_prefix}-opa-bundle-writer`), next to its
  OPA-bundle S3 grant. The wrapper uses the SDK default credential chain (web identity).
- Add the `iam-username` key first; nothing reads it yet (the operator restarts Keycloak on
  any change to the Secret). The flip is then the patch alone, one `keycloak-instance`
  reconcile, and rollback is dropping it. Changing `username` in place instead can't land
  atomically with the patch: either alone fails the login, and `keycloak-instance`
  (`wait: true`) and everything after it stall until both are in. Keep `password` at least until
  the cutover soaks.
- To stage the flip, first apply the patch with `wrapperPlugins=` (empty) and without the
  `usernameSecret` and `passwordSecret` ops. That proves the driver swap,
  re-augmentation and verify-full TLS on password auth before switching to IAM.

### Launchpad notices
With notices on (`enable_notifications`), the launchpad logs in with tokens once the site sets
`notifications.database.rdsIamAuth`: every new connection, pooled or the replica's `LISTEN`
connection, logs in as the URL's user with a fresh token. A site turning notices on for the
first time can create the owner `launchpad` `NOLOGIN` and never give it a password. The URL's
host is the instance's RDS endpoint, not a CNAME (the token is signed for that host) and not
an RDS Proxy.

**Stage (inert).** Add a key `iam-url` to `launchpad-db-secret`, holding no credential:
`postgresql://launchpad_iam@<rds-endpoint>:5432/launchpad?sslmode=verify-full&sslrootcert=/etc/rds/global-bundle.pem`.
Nothing reads it yet. Append to the `launchpad` Flux Kustomization's `spec.patches`:

```yaml
- target: {kind: HelmRelease, name: launchpad}
  patch: |
    - op: add
      path: /spec/values/serviceAccount
      value: {annotations: {eks.amazonaws.com/role-arn: '${irsa_role_prefix}-launchpad'}}
    - op: add
      path: /spec/values/volumes
      value: [{name: rds-ca, configMap: {name: rds-global-bundle}}]
    - op: add
      path: /spec/values/volumeMounts
      value: [{name: rds-ca, mountPath: /etc/rds, readOnly: true}]
```

The launchpad still logs in with its password, so this proves the ServiceAccount, the IRSA
trust and the CA mount on their own. Moving `url` to the same `sslmode=verify-full&sslrootcert=...`
then proves TLS on password auth too. If the site already sets `serviceAccount`, `volumes` or
`volumeMounts`, add to them instead
(`/spec/values/serviceAccount/annotations/eks.amazonaws.com~1role-arn`,
`/spec/values/volumes/-`). `${irsa_role_prefix}` resolves in that Kustomization's postBuild
(write `$${irsa_role_prefix}` if the manifest carrying the patch is itself substituted).

**Flip.** Add two ops to the same patch:

```yaml
    - op: add
      path: /spec/values/notifications/database/existingSecretKey
      value: iam-url
    - op: add
      path: /spec/values/notifications/database/rdsIamAuth
      value: true
```

The pod rolls and its replacement logs in as `launchpad_iam`; the schema and its tables stay
the owner's. **Rollback** is removing those two ops. Keep `url` and the owner's password
login at least until the cutover soaks.

- RDS checks a token only at login, so pooled connections and the `LISTEN` connection
  outlive its 15 minutes, and each new connection (a reconnect after a restart or failover
  too) gets a fresh one.
- Tokens are signed with the SDK's default credentials (the ServiceAccount's web identity)
  in `AWS_REGION`, which the EKS pod identity webhook sets.
- The launchpad sends no token unless the URL asks for `sslmode=verify-full` and carries no
  password. Otherwise notices fail as with an unreachable database: the reason is logged
  (`[notifications] database migration failed`), notice requests get 503, and the rest of the
  launchpad keeps working.
- On-prem keeps the `launchpad-db-init` Job and its password.

### Superset
`superset_rds_iam.py` ships in the `superset-config-overrides` ConfigMap, and no HelmRelease
loads it until the site adds the `valuesFrom` entry below. Once loaded, every new connection
to `DB_HOST` as `DB_IAM_USER` gets a fresh IAM auth token as its password, over
`sslmode=verify-full`. That covers the server, the Celery worker, the chart's init Job
(`superset db upgrade`) and the scout-dashboards import Job. Superset's data connections
(Trino) are untouched. The IRSA role is `${irsa_role_prefix}-superset` on the `superset`
ServiceAccount, which the stage below creates. `DB_HOST` must be the instance's RDS endpoint,
as for Keycloak's `db.url`.

**Stage (inert).** Add `DB_IAM_USER: superset_iam` to `superset-env`; nothing reads it yet.
Append to the `superset-server` Flux Kustomization's `spec.patches`:

```yaml
- target: {kind: HelmRelease, name: superset}
  patch: |
    - op: add
      path: /spec/values/serviceAccount
      value: {create: true, annotations: {eks.amazonaws.com/role-arn: '${irsa_role_prefix}-superset'}}
    - op: add
      path: /spec/values/serviceAccountName
      value: superset
    - op: add
      path: /spec/values/extraVolumes/-
      value: {name: rds-ca, configMap: {name: rds-global-bundle}}
    - op: add
      path: /spec/values/extraVolumeMounts/-
      value: {name: rds-ca, mountPath: /etc/rds, readOnly: true}
```

and to the `superset-dashboards` Kustomization's:

```yaml
- target: {kind: HelmRelease, name: scout-dashboards}
  patch: |
    - op: add
      path: /spec/values/serviceAccountName
      value: superset
    - op: add
      path: /spec/values/extraVolumes
      value: [{name: rds-ca, configMap: {name: rds-global-bundle}}]
    - op: add
      path: /spec/values/extraVolumeMounts
      value: [{name: rds-ca, mountPath: /etc/rds, readOnly: true}]
```

Superset still logs in with its password, so this proves the ServiceAccount, the IRSA trust
and the CA mount on their own. `${irsa_role_prefix}` resolves in that Kustomization's
postBuild (write `$${irsa_role_prefix}` if the manifest carrying the patch is itself
substituted).

**Flip.** Add one op to the `superset` patch:

```yaml
    - op: add
      path: /spec/valuesFrom/-
      value: {kind: ConfigMap, name: superset-config-overrides, valuesKey: superset_rds_iam.py, targetPath: configOverrides.rds_iam, literal: true}
```

The changed `configOverrides` rolls the server and worker and re-runs the init Job as
`superset_iam`; the dashboards Job uses it on its next run. **Rollback** is removing that
op. Keep `DB_USER`/`DB_PASS` (the owner's password login) at least until the cutover soaks.

- TLS is always `verify-full`. `DB_SSLROOTCERT` in `superset-env` moves the CA file from
  `/etc/rds/global-bundle.pem`. Tokens are minted in `AWS_REGION` (set by the EKS pod
  identity webhook), else `AWS_DEFAULT_REGION`; with neither, the config fails to load.
- RDS checks a token only at login, so pooled connections outlive its 15 minutes and each
  new one gets a fresh token.
- Only engines built from the hook's own URI get a token: it carries a per-process nonce.
  A Database a Superset user adds with the same host and user gets none, so it can't log in.
- The hook sets `SQLALCHEMY_DATABASE_URI`. A site `configOverrides` key that sorts after
  `rds_iam` and sets it too wins, so drop any such override when flipping.

### Temporal
`temporal_db_auth: iam` (default `password`, which renders as before) moves the Temporal
server and the chart's schema Job to `temporal_iam` (owner `temporal`) over `verify-full`.
The server's `passwordCommand` reads a token on each new connection, a native sidecar
(`rds-iam-token`, the AWS CLI image) refreshes it every 5 minutes, and the schema Job reads
the same token through a `temporal-sql-tool` wrapper. The chart shares those settings with
the admintools Deployment, so that pod holds a token too. Native sidecars need Kubernetes
1.29+. The pods run as the base's `temporal` ServiceAccount (the `-temporal` IRSA role); the
web UI keeps `default`.

- The CA ConfigMap is `rds-global-bundle` in `${scout_extractor_namespace}`.
- `postgres_host` must be the instance endpoint, not a CNAME: `verify-full` checks the
  certificate's RDS hostnames, and the token is signed for that host.
- The flip is the var alone. On the next upgrade the schema Job (a pre-upgrade hook) connects
  as `temporal_iam` before any server pod changes, so a missing role or grant fails there,
  and a missing CA ConfigMap leaves the hook pending until the HelmRelease times out; either
  way the running pods stay on the password. Every Temporal pod then restarts once for the
  new ServiceAccount. Rollback is `temporal_db_auth: password`; keep `temporal-db-secret`
  at least until the cutover has soaked.
- Don't add `require_auth` to the stores' `connectAttributes`: IAM auth sends the token as a
  cleartext password over TLS.

### Hive
The hive-metastore image ships the AWS JDBC wrapper, unused until the chart's `dbAuth: iam`.
That rewrites the base's `HIVE_METASTORE_JDBC_URL` for the wrapper (`wrapperPlugins=iam`,
`sslmode=verify-full`) and logs in as `dbIamUser`. The wrapper signs tokens with the pod's
IRSA credentials and reuses each for up to 15 minutes. RDS checks a token only at login, so
pooled connections outlive it.

`deploy/base/hive/db-iam` runs the same grants as `hive_iam`, acting as the owner `hive`; an
init container (the AWS CLI image) mints its token into a pgpass file for psql.

**Flip.** Point the `hive-db` Flux Kustomization's `spec.path` at `./base/hive/db-iam`, and
append to the `hive-metastore` Flux Kustomization's `spec.patches`:

```yaml
- target: {kind: HelmRelease, name: "^hive-metastore(-readonly)?$"}
  patch: |
    - op: add
      path: /spec/values/dbAuth
      value: iam
```

If the CA ConfigMap has another name, add an op setting `/spec/values/rdsCaConfigMap` to it,
and append to the `hive-db` Flux Kustomization's `spec.patches`:

```yaml
- target: {kind: Job, name: hive-db-init}
  patch: |
    apiVersion: batch/v1
    kind: Job
    metadata: {name: hive-db-init}
    spec:
      template:
        spec:
          volumes: [{name: rds-ca, configMap: {name: <name>}}]
```

- `hive-metastore` depends on `hive-db`, so the Job logs in as `hive_iam` first. If that
  fails (role, `rds_iam`, CA), `hive-metastore` doesn't reconcile and the metastores keep
  their passwords.
- Each metastore pod stops before its replacement starts, so a replacement that can't log in
  (its own role's `rds-db:connect`, `hive_readonly_iam`) leaves that metastore down until
  rollback. To stage, flip `hive-db` first, then `hive-metastore-readonly` alone (name the
  release in `target`), then both.
- `postgres_host` must be the instance endpoint, not a CNAME: `verify-full` checks the
  certificate's RDS hostnames, and the wrapper takes the token's region from it.
- Rollback is reverting both. Keep the owners' passwords, `HIVE_METASTORE_PASSWORD` and
  `superuser-secret` at least until the cutover soaks; then nothing in `${hive_namespace}` reads
  `superuser-secret`.

### hl7log-extractor and hl7-transformer
The hl7log-extractor image ships the AWS Advanced JDBC Wrapper and hl7-transformer a token
mode, both unused until the site patches below. Both clients connect to
`${ingest_postgres_table_name}`. Stage the extractor only on an image that includes the wrapper:
an earlier one can't load its driver and fails at startup. Flip only on images and an extractor
chart that include them: older ones take the flip without error and keep the password login.

- **Logins.** The extractor's `${postgres_user}_iam` acts as the owner `${postgres_user}`:
  Flyway migrations and materialized-view refreshes need the owner. The transformer's
  `hl7_transformer_iam` acts as a non-owner role. Its only write is a `COPY` into
  `file_statuses`, whose trigger runs as the caller and upserts `current_file_statuses`. Run as
  the RDS master in `${ingest_postgres_table_name}`; `SET ROLE` needs it to be a member of
  `${postgres_user}` (`GRANT ${postgres_user} TO <master>` if not; that doesn't reach `rds_iam`):

  ```sql
  CREATE ROLE hl7_transformer NOLOGIN;
  SET ROLE ${postgres_user};
  GRANT INSERT ON file_statuses TO hl7_transformer;
  GRANT USAGE ON SEQUENCE file_statuses_id_seq TO hl7_transformer;
  GRANT INSERT, UPDATE ON current_file_statuses TO hl7_transformer;
  GRANT SELECT (file_path) ON current_file_statuses TO hl7_transformer;
  RESET ROLE;
  ```

  then `hl7_transformer_iam` with `R = hl7_transformer` in the recipe above. A migration that
  has the transformer write anything else needs this list updated.
- **Host.** `${postgres_host}` (the extractor's) and `postgres-secret`'s `DB_HOST` (the
  transformer's) are the instance's RDS endpoint, not a CNAME.

**Stage.** Both clients keep their password login but move to `verify-full` TLS, and the
extractor to the wrapper driver with no plugins. Append to the `extractor` Flux
Kustomization's `spec.patches`:

```yaml
- target: {kind: HelmRelease, name: hl7log-extractor}
  patch: |
    - op: replace
      path: /spec/values/config/application/spring/datasource/url
      value: jdbc:aws-wrapper:postgresql://${postgres_host}:${db_port}/${ingest_postgres_table_name}?wrapperPlugins=&sslmode=verify-full&sslrootcert=/etc/rds/global-bundle.pem
    - op: add
      path: /spec/values/config/application/spring/datasource/driver-class-name
      value: software.amazon.jdbc.Driver
- target: {kind: HelmRelease, name: hl7-transformer}
  patch: |
    - op: add
      path: /spec/values/env/-
      value: {name: PGSSLMODE, value: verify-full}
    - op: add
      path: /spec/values/env/-
      value: {name: PGSSLROOTCERT, value: /etc/rds/global-bundle.pem}
- target: {kind: HelmRelease, name: "^(hl7log-extractor|hl7-transformer)$"}
  patch: |
    - op: add
      path: /spec/postRenderers
      value:
        - kustomize:
            patches:
              - target: {kind: Deployment}
                patch: |
                  - op: add
                    path: /spec/template/spec/volumes/-
                    value: {name: rds-ca, configMap: {name: rds-global-bundle}}
                  - op: add
                    path: /spec/template/spec/containers/0/volumeMounts/-
                    value: {name: rds-ca, mountPath: /etc/rds, readOnly: true}
```

The CA mount is a post-render patch that appends to `volumes` and `volumeMounts`: the edge
ConfigMap owns those lists, and a values patch would replace them. If the site already sets
`postRenderers` on either release, append to it instead. Vars resolve as in Keycloak's patch.

**Flip**, one client at a time; **rollback** is undoing that client's flip (for the
extractor, the URL goes back to `wrapperPlugins=` too).
- Extractor: set `wrapperPlugins=iam` in the URL above and add

  ```yaml
    - op: replace
      path: /spec/values/config/application/spring/datasource/username
      value: ${postgres_user}_iam
  ```

- Transformer: add

  ```yaml
    - op: add
      path: /spec/values/env/-
      value: {name: DB_IAM_USER, value: hl7_transformer_iam}
  ```

  It then logs in as `DB_IAM_USER` with a new token per connection, over `verify-full` with the
  stage's `PGSSLROOTCERT`, and ignores `DB_USER`/`DB_PASSWORD`. Tokens are minted in
  `AWS_REGION` (set by the EKS pod identity webhook), else `AWS_DEFAULT_REGION`.

Confirm each flip in `pg_stat_activity` on `${ingest_postgres_table_name}`: the extractor's pool
shows `${postgres_user}_iam`, and the transformer's short connections show `hl7_transformer_iam`
while it writes statuses (or in the connection log, with `log_connections` on).

RDS checks a token only at login, so the extractor's pooled connections outlive its 15
minutes. Keep `DB_PASSWORD` in `postgres-secret` (the extractor's `secretKeyRef` isn't
optional; after its flip the wrapper replaces it with a token) and the owner's password login
at least until the cutover soaks.

### Optional: retire the owner's password
Password login stays supported. Each flip above keeps the owner's password, and a site can
keep it for good: as the rollback, or for a client or tool that can't use IAM tokens. A site
that wants IAM-only access to an owner can retire its password after the soak, in three
steps. The extractor and the transformer share one owner (`${postgres_user}`), so retire it
only after both have flipped and soaked.

1. **Stop handing out the password.** After retirement these Secrets need only:

   | secret | keys |
   | --- | --- |
   | `keycloak-db-secret` | `iam-username` |
   | `launchpad-db-secret` | `iam-url` (`url` carries the owner's password) |
   | `superset-env` | all but `DB_USER` and `DB_PASS` (`superset_rds_iam.py` reads `DB_IAM_USER`) |
   | `temporal-db-secret` | none; delete it (nothing reads it under `temporal_db_auth: iam`) |
   | `hive-metastore-secret` / `-readonly-secret` | none, but the Secret must exist (its `envFrom` isn't optional); the image defaults `HIVE_METASTORE_PASSWORD` to empty |
   | `superuser-secret` in `${hive_namespace}` | none; delete it once `hive-db` runs `./base/hive/db-iam` |
   | `postgres-secret` | `DB_HOST`, `DB_PORT`, `DB_NAME`, and `DB_PASSWORD` present but empty (the extractor's `secretKeyRef` isn't optional) |

   Before dropping a key, check that no pod reads it through a non-optional `secretKeyRef`:
   that pod would fail to start.
2. **Make the owner `NOLOGIN`**, as the master, once no session logs in as `R` and no client
   (a CronJob, a scaled-down Deployment, anything outside the cluster) still holds its
   password. A session count sees only open sessions:

   ```sql
   SELECT count(*) FROM pg_stat_activity WHERE usename = 'R';  -- must be 0
   ALTER ROLE R NOLOGIN PASSWORD NULL;
   ```

   Don't filter the count on `state` or `backend_type`: other logins see them as NULL.
   `R_iam` keeps acting as `R`, because `SET role` needs no login on `R`. On RDS PostgreSQL
   18.6 the master can alter an owner it is a member of.
3. **Prove new logins.** Open sessions keep working. End the `R_iam` sessions (not during an
   ingest), then use the client: a page, a query, a thrift call. A lazy pool reconnects only
   on use. New `R_iam` sessions and no auth errors in the client's logs mean the login still
   acts as `R`:

   ```sql
   SELECT count(*) FILTER (WHERE pg_terminate_backend(pid)) FROM pg_stat_activity WHERE usename = 'R_iam';
   ```

Rollback afterwards: `ALTER ROLE R LOGIN PASSWORD '<new password>'`; put the password back in
its Secret; undo the flip.
