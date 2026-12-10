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
| `cnpg-role-{hive,hive-readonly,keycloak,superset,extractor,temporal}` | `username`, `password` | CNPG managed roles (on-prem only; `username` equals the role name: `hive`, `hive_readonly`, `keycloak`, `superset`, `${postgres_user}`, `temporal`) |
| `keycloak-db-secret` | `username`, `password` | Keycloak CR datasource (= the keycloak role) |
| `keycloak-admin-secret` | `username`, `password` | Keycloak bootstrap admin + config-cli |
| `keycloak-client-secrets` | `oauth2_proxy`, `superset`, `superset_svc`, `jupyterhub`, `grafana`, `temporal`, `launchpad_client`, `minio`, `open_webui`, `report_viewer_svc`, `fragment_reconciler_svc`; `github_client_id`/`github_client_secret` (when `github.enabled`); `microsoft_client_id`/`microsoft_client_secret`/`microsoft_tenant_id` (when `microsoft.enabled`); `xnat` and `xnat_role_reconciler_svc` (when `enableXnat`) | config-cli realm import (`envFrom`; keys are the `$(env:...)` var-substitution names). `fragment_reconciler_svc` is also read pod-side by the fragment reconciler, which is the one key with a second consumer |
| `keycloak-client-secrets-site` | any keys a site IdP document names (`deploy/README.md`) | config-cli realm import, **optional**. Read before `keycloak-client-secrets`, which wins on a name clash, so don't reuse its key names |
| `valkey-auth` | `password`, `password-file` | Valkey chart + exporter |
| `valkey-cache-auth` | `password`, `password-file`, `report-viewer-password`, `superset-password` | cache Valkey chart + exporter (`password`/`password-file` for the default ACL user, one key per other ACL user) |
| `launchpad-keycloak-secret` | `client-secret` | launchpad OIDC login (pod-side; = the realm's `launchpad_client` value, not that key) |
| `launchpad-nextauth-secret` | `secret` | launchpad next-auth session signing (generate-once) |
| `launchpad-db-secret` | `url` | launchpad notices database, read only while `enable_notifications` is `"true"` (ADR 0043). A `postgresql://` URL that reaches Postgres directly, not a transaction pooler; on-prem it is `postgresql://launchpad:<launchpad_postgres_password>@${postgres_host}:${db_port}/launchpad?sslmode=no-verify` |
| `launchpad-db-owner` | `username`, `password` | on-prem only: the `launchpad-db-init` Job, which creates the `launchpad` role and database while `enable_notifications` is `"true"` (= the password in `launchpad-db-secret`) |
| `opa-bundle-writer` | `access-key`, `secret-key` | Keycloak OPA bundle publisher (on-prem: MinIO creds; aws: present with **empty** values, else they shadow IRSA) |
| `alb-oidc-keycloak` | `clientID`, `clientSecret` | aws only: ALB-native OIDC on launchpad (also in `${scout_analytics_namespace}` for superset and `${scout_extractor_namespace}` for the Temporal UI); the `oauth2-proxy` client |

## scout-data (minio / hive)
**Mode-specific.** Cloud uses AWS S3 + IRSA (no access-key Secrets); the MinIO-user
credential Secrets below exist only when the base runs its **in-cluster MinIO** (the
air-gapped storage mode). The cloud/air-gapped storage flip is tracked separately.

| secret | keys | consumed by |
| --- | --- | --- |
| `hive-metastore-secret` / `-readonly-secret` | `S3_SECRET_KEY`, `HIVE_METASTORE_PASSWORD` | hive-metastore Deployments (aws: `S3_SECRET_KEY` present but empty) |
| `superuser-secret` | `username`, `password` | `hive-db-init` grant Job (both modes; aws = the RDS master) |
| `minio-scout-env-configuration` | `config.env` (root creds + region/OIDC) | MinIO `Tenant.configSecret` (in-cluster MinIO only) |
| `${s3_*}-creds` (lake r/w, loki-writer, opa-bundle r/w) | `CONSOLE_ACCESS_KEY`, `CONSOLE_SECRET_KEY` | `bootstrap-minio-iam` Job (in-cluster MinIO only) |

## scout-extractor (extractor / temporal / trino-rw)
| secret | keys | consumed by |
| --- | --- | --- |
| `s3-secret` | `AWS_ACCESS_KEY_ID`, `AWS_SECRET_ACCESS_KEY` | hl7log-extractor + hl7-transformer (lake-writer; cloud = IRSA instead) |
| `postgres-secret` | `DB_PASSWORD` (+ DB coords) | extractor datasource and hl7-transformer (= the extractor role; keep `DB_PASSWORD` under [RDS IAM auth](#aws-mode-ingest-db-on-rds-iam-auth-opt-in)) |
| `temporal-db-secret` | `password` | Temporal server + schema Job (= the temporal CNPG role) |
| `temporal-web-oidc` | `client-secret` | Temporal UI OIDC login, both modes (= the realm's `temporal` value in `keycloak-client-secrets`) |
| `alb-oidc-keycloak` | `clientID`, `clientSecret` | aws only: ALB-native OIDC on the Temporal UI (see scout-core) |
| `trino-rw-s3` | `S3_ACCESS_KEY`, `S3_SECRET_KEY` | trino-rw (lake-writer; cloud = IRSA instead) |

## scout-analytics (superset / opa / trino-ro)
| secret | keys | consumed by |
| --- | --- | --- |
| `trino-s3` | `S3_ACCESS_KEY`, `S3_SECRET_KEY` | trino-ro (lake-reader; cloud = IRSA instead) |
| `trino-authz-env` | `KEYSTORE_PASSWORD`, `INTERNAL_SHARED_SECRET` | trino-ro + cert-manager (generate-once) |
| `superset-env` | DB + Redis + OIDC client secrets + `SUPERSET_SECRET_KEY` | superset server + dashboards |
| `superset-valkey-auth` | `REDIS_PASSWORD`, `VALKEY_CACHE_PASSWORD` | scout-dashboards import Job (`VALKEY_CACHE_PASSWORD` = the cache Valkey's `superset-password`; `superset-env` carries it too) |
| `opa-bundle-reader` | `AWS_ACCESS_KEY_ID`, `AWS_SECRET_ACCESS_KEY`, `AWS_REGION` | scout-opa bundle reader (on-prem only; aws = IRSA) |
| `alb-oidc-keycloak` | `clientID`, `clientSecret` | aws only: ALB-native OIDC on superset (see scout-core) |

## kube-system (oauth2-proxy, on-prem only)
| secret | keys | consumed by |
| --- | --- | --- |
| `oauth2-proxy` | `client-id`, `client-secret`, `cookie-secret` | oauth2-proxy (cookie-secret generate-once) |
| `oauth2-proxy-redis` | `redis-password` | oauth2-proxy session store (= valkey password) |

## Not site-provided (generated in-cluster or shipped, listed so they aren't double-provisioned)
- `trino-tls`: cert-manager `Certificate`
- `superset-config`: rendered config (CI / chart), not credentials
- `oauth2-proxy-logo`: the sign-in logo, a `secretGenerator` in `base/oauth2-proxy`
- `${postgres_cluster_name}-{ca,server,replication,app}`: minted by the CNPG operator

## On-prem: the values Secret
`scout-secret-values` (Secret, `flux-system`) holds the keys in
`required-secret-values.txt`. Its annotations mark the conditional keys, set exactly
while their realm flag is `"true"`. The `secrets-ready` Kustomization substitutes it, with
`cluster-vars`, into the Secrets above; postgres, MinIO and valkey wait on it. Flux must
meet the on-prem floor in `deploy/README.md`, or a missing required key renders empty.

Generate it with `tooling/deploy/gen_secret_values.py --values <site values JSON>
--cluster-vars-values <the gen_cluster_vars.py --values file> -o <file>`, then encrypt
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
- `valkey_password`, `superset_postgres_password` and `launchpad_postgres_password`
  also leave out `+ / =`, because the superset chart and the `launchpad-db-secret`
  template build connection URLs from them (and valkey's also sits in the exporter's
  `password-file` JSON);
- MinIO: `s3_password` and each `s3_*_secret` at least 8 characters. `config.env` also
  reads two cluster-vars: `s3_username` (default `minio`) follows the same character
  rule with at least 3 characters, and `minio_oidc_enabled` (default `on`; `off` where
  MinIO can't trust Keycloak's certificate) is `on`, `off`, `true` or `false`;
- `oauth2_proxy_cookie_secret` is 16, 24 or 32 bytes, raw or base64url-encoded;
- a conditional key is set exactly while its flag is on. The templates default these
  keys to empty, so strict substitution can't catch a flag turned on without its
  values: re-run the tool whenever a flag changes. For
  `keycloak_xnat_role_reconciler_svc_client_secret` the realm import Job also stops
  before the import when `enableXnat` is on and the value is empty, because Keycloak
  issues a token for an empty `client_secret` to a client whose stored secret is
  empty;
- `hive_namespace` differs from `postgres_cluster_namespace` (each gets a
  `superuser-secret`).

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
inventory renamed, and rotate a `valkey_password` or `superset_postgres_password`
outside the URL-safe set first.

## aws mode: IRSA roles
Each aws-edge ServiceAccount is annotated `${irsa_role_prefix}-<suffix>`; the site's IaC
creates the role with a trust for exactly that `namespace:serviceaccount`. Where a bucket
defaults to SSE-KMS, each role also needs `kms:Decrypt` (+ `kms:GenerateDataKey` to write).

| role suffix | namespace | ServiceAccount | S3 access |
| --- | --- | --- | --- |
| `-hive-metastore` | `${hive_namespace}` | `hive-metastore` | lake read/write |
| `-trino` | `${scout_analytics_namespace}` | `trino` | lake read |
| `-trino-rw` | `${scout_extractor_namespace}` | `trino-rw` | lake read/write |
| `-hl7log-extractor` | `${scout_extractor_namespace}` | `hl7log-extractor` | HL7 source read; lake + scratch read/write; `rds-db:connect` for `${postgres_user}_iam` under [RDS IAM auth](#aws-mode-ingest-db-on-rds-iam-auth-opt-in) |
| `-hl7-transformer` | `${scout_extractor_namespace}` | `hl7-transformer` | lake read/write; scratch read; `rds-db:connect` for `hl7_transformer_iam` under [RDS IAM auth](#aws-mode-ingest-db-on-rds-iam-auth-opt-in) |
| `-opa-bundle-writer` | `${keycloak_namespace}` | `keycloak-opa-bundle-writer` | OPA bundle bucket write |
| `-opa-bundle-reader` | `${scout_analytics_namespace}` | `opa-trino` | OPA bundle bucket read |

`hive-metastore-readonly` carries the writer annotation but does no S3 I/O (no storage
authorization listener, SELECT-only DB role).

## aws mode: ingest DB on RDS IAM auth (opt-in)
An aws site can log the two ingest DB clients, hl7log-extractor and hl7-transformer, in to
`${ingest_postgres_table_name}` with RDS IAM auth instead of a password, one client at a
time. Nothing in the base turns it on: the extractor image ships the AWS Advanced JDBC
Wrapper and the transformer a token mode, both unused until the site patches below.

Prerequisites:
- **Extractor login** `${postgres_user}_iam` acting as the owner `${postgres_user}` (Flyway
  migrations and materialized-view refreshes need the owner), created as in
  [RDS IAM database auth](#rds-iam-database-auth-aws-opt-in), including its rule on the
  master user.
- **Transformer login** `hl7_transformer_iam`, acting as a non-owner role. Its only write is
  a `COPY` into `file_statuses`, whose trigger runs as the caller and upserts
  `current_file_statuses`. As a member of `${postgres_user}`, in `${ingest_postgres_table_name}`:

  ```sql
  CREATE ROLE hl7_transformer NOLOGIN;
  GRANT INSERT ON file_statuses TO hl7_transformer;
  GRANT USAGE ON SEQUENCE file_statuses_id_seq TO hl7_transformer;
  GRANT INSERT, UPDATE ON current_file_statuses TO hl7_transformer;
  GRANT SELECT (file_path) ON current_file_statuses TO hl7_transformer;
  ```

  then `hl7_transformer_iam` for it, as in the recipe. A migration that has the transformer
  write anything else needs this list updated.
- **IRSA:** `${irsa_role_prefix}-hl7log-extractor` and `-hl7-transformer` each need
  `rds-db:connect` on their login:
  `arn:aws:rds-db:<region>:<account>:dbuser:<DbiResourceId>/<login>`.
- **RDS CA** in `${scout_extractor_namespace}`: a ConfigMap holding the RDS global bundle at
  key `global-bundle.pem`, mounted at `/etc/rds` (Keycloak's key and path; the examples below
  call it `rds-ca-bundle`).
- **`${postgres_host}` and `postgres-secret`'s `DB_HOST` are the instance's RDS endpoint**,
  not a CNAME (the extractor reads the first, the transformer the second): `verify-full`
  checks the certificate's RDS hostnames, and the token is signed for that host.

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
    - op: add
      path: /spec/postRenderers
      value:
        - kustomize:
            patches:
              - patch: |
                  apiVersion: apps/v1
                  kind: Deployment
                  metadata: {name: hl7log-extractor}
                  spec:
                    template:
                      spec:
                        volumes: [{name: rds-ca, configMap: {name: rds-ca-bundle}}]
                        containers:
                          - name: hl7log-extractor
                            volumeMounts: [{name: rds-ca, mountPath: /etc/rds, readOnly: true}]
- target: {kind: HelmRelease, name: hl7-transformer}
  patch: |
    - op: add
      path: /spec/values/env/-
      value: {name: PGSSLMODE, value: verify-full}
    - op: add
      path: /spec/values/env/-
      value: {name: PGSSLROOTCERT, value: /etc/rds/global-bundle.pem}
    - op: add
      path: /spec/postRenderers
      value:
        - kustomize:
            patches:
              - patch: |
                  apiVersion: apps/v1
                  kind: Deployment
                  metadata: {name: hl7-transformer}
                  spec:
                    template:
                      spec:
                        volumes: [{name: rds-ca, configMap: {name: rds-ca-bundle}}]
                        containers:
                          - name: hl7-transformer
                            volumeMounts: [{name: rds-ca, mountPath: /etc/rds, readOnly: true}]
```

The CA mount is a post-render patch because the edge ConfigMap owns `volumes` and
`volumeMounts`, and a values patch would replace those lists. The patch merges by name, so
the chart's own volumes stay. If the site already sets `postRenderers` on either release,
append to it instead. `${postgres_host}` and the other vars resolve in that Kustomization's
postBuild (write `$${postgres_host}` if the manifest carrying the patch is itself
substituted).

**Flip**, one client at a time; **rollback** is undoing that client's flip (for the
extractor, the URL goes back to `wrapperPlugins=` too).
- Extractor: set `wrapperPlugins=iam` in the URL above and add

  ```yaml
    - op: replace
      path: /spec/values/config/application/spring/datasource/username
      value: ${postgres_user}_iam
  ```

  `SPRING_DATASOURCE_PASSWORD` stays wired; the wrapper replaces it with a token on each new
  connection. Keep `wrapperPlugins=iam` explicit: the wrapper's default plugins target Aurora
  failover and open extra monitoring connections.
- Transformer: add

  ```yaml
    - op: add
      path: /spec/values/env/-
      value: {name: DB_IAM_USER, value: hl7_transformer_iam}
  ```

  It then logs in as `DB_IAM_USER` with a fresh token per connection and ignores
  `DB_USER`/`DB_PASSWORD`. TLS is always `verify-full`; `DB_SSLROOTCERT` moves the CA file from
  `/etc/rds/global-bundle.pem` (the stage's `PGSSL*` env no longer applies). Tokens are minted in `AWS_REGION` (set by the EKS pod
  identity webhook), else `AWS_DEFAULT_REGION`; with neither, the first status write fails.

RDS checks a token only at login, so the extractor's pooled connections outlive its 15
minutes. Keep `DB_PASSWORD` in `postgres-secret` (the extractor's `secretKeyRef` isn't
optional) and the owner's password login until the cutover soaks.

## Notes for cloud setups
- Provision the backing values with your IaC; keep them out of git. A typical AWS estate
  does this with Terraform into AWS Secrets Manager, consumed by ESO.
- **Data tier is managed in aws (ADR 0036).** postgres = RDS: no CNPG deploy
  (`postgres-ready` is an inert marker), consumers reach it via the `${postgres_host}` site
  var, and the DB credential Secrets are materialized from RDS (same fixed names) instead of
  the operator. Temporal runs on Postgres (no Cassandra/Elasticsearch), so its history +
  visibility databases live in RDS too.
- **Launchpad notices (`enable_notifications`).** Off by default, and nothing reads
  `launchpad-db-secret` until a site turns them on. An aws site that does creates a
  `launchpad` role owning a `launchpad` database in RDS, as it does the other app
  databases, and materializes `launchpad-db-secret` pointing at the instance itself,
  not at an RDS Proxy: the launchpad holds a `LISTEN` connection.
- Several values are shared across secrets (e.g. one Postgres role password appears in
  its `cnpg-role-*` and in the app's DB secret; one lake credential appears under
  several key names). Provision the value once and template it into each Secret.
- Generate-once values with no natural source (`SUPERSET_SECRET_KEY`, the oauth2-proxy
  `cookie-secret`, `trino-authz-env`, the launchpad `launchpad-nextauth-secret`) should
  be created once and stored, not rotated casually (some are consumed at TLS-issue time).
- Rotating a `keycloak-client-secrets` value does not by itself re-run the config-cli
  import (the Job reads it via `envFrom` by name); it applies on the next realm/chart
  upgrade, or force it with `flux reconcile hr keycloak-config-cli -n <ns> --force`.
- Every enabled component's key must be present. config-cli fails the whole realm
  import on an unresolved `$(env:...)` (`undefined-is-error` defaults to true), so a
  missing key blocks every realm change. Provision `keycloak-client-secrets`
  fail-closed (an ExternalSecret that errors if a source key is absent), and only enable
  an IdP or the XNAT client once its key exists.
