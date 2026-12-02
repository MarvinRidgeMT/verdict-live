#!/usr/bin/env bash
# Evening integration routine (owner: Anish, P11). `make integrate` runs this.
#
#   scripts/integrate.sh [--dry-run] [--date YYYY-MM-DD] [--skip-e2e]
#
# Fetches, lists open PRs and fresh branches, builds a local integration/<date> branch
# from origin/main in .integration/<date>, merges every open PR labelled
# ready-to-integrate (PR-number order; conflicts are aborted and reported), runs
# make ci (or make test lint) and make e2e there, then writes docs/integration/<date>.md
# and refreshes docs/integration/gates.md.
#
# It never pushes, never merges a PR and never changes anyone's PR. gh is read-only here.
set -euo pipefail

repo_root="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$repo_root"

for tool in git gh uv; do
  command -v "$tool" >/dev/null || { echo "integrate: $tool not found" >&2; exit 127; }
done
gh auth status >/dev/null 2>&1 || { echo "integrate: run 'gh auth login' first" >&2; exit 1; }

exec uv run python -m integration.integrate "$@"
