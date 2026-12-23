#!/usr/bin/env bash
# account-sync-e2e.sh — check XNAT account sync (ADR 0049) against a deployed
# XNAT, Keycloak and XNAT role reconciler. Switches account sync with
# `helm upgrade --reuse-values` and rolls the release back to the revision it
# found when it exits.
#
# Usage: account-sync-e2e.sh all | off | dry-run | live
#   all      every scenario below in order, in one process
#   off      account sync off (the default deploy): U1 gets no XNAT account;
#            then reconciler-smoke.sh on passes
#   dry-run  account sync and its own dry-run on: U1's create call is planned
#            and logged, nothing is created
#   live     the scenarios live-create (without the browser sign-in) and
#            live-offboard: creates for the run's users U1 and U2, then one
#            disable and one enable of U1's account; live account sync also
#            creates an account for every other approved Keycloak user. Needs
#            ALLOW_LIVE=true and no browser
#   The scenarios live-hand-change, live-reuse, live-no-profile,
#   live-signin-first, live-group-missing and off-again, and the sign-in
#   check of live-create, run only within `all`: the sign-in needs a browser
#   (tests/auth, after `npm ci`). Live account sync changes the XNAT accounts
#   of every Keycloak user of the Scout, not only the run's users.
#
# Settings (environment):
#   KC_URL, KC_ADMIN_PASSWORD, XNAT_ADMIN_PASSWORD, KUBECTL, XNAT_NAMESPACE,
#   WAIT_SECONDS          as in reconciler-smoke.sh
#   HELM                  helm command (default: helm)
#   CHART                 the reconciler's chart (default: helm/xnat-role-reconciler)
#   ALLOW_LIVE            true to run `all` or `live`: live account sync creates,
#                         disables and enables the XNAT accounts of every user;
#                         only on a Scout nobody else uses
#   ALLOW_GROUP_RENAME    true to run live-group-missing, which renames
#                         /scout-user for about two minutes; only on a Scout
#                         nobody else uses. Otherwise the scenario is skipped.
#   SCOUT_HOSTNAME, TEST_USER_PASSWORD, AUTHORIZED_USER_USERNAME,
#   UNAUTHORIZED_USER_USERNAME   for the Playwright global set-up (all only)
#
# Every Keycloak user the script makes has a random suffix and is deleted on
# exit; XNAT cannot delete an account, so the script disables the run's XNAT
# accounts instead. In mode `all` only, the script also disables the account of
# AUTHORIZED_USER_USERNAME when the run created it; in mode `live`, accounts
# made for users other than the run's stay enabled. Output names only the
# run's own users.
set -euo pipefail

source "$(dirname "${BASH_SOURCE[0]}")/curl-config.sh"

HERE=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)
ROOT=$(cd "$HERE/../.." && pwd)
KUBECTL=${KUBECTL:-kubectl}
HELM=${HELM:-helm}
CHART=${CHART:-$ROOT/helm/xnat-role-reconciler}
NS=${XNAT_NAMESPACE:-xnat}
WAIT=${WAIT_SECONDS:-240}
REALM=scout
RECONCILER=xnat-role-reconciler
METRIC=scout_xnat_role_reconciler
READ_INTERVAL_ENV=XNAT_ROLE_RECONCILER_PENDING_READ_INTERVAL_SECONDS
: "${KC_URL:?}" "${KC_ADMIN_PASSWORD:?}" "${XNAT_ADMIN_PASSWORD:?}"

SUFFIX=$(openssl rand -hex 4)
PASSWORD=$(openssl rand -hex 16)
U1="u1-$SUFFIX@example.org"
U2="u2-$SUFFIX"
U3="u3-$SUFFIX"
U4="u4-$SUFFIX"
U5="u5-$SUFFIX"
NAME_TAG=$(tr 0-9 g-p <<<"$SUFFIX")
MADE=()
PROFILE_VALUES=()
AUTHORIZED_HAD_ACCOUNT=""
SWITCHED=false
START_SYNC=""
START_DRY_RUN=""
START_INTERVAL=""
START_REVISION=""
RENAMED_GROUP=""
RUN_START=$(date -u +%Y-%m-%dT%H:%M:%SZ)
SCENARIO_START=$RUN_START
SKIPPED=()

