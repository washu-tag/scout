# Connect to Trino

Trino is the query engine for Scout's lake. Your app reaches it inside the cluster, over
HTTPS:

| Lane | Address |
| --- | --- |
| Ansible | `https://trino.{{ trino_namespace }}.svc:{{ trino_https_port }}` |
| GitOps | `https://trino.${scout_analytics_namespace}.svc:${trino_https_port}` |

Both are `https://trino.scout-analytics.svc:8443` unless the site changes them. Your pods
also need Trino's client label, and the site has to offer Trino to apps; see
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
