#!/usr/bin/env bash
# make sync: apply platform/manifests at HEAD to kind-verdict (GitOps-lite).
#
#   platform/sync.sh [--prune] [--timeout 300s]
#
# - Refuses if platform/manifests/ has uncommitted changes: the commit is the change.
# - Builds with kustomize and stamps every object's metadata with
#   verdict/commit=<HEAD sha> (metadata only, never pod templates, so a new commit
#   does not restart pods by itself).
# - Run it through scripts/with-cluster-lock (make sync does).
# - Server-side apply, field manager verdict-sync, --force-conflicts (Git wins over
#   anyone who patched the same fields by hand), under the cluster lock.
# - Waits for every Deployment/StatefulSet/DaemonSet to finish rolling out.
# - Leaves objects created outside Git alone. --prune (opt-in) deletes objects that
#   were applied by an earlier sync but are gone from Git (kubectl ApplySet).
# - Appends one run-log line (component platform, tool sync).
# Helm-managed kube-prometheus-stack objects are not part of this (make monitoring).
set -euo pipefail
source "$(dirname "$0")/../scripts/lib.sh"

prune=0
timeout=300s
while [[ $# -gt 0 ]]; do
  case $1 in
    --prune) prune=1 ;;
    --timeout) timeout=$2; shift ;;
    *) die "unknown argument: $1 (usage: platform/sync.sh [--prune] [--timeout 300s])" ;;
  esac
  shift
done

RUNLOG="${RUNLOG_PATH:-$ROOT/runs/platform.jsonl}"
start_ms=$(python3 -c 'import time; print(int(time.time()*1000))')

dirty="$(git -C "$ROOT" status --porcelain -- platform/manifests)"
if [[ -n "$dirty" ]]; then
  echo "$dirty" >&2
  die "platform/manifests/ has uncommitted changes. Commit them first: the commit is the change."
fi
sha="$(git -C "$ROOT" rev-parse HEAD)"

# kustomize only accepts relative resource paths, so the stamping overlay lives
# inside the repo (gitignored .tools/) and points back at ../../platform/manifests.
mkdir -p "$ROOT/.tools"
work="$(mktemp -d "$ROOT/.tools/sync.XXXXXX")"
trap 'rm -rf "$work"' EXIT
cat >"$work/kustomization.yaml" <<EOF
apiVersion: kustomize.config.k8s.io/v1beta1
kind: Kustomization
resources:
  - ../../platform/manifests
transformers:
  - stamp.yaml
EOF
cat >"$work/stamp.yaml" <<EOF
apiVersion: builtin
kind: AnnotationsTransformer
metadata:
  name: verdict-commit-stamp
annotations:
  verdict/commit: "$sha"
fieldSpecs:
  - path: metadata/annotations
    create: true
EOF
kubectl kustomize "$work" >"$work/all.yaml"
"$PY" - "$work/all.yaml" "$work/namespaces.yaml" <<'PY'
import sys, yaml
docs = [d for d in yaml.safe_load_all(open(sys.argv[1])) if d]
yaml.safe_dump_all([d for d in docs if d["kind"] == "Namespace"], open(sys.argv[2], "w"))
PY

apply=("${KCTL[@]}" apply --server-side --field-manager=verdict-sync --force-conflicts)
if [[ $prune -eq 1 ]]; then
  export KUBECTL_APPLYSET=true
  apply+=(--prune --applyset=verdict-sync)
fi

log "sync $sha -> $KUBE_CONTEXT ($(grep -c '^kind:' "$work/all.yaml") objects)"
ok=true
summary=""
# Namespaces first, so namespaced objects never race their namespace.
if ! "${KCTL[@]}" apply --server-side --field-manager=verdict-sync --force-conflicts \
      -f "$work/namespaces.yaml" >"$work/apply.out" 2>&1 \
   || ! "${apply[@]}" -f "$work/all.yaml" >>"$work/apply.out" 2>&1; then
  ok=false
fi
cat "$work/apply.out"

rollouts_failed=0
if $ok; then
  while read -r kind ns name; do
    if ! "${KCTL[@]}" -n "$ns" rollout status "$kind/$name" --timeout="$timeout" >/dev/null 2>&1; then
      echo "${RED}rollout not finished:${RESET} $ns $kind/$name" >&2
      rollouts_failed=$((rollouts_failed + 1))
    fi
  done < <("$PY" - "$work/all.yaml" <<'PY'
import sys, yaml
for d in yaml.safe_load_all(open(sys.argv[1])):
    if d and d["kind"] in ("Deployment", "StatefulSet", "DaemonSet"):
        print(d["kind"].lower(), d["metadata"].get("namespace", "default"), d["metadata"]["name"])
PY
)
  [[ $rollouts_failed -eq 0 ]] || ok=false
fi

applied=$(grep -c -E 'serverside-applied|configured|created|unchanged' "$work/apply.out" || true)
end_ms=$(python3 -c 'import time; print(int(time.time()*1000))')
summary="sync ${sha:0:12}: ${applied} objects applied, ${rollouts_failed} rollouts unfinished, $(( (end_ms - start_ms) / 1000 ))s"
if $ok; then echo "${GREEN}ok${RESET} $summary"; else echo "${RED}FAILED${RESET} $summary" >&2; fi

PYTHONPATH="$ROOT${PYTHONPATH:+:$PYTHONPATH}" "$PY" - "$RUNLOG" "$ok" "$summary" "$sha" "$prune" \
  "$((end_ms - start_ms))" <<'PY' || log "warning: could not write run-log line to $RUNLOG"
import sys
from verdict_common.ids import new_id
from verdict_common.runlog import append_runlog, args_digest
path, ok, summary, sha, prune, latency = sys.argv[1:]
append_runlog(
    path, run_id=new_id("run"), incident_id=None, component="platform", tier="platform",
    model=None, tokens_in=0, tokens_out=0, cost_usd=0.0, latency_ms=float(latency),
    tool="sync", args_digest=args_digest({"commit": sha, "prune": prune == "1"}),
    ok=ok == "true", result_summary=summary[:300], evidence_id=new_id("ev"),
)
PY

$ok