# Every kubectl and helm call is bounded; rollout status has its own limit.
read -ra KUBECTL_CMD <<<"$KUBECTL"
read -ra HELM_CMD <<<"$HELM"
k() { timeout 120 "${KUBECTL_CMD[@]}" "$@"; }
helm_upgrade() {
  timeout 300 "${HELM_CMD[@]}" upgrade "$RECONCILER" "$CHART" -n "$NS" --reuse-values --timeout 4m \
    --set "accountSync.enabled=$1,accountSync.dryRun=$2" >/dev/null
}
helm_rollback() {
  timeout 300 "${HELM_CMD[@]}" rollback "$RECONCILER" "$START_REVISION" -n "$NS" --timeout 4m >/dev/null
}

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

# The openid plugin's rule: every character outside letters, digits, - _ ' .
# becomes _ (scout_xnat_role_reconciler.rules.derived_login).
derived_login() { echo "${1//[!A-Za-z0-9_.\'-]/_}"; }

# xnat_as <user> <password> <method> <path> [json body]: XNAT's REST API from
# inside the XNAT pod. Prints the HTTP status on the first line, then the body.
# shellcheck disable=SC2016 # expanded by sh inside the pod
xnat_as() {
  curl_config_request "$1" "$2" "$3" "http://localhost:8080$4" "${5:-}" |
    k exec -i -n "$NS" xnat-0 -c xnat -- sh -c '
      set -eu
      out=$(mktemp)
      trap "rm -f \"$out\"" EXIT
      curl -s --max-time 30 --config - -o "$out" -w "%{http_code}\n"
      cat "$out"'
}

xnat() { xnat_as admin "$XNAT_ADMIN_PASSWORD" "$@"; }

xnat_ok() {
  local out
  out=$(xnat "$@")
  [[ $(head -1 <<<"$out") =~ ^2 ]] || fail "XNAT $1 $2: $(head -1 <<<"$out")"
  tail -n +2 <<<"$out"
}

# account_field <login> <field>: prints the field of the account, or "absent"
# when XNAT has no account with that login. The trailing slash keeps XNAT from
# reading a login ending such as .org as a format.
account_field() {
  local out status
  out=$(xnat GET "/xapi/users/$1/")
  status=$(head -1 <<<"$out")
  case "$status" in
    2*) tail -n +2 <<<"$out" | jq -r --arg f "$2" '.[$f]' ;;
    404 | 500)
      [ "$(xnat_ok GET /xapi/users | jq --arg l "$1" 'index($l) == null')" = true ] ||
        fail "XNAT GET /xapi/users/$1/: $status for a login XNAT lists"
      echo absent
      ;;
    *) fail "XNAT GET /xapi/users/$1/: $status" ;;
  esac
}

account_is() { [ "$(account_field "$1" enabled)/$(account_field "$1" verified)" = "$2" ]; }
no_account() { [ "$(account_field "$1" enabled)" = absent ]; }

# keycloak_links <login>: the Keycloak usernames the account's auth rows name.
keycloak_links() {
  xnat_ok GET "/xapi/users/authDetails/$1/" |
    jq -r '[.[] | select(.authMethod == "openid" and .authMethodId == "keycloak") | .authUser] | sort | join(",")'
}

linked_account() {
  local login
  login=$(derived_login "$1")
  account_is "$login" true/true && [ "$(keycloak_links "$login")" = "$1" ]
}

role_held() { xnat_ok GET "/xapi/users/$1/roles" | jq 'index("Administrator") != null'; }
has_admin_role() { [ "$(role_held "$1")" = true ]; }
lacks_admin_role() { [ "$(role_held "$1")" = false ]; }

