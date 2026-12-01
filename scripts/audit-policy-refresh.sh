#!/usr/bin/env bash
# Make the running API server use platform/audit/policy.yaml at HEAD. The API server
# reads its audit policy only at start, so when the active copy differs this replaces
# it and restarts the kube-apiserver container (kubelet brings it back in ~20s).
# No-op when the policy is unchanged and no earlier restart is pending. Run under the
# cluster lock (cluster-up does).
set -euo pipefail
source "$(dirname "$0")/lib.sh"

active="$AUDIT_DIR/.policy-in-use.yaml"
# Written before the active copy changes and removed only once the API server is back:
# if a restart fails or is interrupted, the next run retries it even though the files
# already match.
pending="$AUDIT_DIR/.policy-restart-pending"
node="${CLUSTER_NAME}-control-plane"
if cmp -s "$ROOT/platform/audit/policy.yaml" "$active" && [[ ! -e "$pending" ]]; then
  log "audit policy unchanged"
  exit 0
fi
log "audit policy changed; updating $active and restarting kube-apiserver"
touch "$pending"
# Overwrite in place (same inode): the node bind-mounts this single file.
cat "$ROOT/platform/audit/policy.yaml" >"$active"
docker exec "$node" sh -c 'crictl stop $(crictl ps -q --name kube-apiserver)' >/dev/null \
  || die "could not restart kube-apiserver; rerun this script (restart still pending)"
sleep "${VERDICT_APISERVER_SETTLE_S:-5}"  # let the old process go before polling /readyz
for _ in $(seq 1 60); do
  if "${KCTL[@]}" get --raw /readyz >/dev/null 2>&1; then
    rm -f "$pending"
    log "kube-apiserver back with the new policy"
    exit 0
  fi
  sleep 2
done
die "kube-apiserver did not come back within 2 minutes (restart still pending)"
