#!/usr/bin/env bash
# Print this machine's eval manifest as JSON: git SHA, config / agent config / pre-registration
# hashes, model, route, held-out check, tool versions, kind node image, image digests, host.
# Read-only (no cluster changes, so no cluster lock). Usage:
#   scripts/machine-manifest.sh [--split heldout] [--shard eval/shards/heldout-2.json]
set -euo pipefail
cd "$(dirname "$0")/.."
exec uv run python -m verdict_eval machine-manifest "$@"
