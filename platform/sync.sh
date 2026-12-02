#!/usr/bin/env bash
# make sync: apply platform/manifests at HEAD to kind-verdict (GitOps-lite).
#
#   platform/sync.sh [--repair-drift] [--timeout 300s]
#
# - Refuses if platform/manifests/ has uncommitted changes: the commit is the change.
# - Builds with kustomize and stamps every object's metadata with
#   verdict/commit=<HEAD sha> (metadata only, never pod templates, so a new commit
#   does not restart pods by itself). Workloads that read a ConfigMap get a pod-template
#   hash of that ConfigMap's data (scripts/sync_transform.py), so a committed ConfigMap
#   change rolls exactly the pods that read it.
# - Run it through scripts/with-cluster-lock (make sync does).
# - Server-side apply, field manager verdict-sync, --force-conflicts (Git wins over
#   anyone who patched the same fields by hand), under the cluster lock.
# - Fails on drift: after the apply, any field of a synced object that another field
#   manager owns and verdict-sync does not (scripts/sync_drift.py). Server-side apply
#   never removes such a field when Git drops it (e.g. after `kubectl replace` or
#   `kubectl patch`), and `kubectl diff --server-side` does not show it, so live state
#   would silently differ from Git. --repair-drift (make sync-repair) removes those fields
#   and takes the manager off the object; see docs/platform/sync.md.
# - Waits for every Deployment/StatefulSet/DaemonSet to finish rolling out, unless
#   VERDICT_SYNC_WAIT=0 (apply and stamp only; for faults whose rollout never finishes).
# - Leaves objects created outside Git alone (no pruning). --prune is reserved for a
#   later version and currently refuses: a correct ApplySet across two namespaces plus
#   cluster-scoped Namespaces needs a cluster-scoped parent we have not added yet.
# - Appends one run-log line (component platform, tool sync).
# Helm-managed kube-prometheus-stack objects are not part of this (make monitoring).
set -euo pipefail
source "$(dirname "$0")/../scripts/lib.sh"

timeout=300s
repair=false
while [[ $# -gt 0 ]]; do
  case $1 in
    --prune) die "--prune is not implemented yet (objects removed from Git stay in the cluster; delete them by hand)" ;;
    --repair-drift) repair=true ;;
    --timeout) timeout=$2; shift ;;
    *) die "unknown argument: $1 (usage: platform/sync.sh [--repair-drift] [--timeout 300s])" ;;
  esac
  shift
done

RUNLOG="${RUNLOG_PATH:-$ROOT/runs/platform.jsonl}"
start_ms=$(python3 -c 'import time; print(time.monotonic_ns() // 1000000)')  # monotonic: WSL2 steps the wall clock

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
kubectl kustomize "$work" >"$work/built.yaml"
"$PY" "$ROOT/scripts/sync_transform.py" "$work/built.yaml" "$work/namespaces.yaml" \
  "$work/all.yaml" >"$work/workloads.txt"

apply=("${KCTL[@]}" apply --server-side --field-manager=verdict-sync --force-conflicts)

log "sync $sha -> $KUBE_CONTEXT ($(grep -c '^kind:' "$work/built.yaml") objects)"
ok=true
summary=""
# Namespaces first, so namespaced objects never race their namespace.
if ! "${apply[@]}" -f "$work/namespaces.yaml" >"$work/apply.out" 2>&1 \
   || ! "${apply[@]}" -f "$work/all.yaml" >>"$work/apply.out" 2>&1; then
  ok=false
fi
cat "$work/apply.out"

# Drift: fields Git no longer has that another manager keeps alive (see header).
drifted=0
# Compare against the Git objects after API defaulting (a dry-run create of copies), so
# defaulted fields owned by e.g. "before-first-apply" are not drift.
git_args=(--git "$work/namespaces.yaml" --git "$work/all.yaml")
check_drift() {
  "${KCTL[@]}" get -f "$work/namespaces.yaml" -f "$work/all.yaml" -o json \
    --show-managed-fields >"$work/live.json" || return 2
  "$PY" "$ROOT/scripts/sync_drift.py" "${git_args[@]}" "$work/live.json" -- "${KCTL[@]}" \
    >"$work/drift.out"
}
if $ok; then
  rc=0; check_drift || rc=$?
  if [[ $rc -eq 1 ]] && $repair; then
    log "drift found; removing fields verdict-sync does not own"
    cat "$work/drift.out"
    "$PY" "$ROOT/scripts/sync_drift.py" --repair "${git_args[@]}" "$work/live.json" \
      -- "${KCTL[@]}" || true
    rc=0; check_drift || rc=$?
  fi
  if [[ $rc -eq 1 ]]; then
    drifted=$(grep -c ' owned by ' "$work/drift.out" || true)
    echo "${RED}drift:${RESET} live fields Git cannot remove (owned by another field manager):" >&2
    cat "$work/drift.out" >&2
    echo "Fix: make sync-repair (removes them and takes the manager off), or remove them" \
      "with the tool that wrote them. See docs/platform/sync.md." >&2
    ok=false
  elif [[ $rc -ne 0 ]]; then
    echo "${RED}drift check failed${RESET} (could not read the synced objects back)" >&2
    ok=false
  fi
fi

rollouts_failed=0
if [[ "${VERDICT_SYNC_WAIT:-1}" == "0" ]]; then
  log "VERDICT_SYNC_WAIT=0: not waiting for rollouts"
elif $ok; then
  while read -r kind ns name; do
    if ! "${KCTL[@]}" -n "$ns" rollout status "$kind/$name" --timeout="$timeout" >/dev/null 2>&1; then
      echo "${RED}rollout not finished:${RESET} $ns $kind/$name" >&2
      rollouts_failed=$((rollouts_failed + 1))
    fi
  done <"$work/workloads.txt"
  [[ $rollouts_failed -eq 0 ]] || ok=false
fi

applied=$(grep -c -E 'serverside-applied|configured|created|unchanged' "$work/apply.out" || true)
end_ms=$(python3 -c 'import time; print(time.monotonic_ns() // 1000000)')
summary="sync ${sha:0:12}: ${applied} objects applied, ${drifted} drifted, ${rollouts_failed} rollouts unfinished, $(( (end_ms - start_ms) / 1000 ))s"
if $ok; then echo "${GREEN}ok${RESET} $summary"; else echo "${RED}FAILED${RESET} $summary" >&2; fi

# A sync that cannot record itself counts as failed: the eval relies on the run log.
if ! PYTHONPATH="$ROOT${PYTHONPATH:+:$PYTHONPATH}" "$PY" - "$RUNLOG" "$ok" "$summary" "$sha" \
  "$((end_ms - start_ms))" <<'PY'; then
import sys
from verdict_common.ids import new_id
from verdict_common.runlog import append_runlog, args_digest
path, ok, summary, sha, latency = sys.argv[1:]
append_runlog(
    path, run_id=new_id("run"), incident_id=None, component="platform", tier="platform",
    model=None, tokens_in=0, tokens_out=0, cost_usd=0.0, latency_ms=max(0.0, float(latency)),
    tool="sync", args_digest=args_digest({"commit": sha}),
    ok=ok == "true", result_summary=summary[:300], evidence_id=new_id("ev"),
)
PY
  echo "${RED}FAILED${RESET} could not write the run-log line to $RUNLOG" >&2
  exit 1
fi

$ok
