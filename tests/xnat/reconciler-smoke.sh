#!/usr/bin/env bash
# reconciler-smoke.sh — check the XNAT role reconciler against a deployed XNAT
# and Keycloak, across one switch of enable_xnat off and on again.
#
# Usage: reconciler-smoke.sh never-on | on | off | on-again
#   never-on  Run after the XNAT playbook ran with enable_xnat off on a cluster
#             that never had XNAT. The XNAT namespace was not created.
#   on        The reconciler is ready, its first Keycloak check and its first
#             full read of XNAT succeeded, and neither service refused it.
#   off       Run after enable_xnat is switched off. The reconciler's Deployment
#             and Secrets are gone and its XNAT account is disabled. Then a test
#             user is set up: a Keycloak user in /scout-admin and an XNAT account
#             linked to it, so the reconciler's start-up read finds the link.
#   on-again  Run after enable_xnat is switched back on. The reconciler's XNAT
#             account is enabled again, the test user gets Administrator, and
#             loses it after leaving /scout-admin.
#
# Settings (environment):
#   KC_URL               Keycloak base URL, reachable from where the script runs
#   KC_ADMIN_PASSWORD    password of the Keycloak master-realm user "admin"
#   XNAT_ADMIN_PASSWORD  password of the XNAT account "admin"
#   KUBECTL              kubectl command (default: kubectl)
#   XNAT_NAMESPACE       default: xnat
#   WAIT_SECONDS         how long to wait for each change (default: 240)
#
# The test user's Keycloak username is kept in a file between the off and
# on-again runs (STATE_FILE, default: $TMPDIR/xnat-reconciler-smoke.user).
set -euo pipefail

source "$(dirname "${BASH_SOURCE[0]}")/curl-config.sh"

KUBECTL=${KUBECTL:-kubectl}
NS=${XNAT_NAMESPACE:-xnat}
WAIT=${WAIT_SECONDS:-240}
STATE_FILE=${STATE_FILE:-${TMPDIR:-/tmp}/xnat-reconciler-smoke.user}
REALM=scout
GROUP=scout-admin
ROLE=Administrator
RECONCILER=xnat-role-reconciler
RECONCILER_LOGIN=xnat-role-reconciler
METRIC=scout_xnat_role_reconciler
: "${KC_URL:?}" "${KC_ADMIN_PASSWORD:?}" "${XNAT_ADMIN_PASSWORD:?}"

log() { echo "[$(date -u +%H:%M:%S)] $*"; }
fail() { echo "FAIL: $*" >&2; exit 1; }

# wait_for <description> <command...>: retry the command every 5 s until it
# succeeds or WAIT seconds pass.
wait_for() {
  local what=$1 deadline=$((SECONDS + WAIT))
  shift
  until "$@"; do
    [ "$SECONDS" -lt "$deadline" ] || fail "timed out after ${WAIT}s: $what"
    sleep 5
  done
  log "ok: $what"
}

# xnat <method> <path> [json body]: call XNAT's REST API as admin from inside
# the XNAT pod. Prints the HTTP status on the first line, then the body.
# shellcheck disable=SC2016 # expanded by sh inside the pod
xnat() {
  curl_config_request admin "$XNAT_ADMIN_PASSWORD" "$1" "http://localhost:8080$2" "${3:-}" |
    $KUBECTL exec -i -n "$NS" xnat-0 -c xnat -- sh -c '
      set -eu
      out=$(mktemp)
      trap "rm -f \"$out\"" EXIT
      curl -s --max-time 30 --config - -o "$out" -w "%{http_code}\n"
      cat "$out"'
}

xnat_ok() {
  local out
  out=$(xnat "$@")
  [[ $(head -1 <<<"$out") =~ ^2 ]] || fail "XNAT $1 $2: $(head -1 <<<"$out")"
  tail -n +2 <<<"$out"
}

account_enabled() { xnat_ok GET "/xapi/users/$1" | jq -r .enabled; }
gone() { [ -z "$($KUBECTL get "$@" -n "$NS" --ignore-not-found -o name)" ]; }
# role_held <login>: prints true or false; fails when XNAT does not answer.
role_held() { xnat_ok GET "/xapi/users/$1/roles" | jq --arg r "$ROLE" 'index($r) != null'; }
has_role() { [ "$(role_held "$1")" = true ]; }
lacks_role() { [ "$(role_held "$1")" = false ]; }

