#!/usr/bin/env bash
# Secrets guard: gitleaks with .gitleaks.toml (pinned binary from scripts/ci/tools.sh).
#   secrets.sh staged               pre-commit: the staged diff
#   secrets.sh history [REV|--all]  every commit reachable from REV (default HEAD); CI, make ci
#   secrets.sh dir PATH             a directory (e2e checks runs/ before uploading it)
# Exit 1 on any finding. Secrets are redacted in the output. Config and tools come from this
# script's repo; the git repo scanned is the one you're in.
set -euo pipefail

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
BIN="$("$HERE/scripts/ci/tools.sh" gitleaks)"
GITLEAKS=(
  "$BIN/gitleaks"
  --config "$HERE/.gitleaks.toml"
  --redact --no-banner --ignore-gitleaks-allow --exit-code 1 --verbose
)
# gitleaks parses `git log -p`; forced diff colours make it silently see nothing (gitleaks#2284).
export GIT_CONFIG_COUNT=2
export GIT_CONFIG_KEY_0=color.ui GIT_CONFIG_VALUE_0=never
export GIT_CONFIG_KEY_1=color.diff GIT_CONFIG_VALUE_1=never

case "${1:-}" in
  staged)
    exec "${GITLEAKS[@]}" git --pre-commit --staged "$(git rev-parse --show-toplevel)" ;;
  history)
    exec "${GITLEAKS[@]}" git --log-opts="${2:-HEAD}" "$(git rev-parse --show-toplevel)" ;;
  dir)
    exec "${GITLEAKS[@]}" dir "${2:?usage: $0 dir PATH}" ;;
  *)
    echo "usage: $0 staged | history [REV|--all] | dir PATH" >&2
    exit 2 ;;
esac
