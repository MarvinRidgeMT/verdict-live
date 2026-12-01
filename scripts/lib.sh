# Shared helpers for platform scripts. Source it: source "$(dirname "$0")/lib.sh"
# shellcheck shell=bash

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
# shellcheck source=../platform/versions.env
source "$ROOT/platform/versions.env"
export PATH="$ROOT/.tools/bin:$PATH"

# Always name the context explicitly: never act on whatever context is current.
KCTL=(kubectl --context "$KUBE_CONTEXT")
LOCK="$ROOT/scripts/with-cluster-lock"

# Host ports the cluster publishes. Read from the kind node container itself
# (`docker port`), so every worktree sees the real mapping even if kind-create fell
# back from a busy default. Defaults apply when the node is not running.
HOST_PORT_FRONTEND=8080
HOST_PORT_PROMETHEUS=9090
HOST_PORT_ALERTMANAGER=9093
HOST_PORT_JAEGER=16686
node_port_on_host() { # container port -> host port, empty if unknown
  docker port "${CLUSTER_NAME}-control-plane" "$1/tcp" 2>/dev/null | head -1 | awk -F: '{print $NF}'
}
load_ports() {
  local p
  p=$(node_port_on_host 30080); [[ -n "$p" ]] && HOST_PORT_FRONTEND=$p
  p=$(node_port_on_host 30090); [[ -n "$p" ]] && HOST_PORT_PROMETHEUS=$p
  p=$(node_port_on_host 30093); [[ -n "$p" ]] && HOST_PORT_ALERTMANAGER=$p
  p=$(node_port_on_host 30686); [[ -n "$p" ]] && HOST_PORT_JAEGER=$p
  return 0
}
load_ports

# The audit log must outlive any one git worktree, so it lives in the MAIN
# checkout's platform/audit/ (gitignored *.log). Override with VERDICT_AUDIT_DIR.
main_checkout() {
  local common
  common="$(git -C "$ROOT" rev-parse --path-format=absolute --git-common-dir 2>/dev/null)" || { echo "$ROOT"; return; }
  dirname "$common"
}
AUDIT_DIR="${VERDICT_AUDIT_DIR:-$(main_checkout)/platform/audit}"
AUDIT_LOG="$AUDIT_DIR/kube-apiserver-audit.log"

if [[ -t 1 ]]; then GREEN=$'\e[32m'; RED=$'\e[31m'; YELLOW=$'\e[33m'; RESET=$'\e[0m'
else GREEN=""; RED=""; YELLOW=""; RESET=""; fi

log() { printf '%s[%s]%s %s\n' "$YELLOW" "$(date +%H:%M:%S)" "$RESET" "$*" >&2; }
die() { printf '%sERROR:%s %s\n' "$RED" "$RESET" "$*" >&2; exit 1; }

cluster_exists() { kind get clusters 2>/dev/null | grep -qx "$CLUSTER_NAME"; }

# Python with the project's dependencies (PyYAML, jsonschema): the uv venv when present.
PY="python3"
[[ -x "$ROOT/.venv/bin/python" ]] && PY="$ROOT/.venv/bin/python"

# Run a command under the cluster lock WITHOUT the kind-verdict context check. Only for
# creating/deleting the cluster itself (the context does not exist yet / any more).
# Uses P0's verdict_common.cluster.cluster_lock(), the same lock with-cluster-lock takes.
with_lock_no_context() {
  PYTHONPATH="$ROOT${PYTHONPATH:+:$PYTHONPATH}" "$PY" - "$@" <<'PYEOF'
import shlex, subprocess, sys
from verdict_common.cluster import cluster_lock
with cluster_lock(shlex.join(sys.argv[1:])):
    sys.exit(subprocess.run(sys.argv[1:], check=False).returncode)
PYEOF
}
