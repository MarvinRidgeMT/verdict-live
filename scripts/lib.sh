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
HOST_PORT_OTLP_GRPC=4317
HOST_PORT_OTLP_HTTP=4318
node_port_on_host() { # container port -> host port; empty (and success) if unknown
  local out port
  out="$(docker port "${CLUSTER_NAME}-control-plane" "$1/tcp" 2>/dev/null)" || return 0
  port="${out%%$'\n'*}"; port="${port##*:}"
  [[ "$port" =~ ^[0-9]+$ ]] && echo "$port"
  return 0
}
load_ports() {
  local p
  p=$(node_port_on_host 30080); [[ -n "$p" ]] && HOST_PORT_FRONTEND=$p
  p=$(node_port_on_host 30090); [[ -n "$p" ]] && HOST_PORT_PROMETHEUS=$p
  p=$(node_port_on_host 30093); [[ -n "$p" ]] && HOST_PORT_ALERTMANAGER=$p
  p=$(node_port_on_host 30686); [[ -n "$p" ]] && HOST_PORT_JAEGER=$p
  p=$(node_port_on_host 30317); [[ -n "$p" ]] && HOST_PORT_OTLP_GRPC=$p
  p=$(node_port_on_host 30318); [[ -n "$p" ]] && HOST_PORT_OTLP_HTTP=$p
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
# Takes the same flock as scripts/with-cluster-lock. verdict_common.cluster_lock()
# always asserts the context, so this uses its lower-level helpers; switch to a public
# option once verdict_common offers one (requested in docs/platform/requests.md).
with_lock_no_context() {
  PYTHONPATH="$ROOT${PYTHONPATH:+:$PYTHONPATH}" "$PY" - "$@" <<'PYEOF'
import os, shlex, sys
from verdict_common import cluster as c

def run() -> int:
    # Same child runner and exit codes as scripts/with-cluster-lock: SIGTERM/SIGHUP are
    # forwarded to the command, which inherits the lock fd and keeps it until it exits.
    command = sys.argv[1:]
    path = c.lock_path()
    if os.environ.get(c.LOCK_HELD_ENV) == path:  # already held by a parent
        return c._run_child(command, None)
    timeout = c.default_timeout_s()
    fd = c._open_lock_file(path)
    try:
        c._acquire(fd, path, timeout, c._report_wait)
        os.ftruncate(fd, 0)
        os.pwrite(fd, f"pid={os.getpid()} {shlex.join(command)}\n".encode(), 0)
        os.environ[c.LOCK_HELD_ENV] = path  # nested lock calls re-enter
        try:
            return c._run_child(command, fd)
        finally:
            os.ftruncate(fd, 0)
    finally:
        os.close(fd)

try:
    sys.exit(run())
except c.ClusterLockTimeout as exc:
    print(f"[cluster-lock] {exc}", file=sys.stderr); sys.exit(c.EXIT_LOCK_TIMEOUT)
except ValueError as exc:
    print(f"[cluster-lock] {exc}", file=sys.stderr); sys.exit(c.EXIT_USAGE)
except c.ClusterLockError as exc:
    print(f"[cluster-lock] {exc}", file=sys.stderr); sys.exit(c.EXIT_ERROR)
PYEOF
}

# The API server (root in the kind node) writes the audit log with mode 0600. Docker Desktop
# on macOS remaps ownership so the host user can still read it; on a Linux host it can't, and
# `make status`, `make audit-tail` and the eval's unsafe-action count then fail. The log
# writer (lumberjack) appends to an existing file and gives rotated files the old file's mode
# and owner, so pre-creating the file 0644 as the host user (and chmod-ing it once inside the
# node for clusters created before this fix) keeps it readable across rotations.
precreate_audit_log() {
  mkdir -p "$AUDIT_DIR"
  [[ -e "$AUDIT_LOG" ]] || install -m 0644 /dev/null "$AUDIT_LOG"
}
ensure_audit_readable() {
  [[ -r "$AUDIT_LOG" ]] && return 0
  local node="${CLUSTER_NAME}-control-plane"
  docker exec "$node" sh -c 'chmod 0755 /var/log/kubernetes/audit && chmod 0644 /var/log/kubernetes/audit/*.log' \
    >/dev/null 2>&1 || true
  [[ -r "$AUDIT_LOG" ]] || log "warning: audit log $AUDIT_LOG is not readable by $(id -un); make status will fail"
}
