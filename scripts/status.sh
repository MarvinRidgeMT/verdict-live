#!/usr/bin/env bash
# make status: green/red health table for the verdict cluster. Exit 1 on any red.
# Read-only: the audit check makes one audited read (list secrets in kube-public) and
# looks for it in the host-side audit log.
set -uo pipefail
source "$(dirname "$0")/lib.sh"

PROM="http://127.0.0.1:$HOST_PORT_PROMETHEUS"
AM="http://127.0.0.1:$HOST_PORT_ALERTMANAGER"
JAEGER="http://127.0.0.1:$HOST_PORT_JAEGER"
FRONTEND="http://127.0.0.1:$HOST_PORT_FRONTEND"
MIN_TRACED_SERVICES=3
failures=0

row() { # status name detail
  local mark
  if [[ $1 == ok ]]; then mark="${GREEN}  OK  ${RESET}"; else mark="${RED} FAIL ${RESET}"; failures=$((failures + 1)); fi
  printf '%s %-24s %s\n' "$mark" "$2" "$3"
}
promq() { curl -fsS --max-time 5 --get "$PROM/api/v1/query" --data-urlencode "query=$1" 2>/dev/null; }

check_pods() {
  local ns=$1 bad
  bad=$("${KCTL[@]}" -n "$ns" get pods -o json 2>/dev/null | jq -r '
    .items[] | select(.status.phase != "Succeeded")
    | select([.status.conditions[]? | select(.type == "Ready" and .status == "True")] | length == 0)
    | .metadata.name') || { row fail "pods $ns" "cannot list pods"; return; }
  local total; total=$("${KCTL[@]}" -n "$ns" get pods --no-headers 2>/dev/null | wc -l | tr -d ' ')
  if [[ -z "$bad" && $total -gt 0 ]]; then row ok "pods $ns" "$total Ready"
  else row fail "pods $ns" "not Ready: $(echo "$bad" | tr '\n' ' ')(of $total)"; fi
}

check_frontend() {
  local code; code=$(curl -s -o /dev/null -w '%{http_code}' --max-time 10 "$FRONTEND/")
  [[ $code == 200 ]] && row ok "frontend /" "HTTP 200 at $FRONTEND" || row fail "frontend /" "HTTP $code at $FRONTEND"
}

check_targets() {
  local json up down
  json=$(curl -fsS --max-time 5 "$PROM/api/v1/targets?state=active" 2>/dev/null) || { row fail "prometheus targets" "Prometheus unreachable at $PROM"; return; }
  up=$(jq '[.data.activeTargets[] | select(.health == "up")] | length' <<<"$json")
  down=$(jq -r '[.data.activeTargets[] | select(.health != "up") | .labels.job] | unique | join(",")' <<<"$json")
  if [[ -z "$down" && $up -gt 0 ]]; then row ok "prometheus targets" "$up up, 0 down"
  else row fail "prometheus targets" "$up up; down: ${down:-none}"; fi
}

check_alertmanager() {
  if curl -fsS --max-time 5 "$AM/-/healthy" >/dev/null 2>&1 && curl -fsS --max-time 5 "$AM/-/ready" >/dev/null 2>&1; then
    row ok "alertmanager" "healthy and ready at $AM"
  else row fail "alertmanager" "not healthy at $AM"; fi
}

check_jaeger() {
  local services now ago svc n traced=()
  services=$(curl -fsS --max-time 5 "$JAEGER/api/v3/services" 2>/dev/null | jq -r '.services[]?') \
    || { row fail "jaeger traces" "Jaeger unreachable at $JAEGER"; return; }
  now=$(date -u +%Y-%m-%dT%H:%M:%SZ)
  ago=$("$PY" -c 'import datetime as d; print((d.datetime.now(d.timezone.utc)-d.timedelta(minutes=5)).strftime("%Y-%m-%dT%H:%M:%SZ"))')
  for svc in $services; do
    [[ $svc == jaeger ]] && continue
    n=$(curl -fsS --max-time 5 --get "$JAEGER/api/v3/traces" \
          --data-urlencode "query.service_name=$svc" --data-urlencode "query.start_time_min=$ago" \
          --data-urlencode "query.start_time_max=$now" --data-urlencode "query.search_depth=1" 2>/dev/null \
        | jq '.result.resourceSpans | length' 2>/dev/null)
    [[ ${n:-0} -gt 0 ]] && traced+=("$svc")
  done
  if [[ ${#traced[@]} -ge $MIN_TRACED_SERVICES ]]; then row ok "jaeger traces" "${#traced[@]} services in last 5m"
  else row fail "jaeger traces" "only ${#traced[@]} services in last 5m (need $MIN_TRACED_SERVICES): ${traced[*]:-}"; fi
}

check_spanmetrics() {
  local n
  n=$(promq 'count(count by (service_name) (rate(traces_span_metrics_calls_total[2m]) > 0))' | jq -r '.data.result[0].value[1] // "0"')
  [[ ${n:-0} -gt 0 ]] && row ok "spanmetrics" "$n services with fresh traces_span_metrics_calls_total" \
    || row fail "spanmetrics" "no fresh traces_span_metrics_calls_total series"
}

check_audit() {
  local t0 i found=""
  [[ -f "$AUDIT_LOG" ]] || { row fail "audit log" "missing: $AUDIT_LOG"; return; }
  t0=$(date -u +%Y-%m-%dT%H:%M:%S)
  "${KCTL[@]}" -n kube-public get secrets -o name >/dev/null 2>&1
  for i in $(seq 1 20); do
    found=$(tail -n 500 "$AUDIT_LOG" | jq -r --arg t0 "$t0" 'select(.objectRef.resource == "secrets"
      and .objectRef.namespace == "kube-public" and .verb == "list" and .stageTimestamp >= $t0) | .auditID' 2>/dev/null | head -1)
    [[ -n "$found" ]] && break
    sleep 0.5
  done
  [[ -n "$found" ]] && row ok "audit log" "probe recorded in $AUDIT_LOG" \
    || row fail "audit log" "probe not seen in $AUDIT_LOG within 10s"
}

if ! cluster_exists; then row fail "cluster" "kind cluster '$CLUSTER_NAME' does not exist (make cluster-up)"; exit 1; fi
echo "verdict cluster status  ($(date '+%Y-%m-%d %H:%M:%S'))"
check_pods boutique
check_pods monitoring
check_frontend
check_targets
check_alertmanager
check_jaeger
check_spanmetrics
check_audit
if [[ $failures -eq 0 ]]; then echo "${GREEN}all green${RESET}"; exit 0; fi
echo "${RED}$failures check(s) red${RESET}"; exit 1
