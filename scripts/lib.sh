# Shared helpers for platform scripts. Source it: source "$(dirname "$0")/lib.sh"
# shellcheck shell=bash

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
# shellcheck source=../platform/versions.env
source "$ROOT/platform/versions.env"
export PATH="$ROOT/.tools/bin:$PATH"

# Always name the context explicitly: never act on whatever context is current.
KCTL=(kubectl --context "$KUBE_CONTEXT")
LOCK="$ROOT/scripts/with-cluster-lock"

# Ports the cluster publishes on the host. platform/ports.env (written by
# cluster-up when a default port is busy) overrides the defaults.
HOST_PORT_FRONTEND=8080
HOST_PORT_PROMETHEUS=9090
HOST_PORT_ALERTMANAGER=9093
HOST_PORT_JAEGER=16686
# shellcheck disable=SC1091
[[ -f "$ROOT/platform/ports.env" ]] && source "$ROOT/platform/ports.env"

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
