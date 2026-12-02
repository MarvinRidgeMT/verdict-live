#!/usr/bin/env bash
# make cluster-up: from nothing to a green verdict cluster, unattended. Idempotent.
#   ram-check -> tools -> kind create (skip if exists) -> monitoring (Helm) ->
#   make sync (platform/manifests at HEAD) -> wait Ready -> status
# Each cluster-changing step takes the cluster lock on its own.
set -euo pipefail
source "$(dirname "$0")/lib.sh"

t0=$(date +%s)
step() { log "== $* ($(( $(date +%s) - t0 ))s)"; }

step "ram-check"
"$ROOT/scripts/install-tools.sh" >/dev/null
"$ROOT/scripts/ram-check.sh" --no-write >/dev/null || die "ram-check failed (run: make ram-check)"

step "python env"
if command -v uv >/dev/null; then
  (cd "$ROOT" && uv sync -q) || die "uv sync failed"
else
  log "uv not found; using $PY"
  "$PY" -c 'import yaml, jsonschema' 2>/dev/null \
    || die "$PY lacks PyYAML/jsonschema: install uv (https://docs.astral.sh/uv/) or: $PY -m pip install pyyaml jsonschema"
fi

step "platform signing key"
# apply-and-check and verify sign their results (ADD-06); without .secrets/verify.key the
# first make e2e runs ~15 min and then fails at apply. keygen is a no-op if the key exists.
(cd "$ROOT" && "$PY" -m verdict_common.signing keygen >/dev/null) \
  || (cd "$ROOT" && uv run python -m verdict_common.signing keygen >/dev/null) \
  || die "could not create .secrets/verify.key (run: make keys)"

step "kind cluster"
with_lock_no_context "$ROOT/scripts/kind-create.sh"
load_ports  # the node may have just been created on fallback ports

step "audit policy"
"$LOCK" "$ROOT/scripts/audit-policy-refresh.sh"

step "monitoring (helm)"
"$LOCK" "$ROOT/scripts/monitoring-install.sh"

step "sync platform/manifests"
"$LOCK" "$ROOT/platform/sync.sh" --timeout 600s

step "waiting for pods Ready"
for ns in monitoring boutique; do
  "${KCTL[@]}" -n "$ns" wait pod --all --for=condition=Ready --timeout=600s \
    --field-selector=status.phase!=Succeeded >/dev/null
done

# Traces and span metrics need a little traffic and one scrape before status is green.
step "waiting for traces and span metrics"
for _ in $(seq 1 30); do
  "$ROOT/scripts/status.sh" >/dev/null 2>&1 && break
  sleep 10
done

step "status"
"$ROOT/scripts/status.sh"
log "cluster-up finished in $(( $(date +%s) - t0 ))s"
