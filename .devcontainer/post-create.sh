#!/usr/bin/env bash
# Codespaces / dev container setup: the tools `make doctor` checks, then the Python env.
set -euo pipefail
sudo apt-get update -qq && sudo apt-get install -y -qq jq zstd >/dev/null
if ! command -v kind >/dev/null; then
  arch=$(dpkg --print-architecture)
  curl -fsSLo /tmp/kind "https://kind.sigs.k8s.io/dl/v0.33.0/kind-linux-${arch}"
  sudo install -m 0755 /tmp/kind /usr/local/bin/kind
fi
command -v uv >/dev/null || curl -LsSf https://astral.sh/uv/install.sh | sh
command -v claude >/dev/null || npm install -g @anthropic-ai/claude-code >/dev/null
export PATH="$HOME/.local/bin:$PATH"
uv sync
cat <<'MSG'

Verdict Live is set up. Next:
  make doctor                      # checks tools, SIE_API_KEY and CLAUDE_CODE_OAUTH_TOKEN
  make keys                        # once: signing key for verify results
  make demo SCENARIOS=oom-tier0    # builds the cluster and runs one incident end to end (~12 min)
  make demo-down                   # delete the cluster
MSG
