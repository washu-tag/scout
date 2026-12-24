#!/usr/bin/env bash
# network-policy-tests.sh — Verify Scout NetworkPolicies are enforced
#
# Covers these policies:
#   - trino-rw      (scout-extractor): write-path Trino, restricted to the
#                   hl7-transformer and xnat-lake-loader pods on port 8080.
#   - opa-trino     (scout-analytics): the AuthZ decision engine, restricted
#                   to the trino-analytics coordinator and Report Viewer on
#                   port 8181.
#   - trino         (scout-analytics): user-facing Trino.
#   - xnat-role-reconciler (xnat): holds an XNAT Administrator credential, so
#                   it may reach only Keycloak and XNAT, and only Prometheus's
#                   namespace may reach its metrics port.
#   - data-explorer (data-explorer): only Traefik may reach it, so every
#                   request passes oauth2-proxy at the ingress.
#   - staging-guard (every Scout namespace, air-gapped): pods may reach
#                   anything but the staging node, which is a stand-in address
#                   in CI (STAGING_IP), with STAGING_CONTROL_IP unguarded.
#                   JupyterHub's own egress rules leave it out too.
#
# Spins up short-lived pods in different namespaces / with different labels
# and confirms each can or can't reach its target. Runs all test pods in
# parallel and aggregates results, so total runtime is dominated by the
# slowest single test (~20s) rather than the sum of all retries.
#
# Each test pod uses a retry loop because kube-router takes a few seconds
# to incorporate new pod IPs into its allow-ipset, so we want the test to
# express "succeeds when it eventually succeeds" rather than rely on a
# fixed sleep.
#
# Exit 0 if all tests pass, non-zero on any failure.

set -euo pipefail

# ── Colors ────────────────────────────────────────────────────────────────────
RED='\033[0;31m'
GREEN='\033[0;32m'
BOLD='\033[1m'
RESET='\033[0m'

# ── Config ────────────────────────────────────────────────────────────────────
KUBECTL=${KUBECTL:-kubectl}

# Targets. The trino-rw target is the default for queue_test; other tests
# override host/port/path per-test (queue_test args 5-7).
TRINO_RW_HOST=trino-rw.scout-extractor
TRINO_RW_PORT=8080
TRINO_RW_PATH=/v1/info
OPA_HOST=opa-trino.scout-analytics
OPA_PORT=8181
OPA_PATH=/health
REPORT_VIEWER_HOST=report-viewer.scout-analytics
REPORT_VIEWER_PORT=8000
REPORT_VIEWER_PATH=/healthz
DATA_EXPLORER_HOST=data-explorer.data-explorer
DATA_EXPLORER_PORT=8001
DATA_EXPLORER_PATH=/healthz
TRINO_HOST=trino.scout-analytics
TRINO_PATH=/v1/info
TRINO_CLIENT_LABEL='trino.scout.xnat.org/client=true'
KEYCLOAK_HOST=keycloak-service.scout-core
KEYCLOAK_PORT=8080
KEYCLOAK_PATH=/realms/scout
XNAT_HOST=xnat.xnat
XNAT_PORT=80
XNAT_PATH=/xapi/siteConfig/buildInfo
OAUTH2_PROXY_HOST=oauth2-proxy.kube-system
OAUTH2_PROXY_PORT=80
OAUTH2_PROXY_PATH=/ping
XNAT_ROLE_RECONCILER_LABELS='app.kubernetes.io/name=xnat-role-reconciler,app.kubernetes.io/instance=xnat-role-reconciler'
XNAT_ROLE_RECONCILER=deployment/xnat-role-reconciler
STAGING_IP=${STAGING_IP:-192.0.2.10}
STAGING_CONTROL_IP=${STAGING_CONTROL_IP:-192.0.2.20}
# Where the stand-in serves Harbor and Nexus's HTTPS port (on a k3s node, servicelb holds 443).
STAGING_HTTPS_PORT=${STAGING_HTTPS_PORT:-443}
OWN_EGRESS_LABEL='scout.xnat.org/own-egress-policy=true'
SCOUT_NAMESPACES='scout-core scout-data scout-extractor scout-analytics scout-operators scout-monitoring kube-system xnat'
# A new pod's egress is open until kube-router applies its policies, so tests
# expecting a denied egress from a new pod wait this long first.
EGRESS_SETTLE_SECONDS=15

