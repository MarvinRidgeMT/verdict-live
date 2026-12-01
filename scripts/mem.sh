#!/usr/bin/env bash
# make mem: memory of the kind node (docker stats) and per-container working set from
# cAdvisor via Prometheus (no metrics-server needed). Read-only.
set -euo pipefail
source "$(dirname "$0")/lib.sh"

docker stats --no-stream --format 'table {{.Name}}\t{{.MemUsage}}\t{{.MemPerc}}\t{{.CPUPerc}}' \
  "${CLUSTER_NAME}-control-plane"
echo
query='sort_desc(sum by (namespace, pod, container) (container_memory_working_set_bytes{container!="",container!="POD"}))'
curl -fsS --get "http://127.0.0.1:$HOST_PORT_PROMETHEUS/api/v1/query" --data-urlencode "query=$query" \
  | jq -r '["NAMESPACE","POD","CONTAINER","WORKING_SET"], (.data.result[]
      | [.metric.namespace, .metric.pod, .metric.container, ((.value[1] | tonumber / 1048576 | floor | tostring) + "Mi")])
      | @tsv' | column -t
