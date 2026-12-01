#!/usr/bin/env bash
# Fast CI steps. The GitHub workflow (.github/workflows/ci.yml) and `make ci` both call this, so a
# green `make ci` means a green CI run. Every step skips with a notice when the code it checks
# doesn't exist yet: nobody has to fix CI for code that isn't there.
#   scripts/ci/run.sh lint|test|contracts|faults|manifests|guards|secrets|all
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
cd "$ROOT"
UV="${UV:-uv}"
# Kubeconform CRD schemas (ServiceMonitor, PrometheusRule, ...) for monitoring.coreos.com etc.,
# pinned to a datreeio/CRDs-catalog commit (2026-11-11) so results are reproducible.
CRD_CATALOG=89c736bdde38b5fecd0f8436ec5f3aa3679a3b86
CRD_SCHEMAS="https://raw.githubusercontent.com/datreeio/CRDs-catalog/${CRD_CATALOG}/{{.Group}}/{{.ResourceKind}}_{{.ResourceAPIVersion}}.json"

notice() {  # visible in the Actions UI and in local output
  if [[ "${GITHUB_ACTIONS:-}" == "true" ]]; then echo "::notice title=$1::$2"; else echo "SKIP $1: $2"; fi
}
header() { echo; echo "==> $1"; }

step_lint() {
  header "lint: ruff check + ruff format --check"
  "$UV" run --frozen ruff check .
  "$UV" run --frozen ruff format --check .
}

step_test() {
  header "test: pytest (live tests skipped)"
  "$UV" run --frozen pytest -m "not live"
}

step_contracts() {
  header "contracts: examples and samples/fixtures validate against contracts/"
  if [[ ! -d contracts ]]; then notice contracts "no contracts/ yet"; return 0; fi
  "$UV" run --frozen python scripts/ci/contracts_check.py "$ROOT"
}

step_faults() {
  header "faults: python -m faults validate + leak test"
  if [[ -f faults/__main__.py ]]; then
    "$UV" run --frozen python -m faults validate
  else
    notice faults "faults/__main__.py not there yet (P2); skipping 'python -m faults validate'"
  fi
  local leak_tests
  leak_tests=$(git ls-files 'tests/*leak*.py' 'faults/*leak*.py' 'faults/**/*leak*.py' | grep -E '(^|/)test_[^/]*\.py$' || true)
  if [[ -n "$leak_tests" ]]; then
    # shellcheck disable=SC2086
    "$UV" run --frozen pytest -q $leak_tests
  else
    notice faults-leak "no faults leak test yet (P2); skipping"
  fi
}

kube_version() {  # Kubernetes version of the kind node image pinned in platform/VERSIONS.md
  { grep -i 'node image' platform/VERSIONS.md 2>/dev/null || true; } \
    | grep -oE 'v[0-9]+\.[0-9]+\.[0-9]+' | head -1 | tr -d v || true
}

step_manifests() {
  header "manifests: kustomize build platform/manifests | kubeconform -strict"
  if ! compgen -G "platform/manifests/kustomization.y*ml" >/dev/null; then
    notice manifests "no platform/manifests/kustomization.yaml yet (P1); skipping"
    return 0
  fi
  local bin version
  bin="$(scripts/ci/tools.sh kustomize kubeconform)"
  version="$(kube_version)"
  local args=(-strict -summary -schema-location default -schema-location "$CRD_SCHEMAS")
  if [[ -n "$version" ]]; then
    args+=(-kubernetes-version "$version")
  else
    notice manifests-version "no node image version in platform/VERSIONS.md; validating against latest schemas"
  fi
  # stdin, not a temp file: kubeconform silently skips files without a .yaml/.json extension
  "$bin/kustomize" build platform/manifests | "$bin/kubeconform" "${args[@]}" -
}

step_guards() {
  header "guards: held-out, held-out hash, secret paths, ground-truth paths, large files"
  "$UV" run --frozen python scripts/guards/check.py tree
  "$UV" run --frozen python scripts/guards/check.py history HEAD
}

step_secrets() {
  header "secrets: gitleaks over every commit reachable from HEAD"
  scripts/guards/secrets.sh history HEAD
}

ALL=(lint test contracts faults manifests guards secrets)

run_all() {  # run every step, report all failures at the end
  # Each step runs in a subshell *outside* any `if`: bash ignores `set -e` in anything called
  # from a condition, which would let a failing first command hide behind a passing last one.
  local failed=() rc
  for s in "${ALL[@]}"; do
    set +e
    ( set -e; "step_$s" )
    rc=$?
    set -e
    ((rc == 0)) || failed+=("$s")
  done
  echo
  if [[ ${#failed[@]} -gt 0 ]]; then
    echo "make ci: FAILED: ${failed[*]}"
    return 1
  fi
  echo "make ci: all steps passed (${ALL[*]})"
}

case "${1:-all}" in
  all) run_all ;;
  lint|test|contracts|faults|manifests|guards|secrets) "step_$1" ;;
  *) echo "usage: $0 [all|${ALL[*]// /|}]" >&2; exit 2 ;;
esac