# Test groups can be filtered via --include for split CI runs where not
# every target service is deployed. Empty = run all groups.
#   trino-rw          — works wherever the trino role has been run (deploys
#                       trino-rw + its NetworkPolicy). Both smoke-test sides.
#   opa-trino         — needs OPA + trino-analytics. Both smoke-test sides
#                       (trino role deploys both).
#   report-viewer-ingress — needs the report-viewer Service. Analytics side.
#   trino-https       — needs trino-analytics.
#   trino-apps        — needs trino-analytics.
#   xnat-role-reconciler — needs XNAT, Keycloak, oauth2-proxy, the running
#                       reconciler and a scout-monitoring namespace, so it runs
#                       only when --include names it. smoke-test-xnat.
#   data-explorer-ingress — needs Data Explorer and XNAT, so it runs only when
#                       --include names it. smoke-test-xnat.
#   staging-guard     — needs the guard deployed and HTTP servers on STAGING_IP and
#                       STAGING_CONTROL_IP ports STAGING_HTTPS_PORT, 3128, 3129 and 3131, so it
#                       runs only when --include names it.
#   staging-guard-jupyter — the same, for JupyterHub's pods; only when named.
INCLUDE_GROUPS=""

while [[ $# -gt 0 ]]; do
  case "$1" in
    --include)
      INCLUDE_GROUPS="$2"
      shift 2
      ;;
    --help)
      cat <<EOF
Usage: $(basename "$0") [--include <groups>]

  --include <groups>   Comma-separated test groups to run (default: all).
                       Available: trino-rw, opa-trino, report-viewer-ingress,
                       trino-https, trino-apps; xnat-role-reconciler,
                       data-explorer-ingress, staging-guard and
                       staging-guard-jupyter only when named.

Examples:
  $(basename "$0")
  $(basename "$0") --include trino-rw
  $(basename "$0") --include trino-rw,opa-trino,report-viewer-ingress
EOF
      exit 0
      ;;
    *)
      echo "Unknown option: $1" >&2
      exit 2
      ;;
  esac
done

include_group() {
  local group="$1"
  [[ -z "$INCLUDE_GROUPS" ]] && return 0
  for inc in $(echo "$INCLUDE_GROUPS" | tr ',' ' '); do
    [[ "$group" == "$inc" ]] && return 0
  done
  return 1
}

# Retry curl up to 20 times so kube-router has time to update its ipset
# for new pods. Allowed pods exit fast; denied pods exhaust retries.
# curl writes "000" via -w on connection failure and exits non-zero, so
# we suppress the exit with || true and let curl produce the code.
# __SCHEME__/__HOST__/__PORT__/__PATH__ are substituted per-test at launch time.
# -k because reachability, not the certificate, is under test.
RETRY_LOOP_TMPL='sleep __DELAY__
for i in $(seq 1 20); do
  code=$(curl -ksS -o /dev/null --max-time 2 -w "%{http_code}" \
    "__SCHEME__://__HOST__:__PORT____PATH__" 2>/dev/null) || true
  if [ "$code" = "200" ]; then
    echo "RESULT=200"
    exit 0
  fi
  sleep 1
done
echo "RESULT=$code"
exit 1'

# The same loop in Python, for a test that runs in an existing pod (labels
# "exec:<resource>"): a new pod can reach any address until kube-router applies
# its egress rules, so a denied egress is checked from the running pod.
PY_RETRY_LOOP='import sys, time, urllib.error, urllib.request
code = "000"
for _ in range(20):
    try:
        code = str(urllib.request.urlopen(sys.argv[1], timeout=2).status)
    except urllib.error.HTTPError as e:
        code = str(e.code)
    except Exception:
        code = "000"
    if code == "200":
        break
    time.sleep(1)
print("RESULT=" + code)'

# ── Test queue ────────────────────────────────────────────────────────────────
# Parallel arrays. queue_test args: name namespace expected [labels] [host] [port] [path] [scheme] [delay]
# host/port/path default to the trino-rw target, scheme to http, and delay (seconds before
# the first try) to 0, when omitted. labels "exec:<resource>" runs the test in that existing
# pod, which needs python3.
NAMES=()
NAMESPACES=()
EXPECTED=()
LABELS=()
HOSTS=()
PORTS=()
PATHS=()
SCHEMES=()
DELAYS=()

