#!/usr/bin/env bash
# Secrets guard: gitleaks with .gitleaks.toml (pinned binary from scripts/ci/tools.sh).
#   secrets.sh staged          pre-commit: the staged diff
#   secrets.sh history [REV]   every commit reachable from REV (default HEAD); CI and `make ci`
# Exit 1 on any finding. Secrets are redacted in the output.
set -euo pipefail

ROOT="$(git rev-parse --show-toplevel)"
cd "$ROOT"
BIN="$("$ROOT/scripts/ci/tools.sh" gitleaks)"
GITLEAKS=(
  "$BIN/gitleaks" git
  --config "$ROOT/.gitleaks.toml"
  --redact --no-banner --ignore-gitleaks-allow --exit-code 1
)

case "${1:-}" in
  staged)
    exec "${GITLEAKS[@]}" --pre-commit --staged --verbose "$ROOT" ;;
  history)
    exec "${GITLEAKS[@]}" --verbose --log-opts="${2:-HEAD}" "$ROOT" ;;
  *)
    echo "usage: $0 staged | history [REV]" >&2
    exit 2 ;;
esac
