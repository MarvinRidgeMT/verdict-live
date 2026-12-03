#!/usr/bin/env bash
# Extra cluster slots on one machine (docs/platform/multi-cluster.md).
#
#   scripts/cluster-slot.sh up <n>     (make cluster-slot N=<n>)       n = 2..9
#   scripts/cluster-slot.sh down <n>   (make cluster-slot-down N=<n>)
#   scripts/cluster-slot.sh list       (make cluster-slots)
#
# Slot 1 is the existing cluster `verdict` in whatever checkout already drives it; this script
# never touches it. Slot n gets:
#   - its own git worktree .claude/worktrees/cluster-<n> on branch slot/cluster-<n> (GitOps:
#     faults commit to platform/manifests and `make sync` applies HEAD, so two clusters must
#     never share a worktree), cut from SLOT_BASE (default: HEAD of the checkout running this);
#   - .env.cluster: VERDICT_CLUSTER=verdict-<n>, VERDICT_PORT_OFFSET=100*(n-1) and its own
#     KUBECONFIG (~/.kube/kind-verdict-<n>.yaml), so kind never rewrites ~/.kube/config, whose
#     current context the default slot's lock checks;
#   - its own .secrets/ (kubeconfigs are per cluster) with the cluster-independent keys
#     (*.key) copied (0600) from SLOT_SECRETS_FROM, plus .env (SIE key) from there if present;
#     SLOT_SECRETS_FROM defaults to the main checkout;
#   - `uv sync`, `make cluster-up`, `make kubeconfigs`, and its incident receiver in the
#     background on 9095+offset (not under the lock).
# Idempotent: re-running `up` on a ready slot only re-checks it.
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
log() { printf '[%s] %s\n' "$(date +%H:%M:%S)" "$*" >&2; }
die() { printf 'ERROR: %s\n' "$*" >&2; exit 1; }

main_checkout() {
  dirname "$(git -C "$ROOT" rev-parse --path-format=absolute --git-common-dir)"
}

slot_vars() { # n -> sets n, name, offset, wt, kc
  n="${1:-}"
  [[ "$n" =~ ^[2-9]$ ]] || die "slot must be 2..9 (slot 1 is the existing cluster 'verdict'), got '${n}'"
  name="verdict-$n"
  offset=$(( 100 * (n - 1) ))
  wt="$(main_checkout)/.claude/worktrees/cluster-$n"
  kc="$HOME/.kube/kind-$name.yaml"
}

# Run a command inside the slot's worktree with exactly the slot's settings: never inherit
# another slot's VERDICT_* / KUBECONFIG / lock state from the caller.
in_slot() {
  (cd "$wt" && env -u VERDICT_CLUSTER_LOCK -u VERDICT_CLUSTER_LOCK_HELD -u INCIDENT_WEBHOOK_PORT \
    -u VERDICT_PROM_URL -u VERDICT_ALERTMANAGER_URL -u VERDICT_FRONTEND_URL -u VERDICT_JAEGER_URL \
    -u VERDICT_CLUSTER_CONTEXT -u MAKEFLAGS -u MAKELEVEL \
    VERDICT_CLUSTER="$name" VERDICT_PORT_OFFSET="$offset" KUBECONFIG="$kc" "$@")
}

make_worktree() {
  local main base branch
  main="$(main_checkout)"
  if [[ -e "$wt/.git" ]]; then
    log "worktree $wt exists"
    return
  fi
  base="${SLOT_BASE:-$(git -C "$ROOT" rev-parse HEAD)}"
  branch="slot/cluster-$n"
  if git -C "$main" show-ref --verify --quiet "refs/heads/$branch"; then
    git -C "$main" worktree add "$wt" "$branch" >&2
  else
    git -C "$main" worktree add -b "$branch" "$wt" "$base" >&2
  fi
  log "worktree $wt on $branch ($(git -C "$wt" rev-parse --short HEAD))"
}

link_secrets() {
  local from f
  from="${SLOT_SECRETS_FROM:-$(main_checkout)}"
  mkdir -p "$wt/.secrets"
  chmod 700 "$wt/.secrets"
  # Copies, not symlinks: verdict_common.signing refuses a symlinked key. Same key in every
  # slot, so signed verify results from all slots check against one public key.
  for f in "$from"/.secrets/*.key; do
    [[ -f "$f" ]] || continue
    [[ -e "$wt/.secrets/$(basename "$f")" ]] || install -m 0600 "$f" "$wt/.secrets/$(basename "$f")"
  done
  if [[ -e "$from/.env" && ! -e "$wt/.env" ]]; then ln -s "$from/.env" "$wt/.env"; fi
  # Pinned kind/helm: reuse the source checkout's verified binaries instead of downloading.
  if [[ -x "$from/.tools/bin/kind" && ! -e "$wt/.tools/bin" ]]; then
    mkdir -p "$wt/.tools"
    ln -s "$from/.tools/bin" "$wt/.tools/bin"
  fi
  log "secrets: $(cd "$wt/.secrets" && ls | tr '\n' ' ')(from $from)"
}

write_env() {
  mkdir -p "$(dirname "$kc")"
  cat >"$wt/.env.cluster" <<EOF
# Cluster slot $n (scripts/cluster-slot.sh). Read by scripts/cluster-env and verdict_common.cluster.
VERDICT_CLUSTER=$name
VERDICT_PORT_OFFSET=$offset
KUBECONFIG=$kc
EOF
  git -C "$wt" check-ignore -q .env.cluster || die ".env.cluster is not gitignored in $wt"
}

up() {
  slot_vars "$1"
  log "slot $n: cluster $name, context kind-$name, port offset $offset"
  make_worktree
  write_env
  link_secrets
  in_slot uv sync -q
  in_slot make cluster-up
  in_slot make kubeconfigs
  in_slot make incident-receiver-bg
  in_slot scripts/urls.sh
}

down() {
  slot_vars "$1"
  [[ -e "$wt/.env.cluster" ]] || die "no slot $n at $wt"
  in_slot make incident-receiver-stop || true
  in_slot env YES=1 make cluster-down
}

list() {
  local i cname port lock holder health
  printf '%-5s %-10s %-16s %-9s %-10s %s\n' slot cluster context frontend receiver lock-holder
  for i in 1 2 3 4 5 6 7 8 9; do
    if [[ $i == 1 ]]; then cname=verdict; else cname="verdict-$i"; fi
    docker inspect "$cname-control-plane" >/dev/null 2>&1 || continue
    port=$(( 9095 + 100 * (i - 1) ))
    if curl -fsS --max-time 2 "http://127.0.0.1:$port/healthz" >/dev/null 2>&1; then health=":$port up"
    else health=":$port down"; fi
    if [[ $i == 1 ]]; then lock=/tmp/verdict-cluster.lock; else lock="/tmp/verdict-cluster-$cname.lock"; fi
    holder="$(cat "$lock" 2>/dev/null || true)"
    printf '%-5s %-10s %-16s %-9s %-10s %s\n' "$i" "$cname" "kind-$cname" \
      ":$(( 8080 + 100 * (i - 1) ))" "$health" "${holder:-free}"
  done
}

case "${1:-}" in
  up) up "${2:-}" ;;
  down) down "${2:-}" ;;
  list) list ;;
  *) echo "usage: scripts/cluster-slot.sh up|down <2..9> | list" >&2; exit 64 ;;
esac
