# Query Trino from Your App

Trino is the query engine for Scout's lake. Your app can query it in two ways:

- **As the signed-in user**, when your app shows data to a person. Trino gives your app
  exactly that user's access, with the same row filters and column masks the user gets in
  Superset or a notebook.
- **As itself**, when your app needs data whoever is signed in, or with no one signed in.
  It reads [app views](#app-views), narrow views Scout creates for apps, and nothing else.

Scout sites allow both by default. Either way, your app needs:

1. Trino's client label on its pods, so that the network lets them reach Trino.
2. Scout's internal CA certificate, to verify Trino's TLS.
3. A Keycloak access token addressed to Trino: the user's, exchanged for one addressed to
   Trino, or your app's own.
4. No Trino user of its own. Trino takes the user from the token, so leave your client's
   user unset.

The example Pluggable App does all of this when installed with `trino.enabled=true`; see
`examples/on-prem-pluggable-app` in the Scout repository.

## Reach Trino

Your app reaches Trino inside the cluster, over HTTPS:

| Lane | Address |
| --- | --- |
| Ansible | `https://trino.{{ trino_namespace }}.svc:{{ trino_https_port }}` |
| GitOps | `https://trino.${scout_analytics_namespace}.svc:${trino_https_port}` |

Both are `https://trino.scout-analytics.svc:8443` unless the site changes them. Label your
pods as Trino clients, in your chart:

```yaml
spec:
  template:
    metadata:
      labels:
        trino.scout.xnat.org/client: 'true'
```

Without the label, connections from your namespace time out. See
[Apps that query Trino](install.md#apps-that-query-trino).

## Trust Trino's certificate

Trino's certificate is signed by Scout's internal certificate authority. Every namespace has
a ConfigMap named `scout-internal-ca` whose `ca.crt` key holds that authority's certificate,
including namespaces created after Scout was installed. Mount it in your pod:

```yaml
volumes:
  - name: scout-ca
    configMap:
      name: scout-internal-ca
containers:
  - name: my-service
    volumeMounts:
      - name: scout-ca
        mountPath: /etc/scout-ca
        readOnly: true
```

Then have your Trino client verify against `/etc/scout-ca/ca.crt`. Don't turn verification
off, and don't mount the Secret Trino serves its certificate from. That Secret holds Trino's
private key.

Don't mark the volume `optional`. If a pod starts before the ConfigMap exists, it waits and
starts once the ConfigMap appears.

## Get a token

Trino accepts only Keycloak access tokens addressed to it. Your app fetches one from
Keycloak's token endpoint, which it reaches inside the cluster:

| Lane | Token endpoint |
| --- | --- |
| Ansible | `http://keycloak-service.{{ keycloak_namespace }}:8080/realms/{{ keycloak_realm_name }}/protocol/openid-connect/token` |
| GitOps | `${keycloak_internal_url}/realms/${keycloak_realm_name}/protocol/openid-connect/token` |

Both are `http://keycloak-service.scout-core:8080/realms/scout/protocol/openid-connect/token`
unless the site changes them.

### As the signed-in user

Ask for Trino's scope in your [Fragment](service-authentication.md):

```yaml
        clientScopes: [trino-audience]
```

Then exchange the user's access token, the one your app received at login, for one
addressed to Trino. This is the token exchange that
[Calling another Scout service as the user](service-authentication.md#calling-another-scout-service-as-the-user)
describes, with `scope=trino-audience` and no `audience`:

```console
$ curl -s -u "my-service:$CLIENT_SECRET" "$TOKEN_ENDPOINT" \
    -d grant_type=urn:ietf:params:oauth:grant-type:token-exchange \
    -d subject_token="$USER_ACCESS_TOKEN" \
    -d subject_token_type=urn:ietf:params:oauth:token-type:access_token \
    -d scope=trino-audience
```

The response's `access_token` lets your app query as that user until its `expires_in` runs
out.

### As your app

Declare an
[AppPrincipal](service-authentication.md#an-appprincipal-your-app-acting-as-itself) that
lists the app views your app reads, then fetch a token with its client credentials:

```console
$ curl -s -u "my-service-reader:$PRINCIPAL_SECRET" "$TOKEN_ENDPOINT" \
    -d grant_type=client_credentials \
    -d scope=trino-audience
```

Trino knows your app as `service-account-my-service-reader`. A token lasts one minute, so
fetch a new one for each batch of queries rather than holding one.

## Connect

With the Python `trino` client:

```python
conn = trino.dbapi.connect(
    host="trino.scout-analytics.svc",
    port=8443,
    http_scheme="https",
    verify="/etc/scout-ca/ca.crt",
    auth=trino.auth.JWTAuthentication(access_token),
)
```

Pass no `user`. A user that doesn't match the token's is refused as impersonation, which
no app may do.

## App views

Trino decides what a query may read from the user behind it. When your app queries as
itself there is no user, so your app can't read the report tables. It reads app views
instead: views that Scout's ingest creates in `delta.app_views`, each holding only the
columns one kind of app needs. [Data Schema](../reference/dataschema.md#app-views) lists
them, with their columns.

Your app reads the app views its AppPrincipal names, in full: every row, from every
facility, with no masked columns. It can read nothing else, and it can't list schemas or
tables, so take view names from Data Schema rather than from Trino. A view's name and
columns are the same at every site.

```sql
SELECT scout_patient_id, bool_and(consistent), max(mpi), max(epic_mrn)
FROM delta.app_views.patient_id_links
WHERE mpi = ? OR epic_mrn = ?
GROUP BY scout_patient_id
```

A site offers every app view unless its administrator narrows the offer
([App views](../operate/data_authorization.md#app-views)). If your AppPrincipal names a
view your site doesn't offer, Scout rejects the document, and the event on your ConfigMap
lists the views the site does offer. A view exists once the site has ingested reports;
until then, queries fail because the table doesn't exist.

## Troubleshooting

| Symptom | Likely cause |
| --- | --- |
| Connecting to Trino times out | Your pods don't carry `trino.scout.xnat.org/client: 'true'` |
| Certificate verification fails | Your client isn't verifying against the `scout-internal-ca` ConfigMap's `ca.crt` |
| `401 Unauthorized` | The token isn't addressed to Trino: fetch it with `scope=trino-audience` |
| Token exchange fails with `Audience not found` | The request sends `audience`; send only `scope=trino-audience` |
| Token exchange fails with `Standard token exchange is not enabled` | Your Fragment's `clientScopes` doesn't list `trino-audience` |
| `Access Denied: User ... cannot impersonate` | Your client sets a Trino user; leave it unset |
| `Access Denied` reading an app view | The view isn't in your AppPrincipal's `appViews`, or the grant hasn't reached Trino yet; it takes a few seconds |
| `Table ... does not exist` for an app view | The site hasn't ingested reports yet |
| `FragmentInvalid` naming `appViews` or `clientScopes` | Your site doesn't offer that view or scope; the event lists what it does offer |
