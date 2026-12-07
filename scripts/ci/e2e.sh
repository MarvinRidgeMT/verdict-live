#!/usr/bin/env bash
# End-to-end run for the e2e workflow (CI runners only; on a laptop, only the P1 session builds
# the cluster). Picks a profile from runner RAM, then:
#   full: make cluster-up -> make status -> inject one OOM train variant -> wait for incident.json
#         -> clear the fault -> verify run
#   lite: make cluster-up (VERDICT_PROFILE=lite) -> make status
# Any stage whose command doesn't exist yet (or is still a TODO stub) is skipped and reported as
# skipped in the job summary: the summary never claims more than actually ran.
# Commands are overridable so P1/P2/P4 can wire their real interfaces without editing this file:
#   E2E_INJECT_CMD  (default: make inject FAMILY=oom VARIANT=train)
#   E2E_CLEAR_CMD   (default: make clear-faults)
#   E2E_VERIFY_CMD  (default: make verify)
#   E2E_INCIDENT_TIMEOUT seconds to wait for runs/**/incident.json (default 600)
set -euo pipefail

if [[ "${CI:-}" != "true" && "${E2E_ALLOW_LOCAL:-}" != "1" ]]; then
  echo "e2e.sh creates and deletes a kind cluster; it runs in CI only." >&2
  echo "On a laptop only the P1 session builds the cluster (set E2E_ALLOW_LOCAL=1 to override)." >&2
  exit 2
fi

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
cd "$ROOT"
FULL_MIN_GIB=15 # public-repo runners have 16 GB; private-repo runners have 8 GB
SUMMARY="${GITHUB_STEP_SUMMARY:-/dev/stdout}"
INJECT_CMD="${E2E_INJECT_CMD:-make inject FAMILY=oom VARIANT=train}"
CLEAR_CMD="${E2E_CLEAR_CMD:-make clear-faults}"
VERIFY_CMD="${E2E_VERIFY_CMD:-make verify}"
INCIDENT_TIMEOUT="${E2E_INCIDENT_TIMEOUT:-600}"

ROWS=()
row() { ROWS+=("| $1 | $2 | $3 |"); }
write_summary() {
  local table
  table="$(
    echo "## e2e: profile \`$PROFILE\` (runner RAM ${MEM_GIB} GiB)"
    echo
    echo "| Stage | Result | Note |"
    echo "|---|---|---|"
    printf '%s\n' "${ROWS[@]}"
  )"
  echo "$table"  # in the job log too
  [[ "$SUMMARY" != /dev/stdout ]] && echo "$table" >>"$SUMMARY"
  return 0
}

cluster_diagnostics() {
  command -v kubectl >/dev/null || return 0
  kubectl config get-contexts kind-verdict >/dev/null 2>&1 || return 0
  echo "==> failure diagnostics (no Secret objects or values)"
  kubectl --context kind-verdict get nodes -o wide || true
  kubectl --context kind-verdict get pods -A -o wide || true
  kubectl --context kind-verdict get events -A --sort-by=.lastTimestamp | tail -100 || true
  kubectl --context kind-verdict describe nodes || true
}

finish() {
  local rc=$?
  if ((rc != 0)); then cluster_diagnostics; fi
  write_summary
}
trap finish EXIT

mem_gib() {
  if [[ -r /proc/meminfo ]]; then
    awk '/MemTotal/ {printf "%d", $2 / 1048576}' /proc/meminfo
  else
    echo $(($(sysctl -n hw.memsize) / 1073741824))
  fi
}

# A make target is usable if it exists and isn't a TODO stub (P0 left `@echo "TODO (P1/P3)"`).
make_target_ready() {
  local out
  out="$(make -n "$1" 2>/dev/null)" || return 1
  ! grep -q 'TODO' <<<"$out"
}

# Usable if it's a ready make target, or a non-make command whose program exists.
cmd_ready() {
  local words=() i=0
  read -r -a words <<<"$1"
  while [[ $i -lt ${#words[@]} && "${words[$i]}" == *=* ]]; do i=$((i + 1)); done  # FOO=1 prefixes
  if [[ "${words[$i]:-}" == "make" ]]; then
    make_target_ready "${words[$((i + 1))]:-}"
  else
    command -v "${words[$i]:-}" >/dev/null
  fi
}

stage() {  # name, command; fail the job if a ready command fails
  local name=$1 cmd=$2
  if ! cmd_ready "$cmd"; then
    row "$name" "skipped" "\`$cmd\` not available yet"
    return 2
  fi
  echo "==> $name: $cmd"
  if bash -c "$cmd"; then
    row "$name" "passed" "\`$cmd\`"
  else
    row "$name" "FAILED" "\`$cmd\`"
    exit 1
  fi
}

MEM_GIB="$(mem_gib)"
PROFILE="${E2E_PROFILE:-auto}"
if [[ "$PROFILE" == "auto" ]]; then
  if ((MEM_GIB >= FULL_MIN_GIB)); then PROFILE=full; else PROFILE=lite; fi
fi
export VERDICT_PROFILE="$PROFILE"

if ! stage "cluster-up" "make cluster-up"; then
  row "everything else" "skipped" "no cluster: e2e did not run (make cluster-up is still a stub)"
  exit 0
fi
stage "status" "make status" || true

if [[ "$PROFILE" == "lite" ]]; then
  row "inject OOM train variant" "skipped" "lite profile: ${MEM_GIB} GiB < ${FULL_MIN_GIB} GiB"
  exit 0
fi

mkdir -p runs
STAMP="$(mktemp)"
if ! stage "inject OOM train variant" "$INJECT_CMD"; then
  row "incident.json / verify" "skipped" "nothing injected"
  exit 0
fi

echo "==> waiting up to ${INCIDENT_TIMEOUT}s for runs/**/incident.json"
deadline=$((SECONDS + INCIDENT_TIMEOUT))
incident=""
while ((SECONDS < deadline)); do
  incident="$(find runs -name incident.json -newer "$STAMP" -print -quit 2>/dev/null || true)"
  [[ -n "$incident" ]] && break
  sleep 10
done
if [[ -z "$incident" ]]; then
  row "incident.json" "FAILED" "none within ${INCIDENT_TIMEOUT}s"
  exit 1
fi
row "incident.json" "passed" "\`$incident\`"

stage "clear fault" "$CLEAR_CMD" || true
stage "verify run" "$VERIFY_CMD" || true