queue_test() {
  NAMES+=("$1")
  NAMESPACES+=("$2")
  EXPECTED+=("$3")
  LABELS+=("${4:-}")
  HOSTS+=("${5:-$TRINO_RW_HOST}")
  PORTS+=("${6:-$TRINO_RW_PORT}")
  PATHS+=("${7:-$TRINO_RW_PATH}")
  SCHEMES+=("${8:-http}")
  DELAYS+=("${9:-0}")
}

# trino-rw: only hl7-transformer and xnat-lake-loader may reach it on port 8080
if include_group "trino-rw"; then
  queue_test nb-test               scout-analytics 000
  queue_test chat-test              scout-analytics 000 'app.kubernetes.io/name=open-webui'
  queue_test extractor-rando        scout-extractor 000
  queue_test transformer-impostor   scout-extractor 200 'app.kubernetes.io/name=hl7-transformer'
  queue_test loader-impostor        scout-extractor 200 'app.kubernetes.io/name=xnat-lake-loader'
  queue_test loader-elsewhere       scout-analytics 000 'app.kubernetes.io/name=xnat-lake-loader'
  # The retired Voilà playbooks' allowance is gone.
  queue_test voila-rw-impostor      scout-analytics 000 'app.kubernetes.io/name=voila'
fi

# opa-trino: only the trino-analytics coordinator and Report Viewer may reach
# the API
if include_group "opa-trino"; then
  queue_test opa-coordinator-ok    scout-analytics 200 'app.kubernetes.io/name=trino,app.kubernetes.io/component=coordinator' "$OPA_HOST" "$OPA_PORT" "$OPA_PATH"
  queue_test opa-report-viewer-ok  scout-analytics 200 'app.kubernetes.io/name=report-viewer' "$OPA_HOST" "$OPA_PORT" "$OPA_PATH"
  queue_test opa-report-viewer-elsewhere scout-extractor 000 'app.kubernetes.io/name=report-viewer' "$OPA_HOST" "$OPA_PORT" "$OPA_PATH"
  queue_test opa-analytics-rando   scout-analytics 000 '' "$OPA_HOST" "$OPA_PORT" "$OPA_PATH"
  queue_test opa-extractor-rando   scout-extractor 000 '' "$OPA_HOST" "$OPA_PORT" "$OPA_PATH"
fi

# report-viewer ingress (port 8000).
# The service's JWT-impersonation trust model depends on this NetworkPolicy:
# only Traefik and Open WebUI should reach it directly. A random in-cluster
# pod hitting :8000 could forge a Bearer (any realm-issued JWT with the
# right aud) and ask report-viewer to impersonate arbitrary users on the
# outbound Trino call.
if include_group "report-viewer-ingress"; then
  queue_test rv-bypass-attack       scout-analytics 000 ''                                "$REPORT_VIEWER_HOST" "$REPORT_VIEWER_PORT" "$REPORT_VIEWER_PATH"
  queue_test rv-extractor-rando     scout-extractor 000 ''                                "$REPORT_VIEWER_HOST" "$REPORT_VIEWER_PORT" "$REPORT_VIEWER_PATH"
  queue_test rv-owui-allowed        scout-analytics 200 'app.kubernetes.io/name=open-webui' "$REPORT_VIEWER_HOST" "$REPORT_VIEWER_PORT" "$REPORT_VIEWER_PATH"
fi

if include_group "trino-https"; then
  queue_test trino-https-analytics  scout-analytics 200 ''                    "$TRINO_HOST" 8443 "$TRINO_PATH" https
  queue_test trino-http-client      scout-extractor 000 "$TRINO_CLIENT_LABEL" "$TRINO_HOST" 8080 "$TRINO_PATH"
fi

if include_group "trino-apps"; then
  queue_test trino-apps-labelled   scout-extractor 200 "$TRINO_CLIENT_LABEL" "$TRINO_HOST" 8443 "$TRINO_PATH" https
  queue_test trino-apps-unlabelled scout-extractor 000 ''                    "$TRINO_HOST" 8443 "$TRINO_PATH" https
fi

if [[ ",$INCLUDE_GROUPS," == *",data-explorer-ingress,"* ]]; then
  queue_test de-from-xnat           xnat            000 ''                             "$DATA_EXPLORER_HOST" "$DATA_EXPLORER_PORT" "$DATA_EXPLORER_PATH"
  queue_test de-from-own-namespace  data-explorer   000 ''                             "$DATA_EXPLORER_HOST" "$DATA_EXPLORER_PORT" "$DATA_EXPLORER_PATH"
  queue_test de-from-traefik        kube-system     200 'app.kubernetes.io/name=traefik' "$DATA_EXPLORER_HOST" "$DATA_EXPLORER_PORT" "$DATA_EXPLORER_PATH"
