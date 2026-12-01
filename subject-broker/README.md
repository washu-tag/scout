# subject-broker

Assigns XNAT subject labels so that a patient's PatientIDs share one subject. An XNAT
plugin calls `POST /v1/subject-label` with a PatientID; the broker returns the label
already stored for it, the label of a PatientID the lake links it to, or a new label.

The API is described at `/openapi.json`. `openapi.json` in this directory is a copy, which a
test keeps in step with the service.

## Configuration

Environment variables, prefixed `SUBJECT_BROKER_`:

| Variable | Default | Purpose |
|---|---|---|
| `API_TOKEN` | required | Bearer token callers present |
| `DATABASE_URL` | required | PostgreSQL connection |
| `LABEL_PREFIX` | `M` | Letters and digits before the label's 8 digits |
| `PORT` | `8080` | Port the API listens on |
| `TRINO_HOST`, `TRINO_PORT`, `TRINO_CA_CERT` | `trino`, `8443`, system CAs | Trino, over HTTPS |
| `TRINO_AUTH_TOKEN_URL`, `TRINO_AUTH_CLIENT_ID`, `TRINO_AUTH_CLIENT_SECRET` | none | Client credentials for the broker's principal |
| `RESOLVER` | `trino` | `fixture` to read linked IDs from a file instead of the lake |
| `FIXTURE_PATH` | `/app/fixture/patients.json` | The fixture file |

The broker applies its database migrations at startup and exits if they fail.

## Limits

- A request body over 4 KiB gets 413.
- A PatientID is trimmed of leading and trailing whitespace, and must then be 1 to 64
  characters with no control characters; otherwise the request gets 400.
- At most 4 lake lookups run at once and 16 wait for a turn. A lookup turned away, or
  not answered within 20 seconds of arriving, gets 503 with `Retry-After: 60`.

## Fixture mode

With `RESOLVER=fixture` the broker needs no lake, and logs a warning at startup saying so.
The fixture file lists the IDs of each patient, and is re-read on every lookup:

```json
{"patients": [["1234567", "123456789"], ["7654321"]], "unavailable": false}
```

Set `"unavailable": true` to make lookups fail as they would with the lake down.

```bash
docker network create broker
docker run -d --network broker --name broker-db -e POSTGRES_PASSWORD=pw postgres:16
docker run -d --network broker -p 8080:8080 --restart on-failure \
  -e SUBJECT_BROKER_API_TOKEN=dev-token \
  -e SUBJECT_BROKER_DATABASE_URL=postgresql://postgres:pw@broker-db:5432/postgres \
  -e SUBJECT_BROKER_RESOLVER=fixture \
  -v "$PWD/patients.json:/app/fixture/patients.json:ro" \
  <subject-broker image>
curl -H 'Authorization: Bearer dev-token' -H 'Content-Type: application/json' \
  -d '{"patientId": "1234567"}' http://localhost:8080/v1/subject-label
```

## Tests

```bash
pip install -e '.[dev]'
SUBJECT_BROKER_TEST_DATABASE_URL=postgresql://postgres:test@localhost:5432/subject_broker_test pytest
```

Tests that need PostgreSQL are skipped when the variable isn't set.
