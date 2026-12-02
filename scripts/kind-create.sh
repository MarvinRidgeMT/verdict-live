#!/usr/bin/env bash
# Create the kind cluster "verdict" if it does not exist (idempotent).
# Picks free host ports (falls back from the defaults), renders platform/kind.yaml,
# and prepares the audit directory. Run through with-cluster-lock --no-context-check.
set -euo pipefail
source "$(dirname "$0")/lib.sh"

if cluster_exists; then
  log "kind cluster '$CLUSTER_NAME' already exists; skipping create"
  kubectl config use-context "$KUBE_CONTEXT" >/dev/null
  ensure_audit_readable
  exit 0
fi
# Host ports are read back from the node by scripts/lib.sh (docker port), so nothing
# needs to be stored per worktree.

# Pick a free host port for each NodePort, never the same one twice. A bind test
# (not a connect test) tells whether kind will be able to publish it.
picked=()
port_free() {
  local p=$1 q
  for q in "${picked[@]:-}"; do [[ "$q" == "$p" ]] && return 1; done
  "$PY" -c 'import socket,sys
s=socket.socket(); s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
try: s.bind(("127.0.0.1", int(sys.argv[1])))
except OSError: sys.exit(1)' "$p"
}
pick_port() { # default -> first free port in default..default+20
  local p
  for p in $(seq "$1" $(( $1 + 20 ))); do
    if port_free "$p"; then picked+=("$p"); echo "$p"; return; fi
  done
  die "no free host port near $1"
}

fe=$(pick_port 8080); picked+=("$fe")
prom=$(pick_port 9090); picked+=("$prom")
am=$(pick_port 9093); picked+=("$am")
jg=$(pick_port 16686); picked+=("$jg")
og=$(pick_port 4317); picked+=("$og")
oh=$(pick_port 4318)
[[ "$fe $prom $am $jg $og $oh" == "8080 9090 9093 16686 4317 4318" ]] \
  || log "some default ports were busy; using frontend=$fe prometheus=$prom alertmanager=$am jaeger=$jg otlp-grpc=$og otlp-http=$oh"

precreate_audit_log
cp "$ROOT/platform/audit/policy.yaml" "$AUDIT_DIR/.policy-in-use.yaml"
rm -f "$AUDIT_DIR/.policy-restart-pending"  # a new API server starts with this policy

rendered="$(mktemp -t verdict-kind.XXXXXX)"
trap 'rm -f "$rendered"' EXIT
python3 - "$ROOT/platform/kind.yaml" "$rendered" <<PY
import sys
src, dst = sys.argv[1], sys.argv[2]
vals = {"AUDIT_DIR": "$AUDIT_DIR", "HOST_PORT_FRONTEND": "$fe", "HOST_PORT_PROMETHEUS": "$prom",
        "HOST_PORT_ALERTMANAGER": "$am", "HOST_PORT_JAEGER": "$jg",
        "HOST_PORT_OTLP_GRPC": "$og", "HOST_PORT_OTLP_HTTP": "$oh"}
text = open(src).read()
for k, v in vals.items():
    text = text.replace("\${" + k + "}", v)
assert "\${" not in text, "unrendered placeholder in kind.yaml"
open(dst, "w").write(text)
PY

log "creating kind cluster '$CLUSTER_NAME' ($KIND_NODE_IMAGE); audit log -> $AUDIT_LOG"
kind create cluster --name "$CLUSTER_NAME" --image "$KIND_NODE_IMAGE" --config "$rendered" --wait 120s
kubectl config use-context "$KUBE_CONTEXT" >/dev/null
ensure_audit_readable
