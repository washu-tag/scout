#!/usr/bin/env bash
# data-explorer-smoke.sh — check Data Explorer as the data_explorer role deploys it
# beside XNAT: the pod is ready and reaches its database and XNAT; the ingress
# stops a caller without a Scout session at oauth2-proxy, before the app; and a
# new Keycloak user in scout-user signs in through the app's own client with the
# authorization code flow and reads its projects, which takes a token Keycloak
# exchanged for XNAT and XNAT accepted, making the user's XNAT account.
#
# The app's own requests go to it inside its pod, past oauth2-proxy, as the
# ingress would pass them on to a signed-in user; Keycloak's go through the
# ingress, as a browser's would.
#
# Settings (environment):
#   KC_URL               Keycloak base URL, reachable from where the script runs
#   KC_ADMIN_PASSWORD    password of the Keycloak master-realm user "admin"
#   XNAT_ADMIN_PASSWORD  password of the XNAT account "admin"
#   APP_URL              Data Explorer's URL (default: https://data-explorer.scout.test)
#   KUBECTL              kubectl command (default: kubectl)
#   NAMESPACE            default: data-explorer
#   XNAT_NAMESPACE       default: xnat
#   WAIT_SECONDS         how long to wait for the rollout and for Keycloak (default: 240)
set -euo pipefail

source "$(dirname "${BASH_SOURCE[0]}")/curl-config.sh"

KUBECTL=${KUBECTL:-kubectl}
NS=${NAMESPACE:-data-explorer}
XNAT_NS=${XNAT_NAMESPACE:-xnat}
APP=${APP_URL:-https://data-explorer.scout.test}
WAIT=${WAIT_SECONDS:-240}
REALM=scout
GROUP=scout-user
: "${KC_URL:?}" "${KC_ADMIN_PASSWORD:?}" "${XNAT_ADMIN_PASSWORD:?}"

fail() {
  echo "::error::$*"
  exit 1
}

# in_app <python> [args...]: run Python in the app's pod, beside the app on localhost:8001.
in_app() {
  local script=$1
  shift
  printf '%s\0' "$@" |
    $KUBECTL -n "$NS" exec -i deploy/data-explorer -- /app/.venv/bin/python -c "$script"
}

kc_token() {
  {
    curl_config_line url "$KC_URL/realms/master/protocol/openid-connect/token"
    curl_config_line data grant_type=password
    curl_config_line data client_id=admin-cli
    curl_config_line data username=admin
    curl_config_line data-urlencode "password=$KC_ADMIN_PASSWORD"
  } | curl -fsS --max-time 30 --config - | jq -r .access_token
}

# kc <method> <path> [json body]: call the Keycloak admin API for the realm.
kc() {
  local token
  token=$(kc_token)
  {
    curl_config_request '' '' "$1" "$KC_URL/admin/realms/$REALM$2" "${3:-}"
    curl_config_line header "Authorization: Bearer $token"
  } | curl -fsS --max-time 30 --config -
}

# form_action <form id>: the action of that form in the page on stdin.
form_action() {
  tr '\n' ' ' | grep -o "<form[^>]*id=\"$1\"[^>]*>" | head -1 |
    sed -n 's/.*action="\([^"]*\)".*/\1/p' | sed 's/&amp;/\&/g'
}

$KUBECTL -n "$NS" rollout status deploy/data-explorer --timeout="${WAIT}s"

in_app '
import os, httpx, psycopg
app = "http://localhost:8001"
for path in ("/healthz", "/readyz"):
    code = httpx.get(app + path, timeout=10).status_code
    assert code == 200, f"{path} answered {code}"
with psycopg.connect(os.environ["DATA_EXPLORER_DATABASE_URL"], connect_timeout=10) as c:
    c.execute("select 1")
code = httpx.get(os.environ["DATA_EXPLORER_XNAT_API_URL"] + "/xapi/siteConfig/buildInfo", timeout=10).status_code
assert code in (200, 401), f"XNAT answered {code}"
code = httpx.get(app + "/api/me", timeout=10).status_code
assert code == 440, f"/api/me answered {code} without a session"
' || fail "Data Explorer isn't ready, or can't reach its database or XNAT"

code=$(curl -s -o /dev/null -w '%{http_code}' "$APP/api/me")
[ "$code" = 401 ] || fail "through the ingress, /api/me answered $code without a Scout session"

tmp=$(mktemp -d)
user="de-smoke-$(date +%s)"
user_id=
cleanup() {
  [ -z "$user_id" ] || kc DELETE "/users/$user_id" >/dev/null || true
  rm -rf "$tmp"
}
trap cleanup EXIT

password=$(openssl rand -hex 16)
kc POST /users "$(printf '%s' "$password" | jq -Rsc --arg u "$user" '. as $p | {
  username: $u, enabled: true, email: ($u + "@example.test"), emailVerified: true,
  firstName: "Smoke", lastName: "Test",
  credentials: [{type: "password", value: $p, temporary: false}]}')" >/dev/null
