#!/usr/bin/env bash
# make otlp-forward: OTLP/HTTP from the host to the collector for clusters created
# before platform/kind.yaml published NodePort 30318. Runs in the foreground until
# Ctrl-C. Not under the cluster lock: it changes nothing, and a long-lived process
# would hold the lock indefinitely (CLAUDE.md).
set -euo pipefail
source "$(dirname "$0")/lib.sh"

if [[ -n "$(node_port_on_host 30318)" ]]; then
  log "this cluster already publishes OTLP/HTTP on 127.0.0.1:$HOST_PORT_OTLP_HTTP; nothing to forward"
  exit 0
fi
log "forwarding 127.0.0.1:$HOST_PORT_OTLP_HTTP -> otel-collector.monitoring:4318 (Ctrl-C to stop)"
log "agent env: VERDICT_OTLP_ENDPOINT=http://127.0.0.1:$HOST_PORT_OTLP_HTTP"
exec "${KCTL[@]}" -n monitoring port-forward --address 127.0.0.1 svc/otel-collector "$HOST_PORT_OTLP_HTTP:4318"
