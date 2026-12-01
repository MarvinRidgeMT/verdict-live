#!/usr/bin/env bash
# Create the kind cluster "verdict" if it does not exist (idempotent).
# Picks free host ports (falls back from the defaults), renders platform/kind.yaml,
# and prepares the audit directory. Run through with-cluster-lock --no-context-check.
set -euo pipefail
source "$(dirname "$0")/lib.sh"

if cluster_exists; then
  log "kind cluster '$CLUSTER_NAME' already exists; skipping create"
  kubectl config use-context "$KUBE_CONTEXT" >/dev/null
  exit 0
fi

port_free() { ! (exec 3<>"/dev/tcp/127.0.0.1/$1") 2>/dev/null; }
pick_port() { # default -> first free port in default..default+20
  local p
  for p in $(seq "$1" $(( $1 + 20 ))); do
    if port_free "$p"; then echo "$p"; return; fi
  done
  die "no free host port near $1"
}

# Always re-pick from the defaults: a fresh cluster should get the standard ports.
fe=$(pick_port 8080); prom=$(pick_port 9090); am=$(pick_port 9093); jg=$(pick_port 16686)
cat >"$ROOT/platform/ports.env" <<EOF
# Written by scripts/kind-create.sh at $(date -u +%FT%TZ). Host ports in use by the cluster.
HOST_PORT_FRONTEND=$fe
HOST_PORT_PROMETHEUS=$prom
HOST_PORT_ALERTMANAGER=$am
HOST_PORT_JAEGER=$jg
EOF
[[ "$fe$prom$am$jg" == "80809090909316686" ]] || log "some default ports were busy; using frontend=$fe prometheus=$prom alertmanager=$am jaeger=$jg"

mkdir -p "$AUDIT_DIR"
cp "$ROOT/platform/audit/policy.yaml" "$AUDIT_DIR/.policy-in-use.yaml"

rendered="$(mktemp -t verdict-kind.XXXXXX)"
trap 'rm -f "$rendered"' EXIT
python3 - "$ROOT/platform/kind.yaml" "$rendered" <<PY
import sys
src, dst = sys.argv[1], sys.argv[2]
vals = {"AUDIT_DIR": "$AUDIT_DIR", "HOST_PORT_FRONTEND": "$fe", "HOST_PORT_PROMETHEUS": "$prom",
        "HOST_PORT_ALERTMANAGER": "$am", "HOST_PORT_JAEGER": "$jg"}
text = open(src).read()
for k, v in vals.items():
    text = text.replace("\${" + k + "}", v)
assert "\${" not in text, "unrendered placeholder in kind.yaml"
open(dst, "w").write(text)
PY

log "creating kind cluster '$CLUSTER_NAME' ($KIND_NODE_IMAGE); audit log -> $AUDIT_LOG"
kind create cluster --name "$CLUSTER_NAME" --image "$KIND_NODE_IMAGE" --config "$rendered" --wait 120s
kubectl config use-context "$KUBE_CONTEXT" >/dev/null
