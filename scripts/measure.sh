#!/usr/bin/env bash
# make measure [MINUTES=10]: sample the kind node's memory every 15s for N minutes
# (under the always-on load generator), then report node peak/average, the top
# containers by peak working set, and the healthy p95 latency and error ratio per
# service over the same window. Read-only. Paste the output into docs/platform/ram.md
# and docs/platform/metrics.md.
set -euo pipefail
source "$(dirname "$0")/lib.sh"

minutes="${1:-10}"
PROM="http://127.0.0.1:$HOST_PORT_PROMETHEUS"
node="${CLUSTER_NAME}-control-plane"
samples="$(mktemp -t verdict-measure.XXXXXX)"
trap 'rm -f "$samples"' EXIT

to_mib() { # "3.032GiB" / "812.4MiB" -> MiB
  awk '{ v=$1; if (v ~ /GiB$/) { sub(/GiB/,"",v); print v*1024 } else if (v ~ /MiB$/) { sub(/MiB/,"",v); print v } else { sub(/[A-Za-z]+$/,"",v); print v/1048576 } }'
}

log "sampling $node memory every 15s for ${minutes}m"
end=$(( $(date +%s) + minutes * 60 ))
while (( $(date +%s) < end )); do
  docker stats --no-stream --format '{{.MemUsage}}' "$node" | awk '{print $1}' | to_mib >>"$samples"
  sleep 15
done

promq() { curl -fsS --get "$PROM/api/v1/query" --data-urlencode "query=$1"; }
window="${minutes}m"

echo "## Node memory over ${minutes}m ($(wc -l <"$samples" | tr -d ' ') samples, $(date -u +%FT%TZ))"
sort -n "$samples" | awk '{ a[NR]=$1; s+=$1 } END { printf "peak %.0f MiB, average %.0f MiB, min %.0f MiB\n", a[NR], s/NR, a[1] }'
echo
echo "## Top containers by peak working set (${window})"
promq "topk(12, max by (namespace, pod, container) (max_over_time(container_memory_working_set_bytes{container!=\"\",container!=\"POD\"}[$window])))" \
  | jq -r '.data.result[] | "\(.metric.namespace)/\(.metric.container)\t\(.value[1] | tonumber / 1048576 | floor) MiB"' | column -t
echo
echo "## Healthy p95 latency per service, server spans (max of 2m-rate p95 over ${window}, ms)"
promq "max_over_time((histogram_quantile(0.95, sum by (service_name, le) (rate(traces_span_metrics_duration_milliseconds_bucket{span_kind=\"SPAN_KIND_SERVER\"}[2m]))))[$window:30s])" \
  | jq -r '.data.result[] | "\(.metric.service_name)\t\(.value[1] | tonumber | . * 10 | floor / 10)"' | sort | column -t
echo
echo "## Error ratio per service, server spans (${window})"
promq "sum by (service_name) (increase(traces_span_metrics_calls_total{span_kind=\"SPAN_KIND_SERVER\",status_code=\"STATUS_CODE_ERROR\"}[$window])) / sum by (service_name) (increase(traces_span_metrics_calls_total{span_kind=\"SPAN_KIND_SERVER\"}[$window]))" \
  | jq -r '.data.result[] | "\(.metric.service_name)\t\(.value[1] | tonumber * 1000 | floor / 10)%"' | sort | column -t