xnat_sql() {
  local pod
  pod=$($KUBECTL get pod -n "$NS" -l cnpg.io/cluster=xnat-postgres,cnpg.io/instanceRole=primary -o name)
  [ -n "$pod" ] || fail "no primary pod of the XNAT PostgreSQL cluster"
  $KUBECTL exec -n "$NS" "$pod" -c postgres -- psql -v ON_ERROR_STOP=1 -qtA -d xnat -c "$1"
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

kc_user_id() { kc GET "/users?username=$1&exact=true" | jq -r '.[0].id // empty'; }
kc_group_id() { kc GET "/groups?search=$GROUP&exact=true" | jq -r --arg g "$GROUP" '.[] | select(.name == $g) | .id'; }

metrics() {
  $KUBECTL exec -n "$NS" "deploy/$RECONCILER" -- python -c \
    'import urllib.request; print(urllib.request.urlopen("http://localhost:8080/metrics", timeout=10).read().decode())'
}

first_reads_done() {
  local m
  m=$(metrics) || return 1
  # A refused XNAT sign-in stops the reconciler's XNAT requests for hours.
  ! grep -q "^${METRIC}_credentials_rejected{service=\"xnat\"} 1" <<<"$m" ||
    fail "xnat refused the reconciler's credentials"
  grep -q "^${METRIC}_last_check_success_timestamp_seconds " <<<"$m" &&
    grep -q "^${METRIC}_full_read_complete_timestamp_seconds{" <<<"$m"
}

check_running() {
  $KUBECTL rollout status "deploy/$RECONCILER" -n "$NS" --timeout="${WAIT}s"
  wait_for "first Keycloak check and first full XNAT read" first_reads_done
  local m
  m=$(metrics)
  for service in xnat keycloak; do
    grep -q "^${METRIC}_credentials_rejected{service=\"$service\"} 0" <<<"$m" ||
      fail "$service refused the reconciler's credentials"
  done
  log "ok: neither service refused the reconciler"
}

phase_never_on() {
  [ -z "$($KUBECTL get namespace "$NS" --ignore-not-found -o name)" ] ||
    fail "namespace $NS exists"
  log "ok: namespace $NS not created"
}

phase_on() {
  check_running
}

phase_off() {
  gone "deploy/$RECONCILER" || fail "Deployment still present"
  for secret in "$RECONCILER-keycloak" "$RECONCILER-xnat"; do
    gone "secret/$secret" || fail "Secret $secret still present"
  done
  log "ok: Deployment and Secrets removed"
  local enabled
  enabled=$(account_enabled "$RECONCILER_LOGIN")
  [ "$enabled" = false ] || fail "XNAT account $RECONCILER_LOGIN: enabled=${enabled:-unreadable}, want false"
  log "ok: XNAT account $RECONCILER_LOGIN disabled"

  local user group_id user_id password
  user="xnat-smoke-$(date +%s)"
  kc POST /users "$(jq -nc --arg u "$user" '{username: $u, enabled: true, email: ($u + "@example.test"), emailVerified: true, firstName: "Smoke", lastName: "Test"}')" >/dev/null
  user_id=$(kc_user_id "$user")
  group_id=$(kc_group_id)
  [ -n "$user_id" ] || fail "Keycloak user $user not found after creating it"
  [ -n "$group_id" ] || fail "Keycloak group $GROUP not found"
  kc PUT "/users/$user_id/groups/$group_id" >/dev/null
  password=$(openssl rand -hex 16)
  xnat_ok POST /xapi/users "$(printf '%s' "$password" | jq -Rsc --arg u "$user" \
    '. as $p | {username: $u, password: $p, email: ($u + "@example.test"), firstName: "Smoke", lastName: "Test", enabled: true, verified: true}')" >/dev/null
  # The openid plugin writes this row on a user's first sign-in; no REST call can.
  xnat_sql "INSERT INTO xhbm_xdat_user_auth (created, disabled, enabled, timestamp, auth_method, auth_method_id, auth_user, xdat_username, failed_login_attempts) VALUES (now(), to_timestamp(0), true, now(), 'openid', 'keycloak', '$user', '$user', 0)"
  lacks_role "$user" || fail "$user has $ROLE before the reconciler runs"
  echo "$user" >"$STATE_FILE"
  log "ok: test user $user in /$GROUP with a linked XNAT account"
}

phase_on_again() {
  local user user_id group_id enabled
  user=$(cat "$STATE_FILE")
  enabled=$(account_enabled "$RECONCILER_LOGIN")
  [ "$enabled" = true ] || fail "XNAT account $RECONCILER_LOGIN: enabled=${enabled:-unreadable}, want true"
  log "ok: XNAT account $RECONCILER_LOGIN enabled again"
  check_running
  wait_for "$user granted $ROLE" has_role "$user"
  user_id=$(kc_user_id "$user")
  group_id=$(kc_group_id)
  [ -n "$user_id" ] && [ -n "$group_id" ] || fail "Keycloak user $user or group $GROUP not found"
  kc DELETE "/users/$user_id/groups/$group_id" >/dev/null
  wait_for "$user lost $ROLE after leaving /$GROUP" lacks_role "$user"
}

case "${1:-}" in
  never-on) phase_never_on ;;
  on) phase_on ;;
  off) phase_off ;;
  on-again) phase_on_again ;;
  *) echo "usage: $0 never-on | on | off | on-again" >&2; exit 2 ;;
esac
