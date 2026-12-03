#!/usr/bin/env bash
# Print the URL Alertmanager (inside kind) uses to reach the incident webhook on the host.
#   INCIDENT_WEBHOOK_URL set      -> printed as is
#   Docker Desktop (macOS/Windows) -> http://host.docker.internal:9095/alerts (9095 + slot offset)
#   Linux (native Docker)          -> http://<kind network IPv4 gateway>:9095/alerts
set -euo pipefail

# shellcheck source=cluster-env
source "$(dirname "${BASH_SOURCE[0]}")/cluster-env"  # INCIDENT_WEBHOOK_PORT: 9095 + slot offset
PORT="$INCIDENT_WEBHOOK_PORT"
PATH_PART="${INCIDENT_WEBHOOK_PATH:-/alerts}"

if [[ -n "${INCIDENT_WEBHOOK_URL:-}" ]]; then
  echo "$INCIDENT_WEBHOOK_URL"; exit 0
fi

if [[ "$(docker info --format '{{.OperatingSystem}}' 2>/dev/null)" == "Docker Desktop" ]]; then
  host="host.docker.internal"
else
  host="$(docker network inspect kind \
    --format '{{range .IPAM.Config}}{{if .Gateway}}{{.Gateway}} {{end}}{{end}}' 2>/dev/null \
    | tr ' ' '\n' | grep -E '^[0-9]+\.[0-9]+\.[0-9]+\.[0-9]+$' | head -1 || true)"
  if [[ -z "$host" ]]; then
    echo "webhook-url: cannot find the kind network gateway (is the cluster up?)" >&2
    exit 1
  fi
fi
echo "http://${host}:${PORT}${PATH_PART}"
