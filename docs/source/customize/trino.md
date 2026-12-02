# Connect to Trino

Trino is the query engine for Scout's lake. Your app reaches it inside the cluster, over
HTTPS:

| Lane | Address |
| --- | --- |
| Ansible | `https://trino.{{ trino_namespace }}.svc:{{ trino_https_port }}` |
| GitOps | `https://trino.${scout_analytics_namespace}.svc:${trino_https_port}` |

Both are `https://trino.scout-analytics.svc:8443` unless the site changes them. Your pods
also need Trino's client label; see [Apps that query Trino](install.md#apps-that-query-trino).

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

Then have your Trino client verify against `/etc/scout-ca/ca.crt`. With the Python `trino`
client:

```python
conn = trino.dbapi.connect(
    host="trino.scout-analytics.svc",
    port=8443,
    http_scheme="https",
    verify="/etc/scout-ca/ca.crt",
    auth=trino.auth.JWTAuthentication(access_token),
)
```

Don't turn verification off, and don't mount the Secret Trino serves its certificate from.
That Secret holds Trino's private key.

Don't mark the volume `optional`. If a pod starts before the ConfigMap exists, it waits and
starts once the ConfigMap appears.

## Authenticate

Trino accepts only Keycloak access tokens addressed to it, and applies the token holder's
access to every query. See [Authentication Reference](../reference/authentication.md).

## Read app views

An app that reads as itself, through an
[AppPrincipal](service-authentication.md#an-appprincipal-your-app-acting-as-itself), reads
app views: views Scout publishes for apps in the `app_views` schema of the `delta` catalog.
Your AppPrincipal lists the ones it reads under `appViews`, and the site offers each one to
every app. Your app reads them in full, with none of the row filters or masks that apply to
users, and reads nothing else. Users can't see the schema.

Scout keeps each view's name and columns stable, whatever the site calls its report tables.

| View | Columns | Contents |
| --- | --- | --- |
| `patient_id_links` | `scout_patient_id`, `consistent`, `mpi`, `epic_mrn` | One row per report: the Scout patient the report belongs to, whether that patient's IDs are consistent, and the report's MPI and Epic MRN |

```sql
SELECT scout_patient_id, bool_and(consistent), max(mpi), max(epic_mrn)
FROM delta.app_views.patient_id_links
WHERE mpi = ? OR epic_mrn = ?
GROUP BY scout_patient_id
```