fi

# xnat-role-reconciler: egress only to Keycloak and XNAT; ingress only from
# Prometheus's namespace. The label-less pod shows oauth2-proxy answers, so the
# reconciler's denial comes from its own policy.
if [[ ",$INCLUDE_GROUPS," == *",xnat-role-reconciler,"* ]]; then
  XRR_IP=$($KUBECTL get pod -n xnat -l "$XNAT_ROLE_RECONCILER_LABELS" \
    -o jsonpath='{.items[0].status.podIP}' 2>/dev/null || true)
  if [ -z "$XRR_IP" ]; then
    echo "xnat-role-reconciler: no running reconciler pod in namespace xnat" >&2
    exit 2
  fi
  queue_test xrr-to-keycloak        xnat 200 "exec:$XNAT_ROLE_RECONCILER" "$KEYCLOAK_HOST" "$KEYCLOAK_PORT" "$KEYCLOAK_PATH"
  queue_test xrr-to-xnat            xnat 200 "exec:$XNAT_ROLE_RECONCILER" "$XNAT_HOST" "$XNAT_PORT" "$XNAT_PATH"
  queue_test xrr-to-oauth2-proxy    xnat 000 "exec:$XNAT_ROLE_RECONCILER" "$OAUTH2_PROXY_HOST" "$OAUTH2_PROXY_PORT" "$OAUTH2_PROXY_PATH"
  queue_test xnat-rando-to-oauth2-proxy xnat 200 ''                       "$OAUTH2_PROXY_HOST" "$OAUTH2_PROXY_PORT" "$OAUTH2_PROXY_PATH"
  queue_test xrr-metrics-from-xnat  xnat 000 ''                             "$XRR_IP" 8080 /metrics
  queue_test xrr-metrics-from-monitoring scout-monitoring 200 ''            "$XRR_IP" 8080 /metrics
fi

# staging-guard: every Scout namespace blocks every port on the staging node, but
# nothing else; a pod labelled as having its own egress policy is left to it.
if [[ ",$INCLUDE_GROUPS," == *",staging-guard,"* ]]; then
  for ns in $SCOUT_NAMESPACES; do
    $KUBECTL get namespace "$ns" >/dev/null 2>&1 || continue
    queue_test "guard-$ns"        "$ns"      000 ''                  "$STAGING_IP" "$STAGING_HTTPS_PORT" / http "$EGRESS_SETTLE_SECONDS"
  done
  for port in 3128 3129 3131; do
    queue_test "guard-core-$port" scout-core 000 ''                  "$STAGING_IP" "$port" / http "$EGRESS_SETTLE_SECONDS"
  done
  queue_test guard-core-elsewhere scout-core 200 ''                  "$STAGING_CONTROL_IP" "$STAGING_HTTPS_PORT" /
  queue_test guard-core-opted-out scout-core 200 "$OWN_EGRESS_LABEL" "$STAGING_IP" "$STAGING_HTTPS_PORT" /
fi

# staging-guard-jupyter: JupyterHub's hub, proxy and notebooks have their own egress
# policies, which the guard can't narrow, so their rules leave out the staging node.
if [[ ",$INCLUDE_GROUPS," == *",staging-guard-jupyter,"* ]]; then
  for component in hub proxy singleuser-server; do
    labels="app=jupyterhub,component=$component,release=jupyter"
    [ "$component" = singleuser-server ] && labels="$labels,$OWN_EGRESS_LABEL"
    queue_test "guard-jupyter-$component"           scout-analytics 000 "$labels" "$STAGING_IP" "$STAGING_HTTPS_PORT" / http "$EGRESS_SETTLE_SECONDS"
    queue_test "guard-jupyter-$component-elsewhere" scout-analytics 200 "$labels" "$STAGING_CONTROL_IP" "$STAGING_HTTPS_PORT" /
  done
fi

if [ "${#NAMES[@]}" -eq 0 ]; then
  echo "No tests selected (--include=$INCLUDE_GROUPS); nothing to run." >&2
  exit 2
fi