# xnat_logins_starting <prefix>: how many XNAT logins start with the prefix.
xnat_logins_starting() {
  xnat_ok GET /xapi/users | jq --arg p "$1" '[.[] | select(startswith($p))] | length'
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

# kc <method> <path> [json body]: the Keycloak admin API for the realm.
kc() {
  local token
  token=$(kc_token)
  {
    curl_config_request '' '' "$1" "$KC_URL/admin/realms/$REALM$2" "${3:-}"
    curl_config_line header "Authorization: Bearer $token"
  } | curl -fsS --max-time 30 --config -
}

kc_user_id() { kc GET "/users?username=$(jq -rn --arg u "$1" '$u|@uri')&exact=true" | jq -r '.[0].id // empty'; }
kc_group_id() { kc GET "/groups?search=$1&exact=true" | jq -r --arg g "$1" '.[] | select(.name == $g) | .id'; }

# make_user <username> <group> [no-last-name|no-email]: a Keycloak user with a
# password, names and email, in one top-level group.
make_user() {
  local body user_id group_id first="Sync$NAME_TAG" last="Test$NAME_TAG" email="${1//@/-}@example.test"
  body=$(printf '%s' "$PASSWORD" | jq -Rsc --arg u "$1" --arg n "${3:-}" --arg f "$first" --arg l "$last" --arg e "$email" '
    . as $p | {username: $u, enabled: true, emailVerified: true, firstName: $f,
     credentials: [{type: "password", value: $p, temporary: false}]}
    + (if $n == "no-last-name" then {} else {lastName: $l} end)
    + (if $n == "no-email" then {} else {email: $e} end)')
  kc POST /users "$body" >/dev/null
  MADE+=("$1")
  PROFILE_VALUES+=("$first")
  [ "${3:-}" = no-last-name ] || PROFILE_VALUES+=("$last")
  [ "${3:-}" = no-email ] || PROFILE_VALUES+=("$email")
  user_id=$(kc_user_id "$1")
  group_id=$(kc_group_id "$2")
  [ -n "$user_id" ] || fail "Keycloak user $1 not found after creating it"
  [ -n "$group_id" ] || fail "Keycloak group /$2 not found"
  kc PUT "/users/$user_id/groups/$group_id" >/dev/null
  log "made Keycloak user $1 in /$2"
}

join_group() {
  kc PUT "/users/$(kc_user_id "$1")/groups/$(kc_group_id "$2")" >/dev/null
  log "$1 joined /$2"
}

leave_approval_groups() {
  local user_id group
  user_id=$(kc_user_id "$1")
  for group in scout-user scout-admin; do
    kc DELETE "/users/$user_id/groups/$(kc_group_id "$group")" >/dev/null 2>&1 || true
  done
  log "$1 left /scout-user and /scout-admin"
}

delete_user() {
  local user_id
  user_id=$(kc_user_id "$1") || return 1
  [ -z "$user_id" ] || kc DELETE "/users/$user_id" >/dev/null
}

metrics() {
  k exec -n "$NS" "deploy/$RECONCILER" -- python -c \
    'import urllib.request; print(urllib.request.urlopen("http://localhost:8080/metrics", timeout=10).read().decode())'
}

# metric <name> [label="value",...]: the sum of the series that carry every
# label given, or "absent" when there is none.
metric() {
  local m
  m=$(metrics) || return 1
  awk -v name="${METRIC}_$1" -v want="${2:-}" '
    { key = $1; base = key; sub(/\{.*/, "", base) }
    base == name {
      n = split(want, w, ","); ok = 1
      for (i = 1; i <= n; i++) if (!index(key, "{" w[i]) && !index(key, "," w[i])) ok = 0
      if (ok) { sum += $2; found = 1 }
    }
    END { if (found) printf "%.6f\n", sum; else print "absent" }' <<<"$m"
}

# number <name> [labels]: the metric's value; fails when it is absent or unread.
number() {
  local value
  value=$(metric "$@") && [ "$value" != absent ] && echo "$value"
}

# moved_past <value> <name> [labels]: the metric is now above the value.
moved_past() {
  local now
  now=$(number "${@:2}") && awk -v a="$now" -v b="$1" 'BEGIN { exit !(a > b) }'
}

metric_at_least() {
  local value
  value=$(number "$1" "$2") && awk -v v="$value" -v min="$3" 'BEGIN { exit !(v >= min) }'
}

startup_fill_done() {
  local m
  m=$(metrics) || return 1
  ! grep -q "^${METRIC}_credentials_rejected{service=\"xnat\"} 1" <<<"$m" ||
    fail "xnat refused the reconciler's credentials"
  grep -q "^${METRIC}_full_read_complete_timestamp_seconds{kind=\"startup_fill\"}" <<<"$m"
}

# wait_checks <n>: wait until n more Keycloak checks have completed.
wait_checks() {
  local i before
  for ((i = 0; i < $1; i++)); do
    before=$(number last_check_success_timestamp_seconds) ||
      fail "cannot read the reconciler's last Keycloak check time"
    wait_for "one Keycloak check" moved_past "$before" last_check_success_timestamp_seconds
  done
}

# wait_profiles_read: wait until the next read of every account's flags.
wait_profiles_read() {
  local before
  before=$(number request_duration_seconds_count 'call="profiles"') ||
    fail "cannot read the reconciler's count of flag reads"
  wait_for "one read of every account's flags" \
    moved_past "$before" request_duration_seconds_count 'call="profiles"'
}

deploy_env() {
  k get "deploy/$RECONCILER" -n "$NS" -o json |
    jq -r --arg n "$1" '.spec.template.spec.containers[0].env[] | select(.name == $n) | .value'
}

check_ready() {
  $KUBECTL rollout status "deploy/$RECONCILER" -n "$NS" --timeout="${WAIT}s"
  wait_for "start-up fill" startup_fill_done
}

# switch <enabled> <dry-run>: set account sync's two values, read every
# account's flags each minute, wait for the start-up fill.
switch() {
  check_log_private
  SWITCHED=true
  helm_upgrade "$1" "$2" || fail "helm upgrade with accountSync.enabled=$1, accountSync.dryRun=$2"
  k set env "deploy/$RECONCILER" -n "$NS" "$READ_INTERVAL_ENV=60" >/dev/null ||
    fail "kubectl set env $READ_INTERVAL_ENV=60"
  check_ready
  [ "$(deploy_env XNAT_ROLE_RECONCILER_ACCOUNT_SYNC)/$(deploy_env XNAT_ROLE_RECONCILER_ACCOUNT_SYNC_DRY_RUN)" = "$1/$2" ] ||
    fail "the Deployment does not show accountSync.enabled=$1, accountSync.dryRun=$2"
  log "account sync: enabled=$1 dryRun=$2"
}

reconciler_log() { k logs "deploy/$RECONCILER" -n "$NS" --since-time="$1"; }

# check_log_private: the running pod's log since the run started holds no first
# name, last name or email of the run's users (ADR 0049). Prints only a count.
check_log_private() {
  local lines count
  [ "${#PROFILE_VALUES[@]}" -gt 0 ] || return 0
  lines=$(reconciler_log "$RUN_START") || fail "cannot read the reconciler's log"
  count=$(grep -cFf <(printf '%s\n' "${PROFILE_VALUES[@]}") <<<"$lines") ||
    [ $? -eq 1 ] || fail "cannot search the reconciler's log"
  [ "$count" -eq 0 ] ||
    fail "$count reconciler log lines hold a first name, last name or email of the run's users"
  log "ok: no first name, last name or email of the run's users in the reconciler's log"
}

# logged <event> <key=value>...: a log line of the event since the scenario
# started carries every field given, compared as whole fields.
logged() {
  local name=$1 lines
  shift
  lines=$(reconciler_log "$SCENARIO_START") || fail "cannot read the reconciler's log"
  awk -v want="event=$name $*" '
    BEGIN { n = split(want, w, " ") }
    { delete have; for (i = 1; i <= NF; i++) have[$i] = 1
      ok = 1; for (i = 1; i <= n; i++) if (!(w[i] in have)) ok = 0
      if (ok) found = 1 }
    END { exit !found }' <<<"$lines"
}

# sign_in <username>: the Playwright spec signs the user in to XNAT through
# Keycloak and checks that XNAT signed in the derived XNAT login.
sign_in() {
  (cd "$ROOT/tests/auth" &&
    KEYCLOAK_ADMIN_PASSWORD=$KC_ADMIN_PASSWORD XNAT_SYNC_USERNAME=$1 XNAT_SYNC_PASSWORD=$PASSWORD \
      XNAT_SYNC_LOGIN=$(derived_login "$1") \
      timeout 600 npx playwright test tests/xnat-account-sync.spec.ts --reporter=line) ||
    fail "browser sign-in of $1 to XNAT"
  log "ok: $1 signed in to XNAT as $(derived_login "$1")"
}

begin() {
  SCENARIO_START=$(date -u +%Y-%m-%dT%H:%M:%SZ)
  log "=== scenario $1"
}

ensure_u1() {
  [ -n "$(kc_user_id "$U1")" ] || make_user "$U1" scout-user
}

scenario_off() {
  begin off
  [ "$(deploy_env XNAT_ROLE_RECONCILER_ACCOUNT_SYNC)" = false ] ||
    fail "account sync is not off in the default deploy"
  check_ready
  ensure_u1
  wait_checks 2
  no_account "$(derived_login "$U1")" || fail "account sync off, yet $U1 has an XNAT account"
  log "ok: no XNAT account for $U1 with account sync off"
  bash "$HERE/reconciler-smoke.sh" on
}

scenario_dry_run() {
  begin dry-run
  switch true true
  ensure_u1
  wait_for "event=account_planned action=create for $U1" \
    logged account_planned action=create "keycloak_user=$U1" "login=$(derived_login "$U1")"
  wait_for "planned_account_changes{action=create} at least 1" \
    metric_at_least planned_account_changes 'action="create"' 1
  no_account "$(derived_login "$U1")" || fail "dry-run created an XNAT account for $U1"
  log "ok: no XNAT account for $U1 in dry-run"
}

scenario_live_create() {
  begin live-create
  switch true false
  make_user "$U2" scout-user
  wait_for "$U1 has an enabled, verified, linked XNAT account" linked_account "$U1"
  wait_for "$U2 has an enabled, verified, linked XNAT account" linked_account "$U2"
}

# check_one_account_after_signin: U1's browser sign-in through the openid
# plugin finds the account that live-create made and makes no second one.
check_one_account_after_signin() {
  sign_in "$U1"
  [ "$(xnat_logins_starting "$(derived_login "$U1")")" = 1 ] || fail "$U1 has more than one XNAT account"
  log "ok: one XNAT account for $U1 after the sign-in"
}

# token_status <alias> <secret>: XNAT's answer to a request signed in with an
# alias token.
token_status() { xnat_as "$1" "$2" GET /xapi/users/username | head -1; }

scenario_live_offboard() {
  begin live-offboard
  local login token alias secret
  login=$(derived_login "$U1")
  token=$(xnat_ok GET "/data/services/tokens/issue/user/$login")
  alias=$(jq -r .alias <<<"$token")
  secret=$(jq -r .secret <<<"$token")
  [ -n "$alias" ] && [ "$alias" != null ] || fail "XNAT issued no alias token for $login"
  [ "$(token_status "$alias" "$secret")" = 200 ] || fail "the alias token of $login is refused while enabled"
  leave_approval_groups "$U1"
  wait_for "$login disabled after offboarding" account_is "$login" false/true
  [ "$(token_status "$alias" "$secret")" = 401 ] || fail "the alias token of $login is not refused while disabled"
  log "ok: the alias token of $login answers 401"
  join_group "$U1" scout-user
  wait_for "$login enabled after approval again" account_is "$login" true/true
  [ "$(token_status "$alias" "$secret")" = 200 ] || fail "the alias token of $login is refused after the enable"
  log "ok: the alias token of $login answers 200 again"
}

scenario_live_hand_change() {
  begin live-hand-change
  local l1 l2
  l1=$(derived_login "$U1")
  l2=$(derived_login "$U2")
  xnat_ok PUT "/xapi/users/$l1/enabled/false" >/dev/null
  wait_profiles_read
  wait_for "$l1 enabled again after a hand disable" account_is "$l1" true/true
  leave_approval_groups "$U2"
  wait_for "event=account_disabled for $U2" logged account_disabled "login=$l2" "keycloak_user=$U2"
  xnat_ok PUT "/xapi/users/$l2/enabled/true" >/dev/null
  wait_profiles_read
  wait_for "$l2 disabled again after a hand enable" account_is "$l2" false/true
  xnat_ok PUT "/xapi/users/$l1/enabled/false" >/dev/null
  xnat_ok PUT "/xapi/users/$l1/verified/false" >/dev/null
  wait_profiles_read
  wait_for "$l1 enabled and verified again after a lockout-style disable" account_is "$l1" true/true
}

scenario_live_reuse() {
  begin live-reuse
  local login
  login=$(derived_login "$U1")
  join_group "$U1" scout-admin
  wait_for "$login granted Administrator" has_admin_role "$login"
  delete_user "$U1"
  wait_for "event=account_disabled for $U1" logged account_disabled "login=$login" "keycloak_user=$U1"
  wait_for "$login lost Administrator" lacks_admin_role "$login"
  make_user "$U1" scout-admin
  wait_for "event=account_enabled for the re-created $U1" \
    logged account_enabled "login=$login" "keycloak_user=$U1"
  wait_for "$login enabled, verified and linked for the re-created $U1" linked_account "$U1"
  wait_for "$login granted Administrator again" has_admin_role "$login"
  ! logged account_blocked "keycloak_user=$U1" || fail "account sync blocked the re-created $U1"
  log "ok: $login enabled again for the re-created $U1"
}

scenario_live_no_profile() {
  begin live-no-profile
  make_user "$U3" scout-user no-last-name
  wait_for "$U3 has an enabled, verified, linked XNAT account" linked_account "$U3"
  [ "$(account_field "$(derived_login "$U3")" lastName)" = "$U3" ] ||
    fail "the XNAT account of $U3 does not have the Keycloak username as its last name"
  log "ok: $U3 without a last name got the Keycloak username as its last name"
  make_user "$U5" scout-user no-email
  wait_for "event=account_blocked reason=no_profile for $U5" \
    logged account_blocked "keycloak_user=$U5" reason=no_profile
}

scenario_live_signin_first() {
  begin live-signin-first
  local login
  login=$(derived_login "$U4")
  switch true true
  make_user "$U4" scout-user
  sign_in "$U4"
  begin live-signin-first-live
  switch true false
  wait_checks 2
  [ "$(xnat_logins_starting "$login")" = 1 ] || fail "$U4 has more than one XNAT account"
  [ "$(keycloak_links "$login")" = "$U4" ] || fail "$login does not have exactly one Keycloak auth link to $U4"
  ! logged account_created "keycloak_user=$U4" || fail "account sync created a second account for $U4"
  ! logged account_blocked "keycloak_user=$U4" || fail "account sync blocked $U4"
  log "ok: account sync left the account of $U4 from the first sign-in alone"
}

scenario_live_group_missing() {
  begin live-group-missing
  if [ "${ALLOW_GROUP_RENAME:-}" != true ]; then
    SKIPPED+=(live-group-missing)
    log "SKIP live-group-missing: set ALLOW_GROUP_RENAME=true on a Scout nobody else uses"
    return
  fi
  local group_id before after
  group_id=$(kc_group_id scout-user)
  before=$(run_flags) || fail "cannot read the run's account flags"
  RENAMED_GROUP="scout-user-$SUFFIX"
  kc PUT "/groups/$group_id" "$(jq -nc --arg n "$RENAMED_GROUP" '{name: $n}')" >/dev/null
  log "renamed /scout-user to /$RENAMED_GROUP"
  wait_for "approval_group_unavailable{group=/scout-user} is 1" \
    metric_at_least approval_group_unavailable 'group="/scout-user"' 1
  wait_checks 1
  wait_profiles_read
  after=$(run_flags) || fail "cannot read the run's account flags"
  [ "$after" = "$before" ] || fail "a flag of the run's accounts changed while /scout-user was missing"
  log "ok: no flag of the run's accounts changed while /scout-user was missing"
  rename_group_back || fail "could not rename /$RENAMED_GROUP back to /scout-user"
  wait_for "approval_group_unavailable has no /scout-user sample" approval_group_back
}
approval_group_back() {
  local value
  value=$(metric approval_group_unavailable 'group="/scout-user"') && [ "$value" = absent ]
}

rename_group_back() {
  [ -n "$RENAMED_GROUP" ] || return 0
  kc PUT "/groups/$(kc_group_id "$RENAMED_GROUP")" '{"name": "scout-user"}' >/dev/null || return 1
  RENAMED_GROUP=""
  log "renamed the group back to /scout-user"
}

# run_flags: the enabled and verified flags of the run's XNAT accounts; fails
# when a read fails.
run_flags() {
  local user login enabled verified
  for user in "$U1" "$U2" "$U4"; do
    login=$(derived_login "$user")
    enabled=$(account_field "$login" enabled) || return 1
    verified=$(account_field "$login" verified) || return 1
    echo "$user $enabled/$verified"
  done
}

scenario_off_again() {
  begin off-again
  local before after event
  before=$(run_flags) || fail "cannot read the run's account flags"
  grep -qx "$U2 false/true" <<<"$before" || fail "$U2's account is not disabled when off-again starts"
  switch false false
  join_group "$U2" scout-user
  wait_checks 3
  after=$(run_flags) || fail "cannot read the run's account flags"
  [ "$after" = "$before" ] || fail "an account's flags changed after account sync was switched off"
  for event in account_created account_disabled account_enabled account_verified; do
    ! logged "$event" || fail "event=$event logged with account sync off"
  done
  log "ok: accounts keep their flags with account sync off"
}

# The reconciler's log lines that name only this run's users; other lines are
# counted, not printed.
print_run_log() {
  local users=" ${MADE[*]:-} " logins="" user
  for user in "${MADE[@]}"; do logins+=" $(derived_login "$user")"; done
  echo "=== reconciler log since $RUN_START, lines of this run's users"
  reconciler_log "$RUN_START" 2>/dev/null | awk -v users="$users" -v logins="$logins " '
    { named = 0; other = 0
      for (i = 1; i <= NF; i++) {
        if ($i ~ /^keycloak_user=/) { named = 1; if (!index(users, " " substr($i, 15) " ")) other = 1 }
        if ($i ~ /^login=/) { named = 1; if (!index(logins, " " substr($i, 7) " ")) other = 1 }
      }
      if (named && !other) print; else skipped++ }
    END { printf "%d other lines not printed\n", skipped }' || true
}

# record_authorized_account: whether AUTHORIZED_USER_USERNAME has an XNAT
# account before live account sync can create one.
record_authorized_account() {
  local enabled
  enabled=$(account_field "$(derived_login "$AUTHORIZED_USER_USERNAME")" enabled) ||
    fail "cannot read the XNAT account of AUTHORIZED_USER_USERNAME"
  if [ "$enabled" = absent ]; then AUTHORIZED_HAD_ACCOUNT=false; else AUTHORIZED_HAD_ACCOUNT=true; fi
}

record_start() {
  local env
  env=$(k get "deploy/$RECONCILER" -n "$NS" -o json) || fail "cannot read deployment/$RECONCILER in $NS"
  START_SYNC=$(jq -r '.spec.template.spec.containers[0].env[] | select(.name == "XNAT_ROLE_RECONCILER_ACCOUNT_SYNC") | .value' <<<"$env")
  START_DRY_RUN=$(jq -r '.spec.template.spec.containers[0].env[] | select(.name == "XNAT_ROLE_RECONCILER_ACCOUNT_SYNC_DRY_RUN") | .value' <<<"$env")
  START_INTERVAL=$(jq -r --arg n "$READ_INTERVAL_ENV" '.spec.template.spec.containers[0].env[] | select(.name == $n) | .value' <<<"$env")
  [[ "$START_SYNC/$START_DRY_RUN" =~ ^(true|false)/(true|false)$ ]] ||
    fail "the reconciler's Deployment has no account sync settings; deploy this chart first"
  START_REVISION=$(timeout 120 "${HELM_CMD[@]}" status "$RECONCILER" -n "$NS" -o json | jq -r .version) ||
    fail "cannot read the revision of release $RECONCILER"
  [[ "$START_REVISION" =~ ^[0-9]+$ ]] || fail "release $RECONCILER has no revision number"
}

restore_settings() {
  helm_rollback || return 1
  if [ -n "$START_INTERVAL" ]; then
    k set env "deploy/$RECONCILER" -n "$NS" "$READ_INTERVAL_ENV=$START_INTERVAL" >/dev/null || return 1
  else
    k set env "deploy/$RECONCILER" -n "$NS" "$READ_INTERVAL_ENV-" >/dev/null || return 1
  fi
  $KUBECTL rollout status "deploy/$RECONCILER" -n "$NS" --timeout="${WAIT}s" >/dev/null
}

# disable_run_account <login>: disables the account when XNAT shows it enabled;
# fails when the account may still be enabled. Never exits.
disable_run_account() {
  local out
  out=$(xnat GET "/xapi/users/$1/") || return 1
  if [[ ! $(head -1 <<<"$out") =~ ^2 ]]; then
    out=$(xnat GET /xapi/users) && [[ $(head -1 <<<"$out") =~ ^2 ]] &&
      [ "$(tail -n +2 <<<"$out" | jq --arg l "$1" 'index($l) == null')" = true ]
    return
  fi
  [ "$(tail -n +2 <<<"$out" | jq -r .enabled)" != false ] || return 0
  out=$(xnat PUT "/xapi/users/$1/enabled/false") && [[ $(head -1 <<<"$out") =~ ^2 ]]
}

cleanup() {
  local status=$? user failed=()
  set +e
  print_run_log
  rename_group_back || failed+=("rename /$RENAMED_GROUP back to /scout-user")
  if [ "$SWITCHED" = true ]; then
    restore_settings ||
      failed+=("roll release $RECONCILER back to revision $START_REVISION and set $READ_INTERVAL_ENV=${START_INTERVAL:-unset}")
  fi
  for user in "${MADE[@]}"; do
    delete_user "$user" || failed+=("delete Keycloak user $user")
    disable_run_account "$(derived_login "$user")" ||
      failed+=("disable XNAT account $(derived_login "$user")")
  done
  if [ "$AUTHORIZED_HAD_ACCOUNT" = false ]; then
    disable_run_account "$(derived_login "$AUTHORIZED_USER_USERNAME")" ||
      failed+=("disable XNAT account $(derived_login "$AUTHORIZED_USER_USERNAME")")
  fi
  [ "${#SKIPPED[@]}" -eq 0 ] || log "skipped: ${SKIPPED[*]}"
  if [ "${#failed[@]}" -gt 0 ]; then
    printf 'CLEANUP FAILED, left to do by hand: %s\n' "${failed[@]}" >&2
    [ "$status" -ne 0 ] || status=1
  fi
  exit "$status"
}

case "${1:-}" in
  all)
    [ "${ALLOW_LIVE:-}" = true ] ||
      fail "set ALLOW_LIVE=true to run all: live account sync changes the XNAT accounts of every user"
    : "${AUTHORIZED_USER_USERNAME:?}"
    record_start
    record_authorized_account
    trap cleanup EXIT
    scenario_off
    scenario_dry_run
    scenario_live_create
    check_one_account_after_signin
    scenario_live_offboard
    scenario_live_hand_change
    scenario_live_reuse
    scenario_live_no_profile
    scenario_live_signin_first
    scenario_live_group_missing
    scenario_off_again
    check_log_private
    ;;
  off)
    record_start
    trap cleanup EXIT
    scenario_off
    check_log_private
    ;;
  dry-run)
    record_start
    trap cleanup EXIT
    scenario_dry_run
    check_log_private
    ;;
  live)
    [ "${ALLOW_LIVE:-}" = true ] ||
      fail "set ALLOW_LIVE=true to run live: live account sync changes the XNAT accounts of every user"
    record_start
    trap cleanup EXIT
    ensure_u1
    scenario_live_create
    scenario_live_offboard
    check_log_private
    ;;
  *) echo "usage: $0 all | off | dry-run | live" >&2; exit 2 ;;
esac
log "PASS: account-sync-e2e.sh $1"
