#!/usr/bin/env bash
# data-explorer-smoke.sh — check Data Explorer as the data_explorer role deploys it
# beside XNAT: the pod is ready and reaches its database and XNAT; the ingress
# stops a caller without a Scout session at oauth2-proxy, before the app; and the
# app sends sign-in to Keycloak with its own client, which Keycloak accepts once
# the fragment reconciler has applied it.
#
# Settings (environment):
#   KC_URL        Keycloak base URL, reachable from where the script runs
#   APP_URL       Data Explorer's URL (default: https://data-explorer.scout.test)
#   KUBECTL       kubectl command (default: kubectl)
#   NAMESPACE     default: data-explorer
#   WAIT_SECONDS  how long to wait for the rollout and for Keycloak (default: 240)
set -euo pipefail

KUBECTL=${KUBECTL:-kubectl}
NS=${NAMESPACE:-data-explorer}
APP=${APP_URL:-https://data-explorer.scout.test}
WAIT=${WAIT_SECONDS:-240}
: "${KC_URL:?}"

fail() {
  echo "::error::$*"
  exit 1
}

$KUBECTL -n "$NS" rollout status deploy/data-explorer --timeout="${WAIT}s"

# From inside the pod: health, the database, XNAT, and where sign-in goes.
login=$($KUBECTL -n "$NS" exec deploy/data-explorer -- /app/.venv/bin/python -c '
import os, httpx, psycopg
app = "http://localhost:8001"
for path in ("/healthz", "/readyz"):
    code = httpx.get(app + path, timeout=10).status_code
    assert code == 200, f"{path} answered {code}"
with psycopg.connect(os.environ["DATA_EXPLORER_DATABASE_URL"], connect_timeout=10) as c:
    c.execute("select 1")
code = httpx.get(os.environ["DATA_EXPLORER_XNAT_API_URL"] + "/data/version", timeout=10).status_code
assert code in (200, 401), f"XNAT answered {code}"
code = httpx.get(app + "/api/me", timeout=10).status_code
assert code == 440, f"/api/me answered {code} without a session"
print(httpx.get(app + "/auth/login?rd=/", timeout=10).headers["location"])
') || fail "Data Explorer isn't ready, or can't reach its database or XNAT"

code=$(curl -s -o /dev/null -w '%{http_code}' "$APP/api/me")
[ "$code" = 401 ] || fail "through the ingress, /api/me answered $code without a Scout session"

case "$login" in
  "$KC_URL/realms/scout/protocol/openid-connect/auth?"*client_id=data-explorer*) ;;
  *) fail "sign-in went to ${login%%\?*}" ;;
esac
deadline=$((SECONDS + WAIT))
until code=$(curl -s -o /dev/null -w '%{http_code}' "$login") && [[ "$code" =~ ^(200|302|303)$ ]]; do
  [ "$SECONDS" -lt "$deadline" ] || fail "Keycloak answered $code to Data Explorer's sign-in"
  sleep 5
done
echo "Data Explorer smoke test passed: Keycloak answered $code to its sign-in"
