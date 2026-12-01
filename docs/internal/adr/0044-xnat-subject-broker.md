# ADR 0044: XNAT Subject Labels Come from a Subject Broker

**Date:** 2026-11
**Status:** Proposed
**Decision Owner:** TAG Team

## Context

An XNAT plugin indexes studies from a VNA into XNAT and gives each study an XNAT subject
label. By default it makes one subject per DICOM PatientID. Many patients have studies
under two IDs, older ones under a legacy EMPI and newer ones under an Epic MRN, so their
studies are split across two subjects.

Scout's lake links those IDs. The transformer records each report's MPI and Epic MRN under
one `scout_patient_id` per patient, and marks patients whose IDs conflict as inconsistent
(`docs/internal/patient_ids.md`). Scout publishes those links to apps as the
`patient_id_links` app view (ADR 0048).

For each study, the indexing plugin first reuses the labels of a study it has seen, then
the subject label of a PatientID it has seen, and only then asks its label service. It
indexes studies in parallel, so several studies of one patient often arrive together.

Requirements:

1. A study gets the same subject label as the patient's other studies, as far as the lake
   links the patient's IDs.
2. A label never changes once given.
3. An outage never creates a label that a working system wouldn't have created.
4. Scout maintains no XNAT plugin.

## Decision

### A broker service assigns labels

The subject broker (`subject-broker/`) assigns subject labels and keeps them in its own
PostgreSQL database. The indexing plugin calls `POST /v1/subject-label` with a PatientID
and gets a label back. The plugin's vendor builds the client into it as a general feature,
a remote subject-label provider, against the API in `subject-broker/openapi.json`. The
client retries server errors and timeouts, fails the study on a 400 or 409, and never
falls back to another labeler. The plugin's own reuse by StudyInstanceUID and PatientID
comes first, so it asks the broker once per new PatientID.

For a PatientID it hasn't seen, the broker asks the lake which IDs are linked to it. It
returns the label of any linked ID that has one, and otherwise creates a label. An
inconsistent patient links nothing, so each of its PatientIDs gets its own label.
Concurrent requests take PostgreSQL advisory locks on every ID involved, so one patient
gets one label. When the broker can't reach the lake it returns 503 and creates nothing.
A PatientID that matches more than one lake patient gets 409.

### PatientID alone identifies a patient

Labels are keyed by PatientID. The broker ignores IssuerOfPatientID, which the indexing
plugin doesn't read either. That is sound while no value is one patient's MPI and another
patient's Epic MRN; the two ID formats don't overlap in production. A site runs this
query before installing the broker, and again whenever its ID formats change; it counts
the values that would break that:

```sql
WITH mpis AS (SELECT DISTINCT scout_patient_id, mpi AS id
              FROM delta.app_views.patient_id_links WHERE mpi IS NOT NULL),
     epic_mrns AS (SELECT DISTINCT scout_patient_id, epic_mrn AS id
                   FROM delta.app_views.patient_id_links WHERE epic_mrn IS NOT NULL)
SELECT count(DISTINCT m.id)
FROM mpis m JOIN epic_mrns e
  ON m.id = e.id AND m.scout_patient_id <> e.scout_patient_id
```

If the formats ever overlap, both the broker and the indexing plugin have to match on the
issuer. The lake holds each ID's assigning authority in the reports' `patient_ids` column.

### The broker reads the lake as its own principal

Linking IDs correctly needs every facility's rows, which no user's filters allow. The
broker therefore queries Trino as itself, through an app principal that its chart
declares (ADR 0048) and that impersonates no one. The principal reads the
`patient_id_links` app view in full, with no row filters or masks, and nothing else. The view holds patient IDs and the patient each report belongs to, not
report content or demographics.

### The broker is a Pluggable App

The broker installs as a Pluggable App, in its own namespace, and its chart declares
everything it needs from Scout:

- its app principal, which reads the `patient_id_links` app view (ADR 0048);
- the Trino client label on its pods (ADR 0047);
- Scout's internal CA, from the ConfigMap Scout publishes in every namespace (ADR 0046).

The principal reads the view only where the site offers it to every app, so a site that
installs the broker and offers `patient_id_links` needs no broker-specific configuration
in Scout. The chart admits connections only from the namespaces its installer lists: the
indexing plugin's and Prometheus's. The indexing plugin authenticates with a static bearer token that the site generates and gives
to both the broker and the plugin; rotating it takes a short outage.

## Consequences

- A PatientID keeps its first label. If the lake links two PatientIDs after both have
  labels, they stay two subjects; merging XNAT subjects is out of scope.
- A patient whose IDs the lake doesn't link gets one subject per PatientID.
- A PatientID that has a label never reaches the lake again, so a collision that appears
  later goes unnoticed until someone runs the query above. A first-seen PatientID that
  matches two patients gets 409.
- Studies from one of the indexing plugin's discovery zones take the raw PatientID as
  their label without asking the broker. Scout doesn't use zones.
- A first-seen PatientID costs one Trino query that scans the table behind the app view,
  so lookups are fast only while the transformer keeps that table compacted.
- The broker depends on the app view's name and columns, which Scout keeps stable.
- Every site running the broker sets three secrets: its database password, the indexing
  plugin's token and its principal's client secret. It also lists the namespaces that may
  reach the broker.

## Alternatives Considered

### A Scout-maintained XNAT plugin

A plugin implementing the indexing plugin's label service SPI, calling Trino directly.
Rejected: Scout would maintain Java code against another plugin's internal interfaces,
released in step with it, and the identity logic would live inside XNAT rather than in a
service.

### Keying labels by `scout_patient_id`

Simpler, since the lake gives each patient one. Rejected: the transformer rewrites
`scout_patient_id` when it links two patients, so labels keyed on it would move.

### Matching on IssuerOfPatientID

Rejected: the indexing plugin doesn't read the issuer, the ID formats don't overlap, and
matching would need a mapping from VNA issuer values to HL7 assigning authorities. The
query above says when that changes.

### A daily collision check in the broker

The broker could run the query daily and export the count. Rejected: Scout ships no alert
rules for Pluggable Apps (ADR 0038), so a count that nothing alerts on protects nothing,
and the query would be by far the longest the broker runs.

### Querying through an impersonating principal

The broker could impersonate a site-wide user that holds every facility. Rejected: that
user would have to exist in Keycloak with a wildcard on every attribute filter, and the
broker would read everything that user can.

## Related

- **ADR 0020, ADR 0023** — the policy the broker's principal plugs into, and why users
  reach the patient links only through the `_epic_view` family.
- **ADR 0022, ADR 0045** — Trino authentication, and the identity the broker's principal
  queries as.
- **ADR 0037** — the reconciler that turns the broker's principal into a Keycloak client.
- **ADR 0046, ADR 0047** — how the broker trusts and reaches Trino.
- **ADR 0048** — app principals, app views and the grant the broker declares.
