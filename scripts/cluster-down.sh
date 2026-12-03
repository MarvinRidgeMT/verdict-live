#!/usr/bin/env bash
# make cluster-down [YES=1]: delete the kind cluster "verdict". Asks first unless YES=1.
# Only ever touches this slot's kind cluster (platform/versions.env, or VERDICT_CLUSTER /
# .env.cluster for an extra slot; see scripts/cluster-env).
set -euo pipefail
source "$(dirname "$0")/lib.sh"

require_slot_kubeconfig
if ! cluster_exists; then log "kind cluster '$CLUSTER_NAME' does not exist; nothing to do"; exit 0; fi
if [[ "${YES:-}" != "1" ]]; then
  read -r -p "Delete kind cluster '$CLUSTER_NAME' (context $KUBE_CONTEXT)? [y/N] " answer
  [[ "$answer" == "y" || "$answer" == "Y" ]] || { log "aborted"; exit 1; }
fi
with_lock_no_context kind delete cluster --name "$CLUSTER_NAME"
log "deleted kind cluster '$CLUSTER_NAME' (audit logs kept in $AUDIT_DIR)"
