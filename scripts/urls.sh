#!/usr/bin/env bash
# make urls: every UI/API the cluster publishes on this machine.
set -euo pipefail
source "$(dirname "$0")/lib.sh"
cat <<EOF
Online Boutique   http://127.0.0.1:$HOST_PORT_FRONTEND/
Prometheus        http://127.0.0.1:$HOST_PORT_PROMETHEUS/
Alertmanager      http://127.0.0.1:$HOST_PORT_ALERTMANAGER/
Jaeger UI         http://127.0.0.1:$HOST_PORT_JAEGER/      (API: /api/v3/services, /api/v3/traces)
Alert webhook     $("$ROOT/scripts/webhook-url.sh" 2>/dev/null || echo "?")   (as seen from inside kind)
Audit log         $AUDIT_LOG
EOF
