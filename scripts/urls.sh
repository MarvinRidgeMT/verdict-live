#!/usr/bin/env bash
# make urls: every UI/API the cluster publishes on this machine.
set -euo pipefail
source "$(dirname "$0")/lib.sh"
otlp_note() { # clusters created before the OTLP mapping don't publish it
  if [[ -n "$(node_port_on_host 30318)" ]]; then echo "published by kind"
  else echo "not published by this cluster: run make otlp-forward"; fi
}
cat <<EOF
Online Boutique   http://127.0.0.1:$HOST_PORT_FRONTEND/
Prometheus        http://127.0.0.1:$HOST_PORT_PROMETHEUS/
Alertmanager      http://127.0.0.1:$HOST_PORT_ALERTMANAGER/
Jaeger UI         http://127.0.0.1:$HOST_PORT_JAEGER/      (API: /api/v3/services, /api/v3/traces)
OTLP (agent)      VERDICT_OTLP_ENDPOINT=http://127.0.0.1:$HOST_PORT_OTLP_HTTP   (gRPC: 127.0.0.1:$HOST_PORT_OTLP_GRPC; $(otlp_note))
Alert webhook     $("$ROOT/scripts/webhook-url.sh" 2>/dev/null || echo "?")   (as seen from inside kind)
Incident receiver http://127.0.0.1:$INCIDENT_WEBHOOK_PORT/healthz   (make incident-receiver-bg)
Approval page     http://127.0.0.1:$VERDICT_PORT_APPROVAL/
Cluster slot      $CLUSTER_NAME (context $KUBE_CONTEXT, port offset $VERDICT_PORT_OFFSET, lock $VERDICT_CLUSTER_LOCK)
Audit log         $AUDIT_LOG
EOF
