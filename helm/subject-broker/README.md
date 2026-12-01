# subject-broker chart

Installs the subject broker (`subject-broker/`) as a Scout Pluggable App. The chart
declares everything the broker needs: an app principal that reads the `patient_id_links`
app view, the Trino client label on its pods, and a NetworkPolicy that admits only the
namespaces you list.

## What the site offers

The broker installs on any site, but reads the lake only where the site offers the
`patient_id_links` app view to every app (ADR 0048):

- Ansible: `patient_id_links` in `keycloak_fragment_reconciler_offered_app_views`
- GitOps: the same `cluster-vars` key, comma-separated

Without the offer the broker's principal is rejected, and every first-seen PatientID gets
a 503 that the caller retries.

## Install with Ansible

Add an entry to `pluggable_apps` in `inventory.yaml`, with the secrets vaulted, and run
`make install-pluggable-apps`:

```yaml
pluggable_apps:
  - name: subject-broker
    namespace: subject-broker
    chart: '{{ scout_repo_dir }}/helm/subject-broker'
    values:
      image:
        tag: <tag>
      principal:
        reconcilerNamespace: '{{ keycloak_namespace }}'
      networkPolicy:
        allowedNamespaces: ['{{ xnat_namespace }}', '{{ prometheus_namespace }}']
      trino:
        host: 'trino.{{ trino_namespace }}.svc'
        authTokenUrl: '{{ keycloak_internal_token_url }}'
    secrets:
      subject-broker:
        api-token: '{{ subject_broker_api_token }}'
        database-url: 'postgresql://subject_broker:{{ subject_broker_db_password | urlencode | replace("/", "%2F") }}@{{ db_host }}:{{ db_port }}/subject_broker?sslmode=require'
      subject-broker-keycloak:
        client-secret: '{{ subject_broker_principal_secret }}'
    database:
      name: subject_broker
      owner: subject_broker
      password: '{{ subject_broker_db_password }}'
```

`api-token` is the bearer token callers present. `client-secret` is the principal's
Keycloak credential, in a Secret of its own because the fragment reconciler reads it.

`networkPolicy.allowedNamespaces` is required. List the namespace of the XNAT that calls
the broker and Prometheus's, which scrapes `/metrics` on the same port.

The pods read both Secrets at start, so restart them after changing either.