user_id=$(kc GET "/users?username=$user&exact=true" | jq -r '.[0].id // empty')
[ -n "$user_id" ] || fail "Keycloak user $user not found after creating it"
group_id=$(kc GET "/groups?search=$GROUP&exact=true" | jq -r --arg g "$GROUP" '.[] | select(.name == $g) | .id')
[ -n "$group_id" ] || fail "Keycloak group $GROUP not found"
kc PUT "/users/$user_id/groups/$group_id" >/dev/null

started=$(in_app '
import httpx
r = httpx.get("http://localhost:8001/auth/login", params={"rd": "/"}, timeout=10)
assert r.status_code == 302, f"/auth/login answered {r.status_code}"
cookies = [c.split(";")[0] for c in r.headers.get_list("set-cookie")]
print(r.headers["location"])
print(next(c for c in cookies if c.startswith("data_explorer_login_")))
') || fail "Data Explorer did not start a sign-in"
{
  read -r login
  read -r login_cookie
} <<<"$started"
case "$login" in
  "$KC_URL/realms/$REALM/protocol/openid-connect/auth?"*client_id=data-explorer*) ;;
  *) fail "sign-in went to ${login%%\?*}" ;;
esac

jar=$tmp/keycloak.cookies
deadline=$((SECONDS + WAIT))
until curl_config_line url "$login" | curl -sS --max-time 30 -c "$jar" -b "$jar" -o "$tmp/page" --config - &&
  grep -q 'id="kc-form-login"' "$tmp/page"; do
  [ "$SECONDS" -lt "$deadline" ] || fail "Keycloak did not show its sign-in form for Data Explorer's client"
  sleep 5
done

# keycloak <url> [curl args...]: POST a Keycloak form; prints the status and where it redirects.
keycloak() {
  local url=$1 option
  shift
  {
    curl_config_line url "$url"
    while [ "$#" -gt 0 ]; do
      option=$1
      case "$option" in
        --data|--data-urlencode) curl_config_line "${option#--}" "$2"; shift 2 ;;
        *) fail "unexpected Keycloak form option: $option" ;;
      esac
    done
  } | curl -sS --max-time 30 -c "$jar" -b "$jar" -o "$tmp/page" \
    -w '%{http_code} %{redirect_url}\n' --config -
}

action=$(form_action kc-form-login <"$tmp/page") || true
[ -n "$action" ] || fail "Keycloak's sign-in form has no action"
read -r code next < <(keycloak "$action" --data-urlencode "username=$user" \
  --data-urlencode "password=$password" --data credentialId=)
case "$next" in
  "$KC_URL/realms/$REALM/login-actions/required-action?"*)
    read -r code next < <(keycloak "$next")
    ;;
esac
if [ "$code" = 200 ] && grep -q 'id="kc-terms-form"' "$tmp/page"; then
  action=$(form_action kc-terms-form <"$tmp/page") || true
  [ -n "$action" ] || fail "Keycloak's terms form has no action"
  read -r code next < <(keycloak "$action" --data accept=Continue)
fi
[[ "$code" =~ ^30[23]$ ]] || fail "Keycloak answered $code to the test user's sign-in"
case "$next" in
  "$APP/auth/callback?"*code=*) ;;
  *) fail "Keycloak sent the sign-in to ${next%%\?*}" ;;
esac

xnat_login=$(in_app '
import sys, httpx
app = "http://localhost:8001"
callback, login_cookie, user = sys.stdin.buffer.read().decode().split("\0")[:-1]
r = httpx.get(app + "/auth/callback?" + callback.split("?", 1)[1],
              headers={"cookie": login_cookie}, timeout=60)
assert r.status_code == 303, f"/auth/callback answered {r.status_code}: {r.text[:300]}"
cookies = [c.split(";")[0] for c in r.headers.get_list("set-cookie")]
session = next((c for c in cookies if c.startswith("data_explorer_session=")), None)
assert session, "/auth/callback set no session cookie"
me = httpx.get(app + "/api/me", headers={"cookie": session}, timeout=60)
assert me.status_code == 200, f"/api/me answered {me.status_code}: {me.text[:300]}"
named = me.json()["username"]
assert named == user, f"/api/me named {named}"
found = httpx.get(app + "/api/projects", headers={"cookie": session}, timeout=120)
assert found.status_code == 200, f"/api/projects answered {found.status_code}: {found.text[:300]}"
assert isinstance(found.json().get("projects"), list), "/api/projects listed no projects"
print(me.json()["xnatLogin"])
' "$next" "$login_cookie" "$user") || fail "the test user's sign-in did not reach their XNAT projects"

# shellcheck disable=SC2016 # expanded by sh inside the pod
code=$(curl_config_request admin "$XNAT_ADMIN_PASSWORD" GET "http://localhost:8080/xapi/users/$xnat_login" |
  $KUBECTL exec -i -n "$XNAT_NS" xnat-0 -c xnat -- curl -s --max-time 30 \
    --config - -o /dev/null -w '%{http_code}')
[ "$code" = 200 ] || fail "XNAT has no account $xnat_login ($code) after the app read projects as $user"
echo "Data Explorer smoke test passed: $user signed in and read their XNAT projects"
