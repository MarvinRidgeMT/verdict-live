#!/usr/bin/env bash
# Make the running API server use platform/audit/policy.yaml at HEAD. The API server
# reads its audit policy only at start, so when the active copy differs this replaces
# it and restarts the kube-apiserver container (kubelet brings it back in ~20s).
# No-op when the policy is unchanged. Run under the cluster lock (cluster-up does).
set -euo pipefail
source "$(dirname "$0")/lib.sh"

active="$AUDIT_DIR/.policy-in-use.yaml"
node="${CLUSTER_NAME}-control-plane"
if cmp -s "$ROOT/platform/audit/policy.yaml" "$active"; then
  log "audit policy unchanged"
  exit 0
fi
log "audit policy changed; updating $active and restarting kube-apiserver"
# Overwrite in place (same inode): the node bind-mounts this single file.
cat "$ROOT/platform/audit/policy.yaml" >"$active"
docker exec "$node" sh -c 'crictl stop $(crictl ps -q --name kube-apiserver)' >/dev/null
sleep 5
for _ in $(seq 1 60); do
  "${KCTL[@]}" get --raw /readyz >/dev/null 2>&1 && { log "kube-apiserver back with the new policy"; exit 0; }
  sleep 2
done
die "kube-apiserver did not come back within 2 minutes"
