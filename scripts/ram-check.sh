#!/usr/bin/env bash
# Report the machine's capacity for the verdict cluster and record it in
# docs/platform/ram.md (between the ram-check markers; the rest of the file is kept).
# Exit 1 if a required tool is missing (prints the install command), exit 3 if
# Docker has under 6 GB of memory. --no-write checks without touching ram.md
# (cluster-up uses it so the docs stay clean).
set -euo pipefail
source "$(dirname "$0")/lib.sh"
write_doc=1
[[ "${1:-}" == "--no-write" ]] && write_doc=0

MIN_DOCKER_BYTES=$((6 * 1024 * 1024 * 1024))
OUT="$ROOT/docs/platform/ram.md"
os="$(uname -s)"; arch="$(uname -m)"
gib() { awk -v b="$1" 'BEGIN { printf "%.1f GiB", b / 1073741824 }'; }

install_hint() {
  local tool=$1
  if [[ "$os" == "Darwin" ]]; then
    case $tool in
      docker) echo "install Docker Desktop: https://docs.docker.com/desktop/setup/install/mac-install/ (then: open -a Docker)" ;;
      kubectl) echo "brew install kubectl" ;;
      kind|helm) echo "scripts/install-tools.sh   (pinned, into .tools/bin; or: brew install $tool)" ;;
      jq) echo "brew install jq   (macOS 15+ ships /usr/bin/jq)" ;;
      python3) echo "xcode-select --install   (or: brew install python)" ;;
      curl) echo "ships with macOS" ;;
    esac
  else
    case $tool in
      docker) echo "curl -fsSL https://get.docker.com | sh" ;;
      kubectl) echo "see https://kubernetes.io/docs/tasks/tools/install-kubectl-linux/" ;;
      kind|helm) echo "scripts/install-tools.sh   (pinned, into .tools/bin)" ;;
      jq|python3|curl) echo "sudo apt-get install -y $tool   (or your distro's package manager)" ;;
    esac
  fi
}

missing=0
for t in docker kubectl kind helm jq python3 curl; do
  if ! command -v "$t" >/dev/null 2>&1; then
    echo "MISSING: $t -> $(install_hint "$t")" >&2; missing=1
  fi
done
[[ $missing -eq 0 ]] || exit 1
# Not needed for the cluster, only to package training history (make history): warn only.
if ! command -v zstd >/dev/null 2>&1; then
  if [[ "$os" == "Darwin" ]]; then hint="brew install zstd"; else hint="sudo apt-get install -y zstd"; fi
  echo "NOTE: zstd not found; history packaging needs it -> $hint" >&2
fi

if [[ "$os" == "Darwin" ]]; then
  total=$(sysctl -n hw.memsize); cpus=$(sysctl -n hw.ncpu)
  page=$(sysctl -n hw.pagesize)
  free=$(vm_stat | awk -v p="$page" '/Pages (free|inactive|speculative)/ { gsub("\\.","",$NF); s += $NF } END { print s * p }')
else
  total=$(awk '/MemTotal/ {print $2 * 1024}' /proc/meminfo); cpus=$(nproc)
  free=$(awk '/MemAvailable/ {print $2 * 1024}' /proc/meminfo)
fi

if ! docker info >/dev/null 2>&1; then
  echo "Docker daemon is not running. Start it (macOS: open -a Docker) and re-run." >&2
  exit 1
fi
dmem=$(docker info --format '{{.MemTotal}}'); dcpu=$(docker info --format '{{.NCPU}}')
dos=$(docker info --format '{{.OperatingSystem}}'); darch=$(docker info --format '{{.Architecture}}')

report=$(cat <<EOF
Measured: $(date -u +%Y-%m-%dT%H:%M:%SZ) by \`make ram-check\`

| Item | Value |
|---|---|
| OS / arch | $os $(uname -r) / $arch |
| Host RAM total | $(gib "$total") |
| Host RAM available (free+inactive) | $(gib "$free") |
| Host CPUs | $cpus |
| Docker engine | $dos, $darch |
| **Docker memory limit** | **$(gib "$dmem")** |
| Docker CPU limit | $dcpu |
| docker | $(docker version --format '{{.Server.Version}}') |
| kind | $(kind version | awk '{print $2}') |
| kubectl | $(kubectl version --client -o json | jq -r .clientVersion.gitVersion) |
| helm | $(helm version --short) |
EOF
)
echo "$report"

if [[ $write_doc -eq 1 ]]; then
mkdir -p "$(dirname "$OUT")"
[[ -f "$OUT" ]] || printf '# RAM budget\n\n## Machine (ram-check)\n<!-- ram-check:begin -->\n<!-- ram-check:end -->\n' >"$OUT"
python3 - "$OUT" "$report" <<'PY'
import re, sys
path, report = sys.argv[1], sys.argv[2]
text = open(path).read()
block = f"<!-- ram-check:begin -->\n{report}\n<!-- ram-check:end -->"
text = re.sub(r"<!-- ram-check:begin -->.*?<!-- ram-check:end -->", lambda _: block, text, flags=re.S)
open(path, "w").write(text)
PY
fi

if (( dmem < MIN_DOCKER_BYTES )); then
  echo "${RED}STOP:${RESET} Docker has $(gib "$dmem"), under the 6 GiB minimum." >&2
  echo "Raise it in Docker Desktop > Settings > Resources > Memory, or use a cloud VM." >&2
  exit 3
fi
echo "${GREEN}ok${RESET}: Docker has $(gib "$dmem") (>= 6 GiB)"