# ── Workspace + cleanup ───────────────────────────────────────────────────────
RESULTS_DIR=$(mktemp -d)
cleanup() {
  # Kill any still-running kubectl processes
  jobs -p | xargs -r kill 2>/dev/null || true
  # Best-effort delete any pods that are still there (e.g. on signal)
  for i in "${!NAMES[@]}"; do
    $KUBECTL delete pod -n "${NAMESPACES[$i]}" "${NAMES[$i]}" \
      --ignore-not-found --wait=false >/dev/null 2>&1 || true
  done
  rm -rf "$RESULTS_DIR"
}
trap cleanup EXIT

# ── Launch all in parallel ────────────────────────────────────────────────────
echo -e "${BOLD}Running NetworkPolicy tests in parallel...${RESET}"
echo

for i in "${!NAMES[@]}"; do
  name=${NAMES[$i]}
  namespace=${NAMESPACES[$i]}
  labels=${LABELS[$i]}

  echo "  launching $name (namespace=$namespace labels=${labels:-<none>} target=${SCHEMES[$i]}://${HOSTS[$i]}:${PORTS[$i]}${PATHS[$i]})"

  if [[ $labels == exec:* ]]; then
    (
      $KUBECTL exec -n "$namespace" "${labels#exec:}" -- python3 -c "$PY_RETRY_LOOP" \
        "http://${HOSTS[$i]}:${PORTS[$i]}${PATHS[$i]}" >"$RESULTS_DIR/$name.out" 2>&1 || true
    ) &
    continue
  fi

  label_arg=()
  [ -n "$labels" ] && label_arg=(--labels="$labels")

  loop=${RETRY_LOOP_TMPL//__SCHEME__/${SCHEMES[$i]}}
  loop=${loop//__HOST__/${HOSTS[$i]}}
  loop=${loop//__PORT__/${PORTS[$i]}}
  loop=${loop//__PATH__/${PATHS[$i]}}
  loop=${loop//__DELAY__/${DELAYS[$i]}}

  (
    if $KUBECTL run "$name" -n "$namespace" --restart=Never --request-timeout=30s \
      ${label_arg[@]+"${label_arg[@]}"} --image=curlimages/curl --command -- \
      sh -c "$loop" >/dev/null 2>"$RESULTS_DIR/$name.err"; then
      $KUBECTL wait pod/"$name" -n "$namespace" --timeout=120s \
        --for=jsonpath='{.status.containerStatuses[0].state.terminated}' \
        >/dev/null 2>>"$RESULTS_DIR/$name.err" || true
      $KUBECTL logs "$name" -n "$namespace" --request-timeout=30s \
        >"$RESULTS_DIR/$name.out" 2>>"$RESULTS_DIR/$name.err" || true
    fi
    $KUBECTL delete pod "$name" -n "$namespace" --ignore-not-found --wait=false \
      --request-timeout=30s >/dev/null 2>&1 || true
  ) &
done

echo
echo "  waiting for all tests to complete..."
wait
echo

# ── Aggregate results ─────────────────────────────────────────────────────────
PASS=0
FAIL=0
FAILED_NAMES=()

for i in "${!NAMES[@]}"; do
  name=${NAMES[$i]}
  expected=${EXPECTED[$i]}
  out_file="$RESULTS_DIR/$name.out"

  actual=$(grep -oE 'RESULT=[0-9]+' "$out_file" 2>/dev/null | tail -1 | cut -d= -f2 || true)
  actual=${actual:-no-result}

  if [ "$actual" = "$expected" ]; then
    echo -e "  ${GREEN}PASS${RESET} $name (got RESULT=$actual)"
    PASS=$((PASS + 1))
  else
    echo -e "  ${RED}FAIL${RESET} $name (got RESULT=$actual, expected RESULT=$expected)"
    echo "  --- Pod output ---"
    sed 's/^/    /' "$out_file" "$RESULTS_DIR/$name.err" 2>/dev/null || true
    echo "  ------------------"
    FAIL=$((FAIL + 1))
    FAILED_NAMES+=("$name")
  fi
done

# ── Summary ───────────────────────────────────────────────────────────────────
echo
echo -e "${BOLD}Results:${RESET} ${GREEN}$PASS passed${RESET}, ${RED}$FAIL failed${RESET}"

if [ "$FAIL" -gt 0 ]; then
  echo -e "${RED}Failed tests:${RESET} ${FAILED_NAMES[*]}"
  exit 1
fi
