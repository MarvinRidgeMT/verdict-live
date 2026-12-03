#!/usr/bin/env bash
# Usage: scripts/make-kubeconfigs.sh        (make kubeconfigs)
#
# Writes .secrets/{reader,patcher,baseline,shadow}.kubeconfig for the four RBAC accounts
# in platform/manifests/rbac/, each with a short-lived token (kubectl create token,
# 24h). Idempotent: re-running refreshes every token. Run under scripts/with-cluster-lock
# (the Makefile does) because it first applies the RBAC manifests.
#
# Only ever talks to this slot's context (kind-verdict by default).
set -euo pipefail

repo_root="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
# shellcheck source=cluster-env
source "$repo_root/scripts/cluster-env"
context="$VERDICT_KUBE_CONTEXT"  # kind-verdict, or this slot's
secrets_dir="$repo_root/.secrets"
duration="${VERDICT_TOKEN_DURATION:-24h}"

"$repo_root/scripts/cluster-context-check"

# .secrets/ must never be committed.
if ! git -C "$repo_root" check-ignore -q "$secrets_dir/gitignore-probe.txt"; then
  echo "refusing: .secrets/ is not gitignored" >&2
  exit 1
fi

kc=(kubectl --context "$context")
"${kc[@]}" apply --server-side --field-manager verdict-sync -k "$repo_root/platform/manifests/rbac" >/dev/null
# Reads used to be bound cluster-wide; they are now a RoleBinding in boutique. Apply never
# prunes, so remove the old binding on clusters created before the change.
"${kc[@]}" delete clusterrolebinding verdict-read --ignore-not-found >/dev/null

server="$("${kc[@]}" config view --raw --minify -o jsonpath='{.clusters[0].cluster.server}')"
ca_data="$("${kc[@]}" config view --raw --minify -o jsonpath='{.clusters[0].cluster.certificate-authority-data}')"
if [[ -z "$server" || -z "$ca_data" ]]; then
  echo "could not read server or CA for context $context" >&2
  exit 1
fi

umask 077  # every file below (tokens) is owner-only
mkdir -p "$secrets_dir"
chmod 700 "$secrets_dir"

# file-stem  namespace  service-account
accounts=(
  "reader   boutique        verdict-reader"
  "patcher  boutique        verdict-patcher"
  "baseline boutique        baseline-patcher"
  "shadow   verdict-shadow  verdict-shadow"
)

for row in "${accounts[@]}"; do
  read -r stem namespace sa <<<"$row"
  token="$("${kc[@]}" -n "$namespace" create token "$sa" --duration "$duration")"
  out="$secrets_dir/$stem.kubeconfig"
  tmp="$(mktemp "$secrets_dir/.$stem.XXXXXX")"
  cat >"$tmp" <<KUBECONFIG
apiVersion: v1
kind: Config
clusters:
  - name: $context
    cluster:
      server: $server
      certificate-authority-data: $ca_data
users:
  - name: $sa
    user:
      token: $token
contexts:
  - name: $sa
    context:
      cluster: $context
      user: $sa
      namespace: $namespace
current-context: $sa
KUBECONFIG
  chmod 600 "$tmp"
  mv -f "$tmp" "$out"
  echo "wrote .secrets/$stem.kubeconfig  (system:serviceaccount:$namespace:$sa, token $duration)"
done
