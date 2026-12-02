#!/usr/bin/env bash
# (Sid, machine C setup) Print this eval machine's platform facts as JSON, so two machines can be compared:
#   scripts/platform-facts.sh > /tmp/a.json   (on each machine)
#   diff <(jq -S . a.json) <(jq -S . b.json)
# Read-only: it changes nothing in the cluster and takes no cluster lock. It only ever
# reads the kind-verdict context. The output holds no secrets, hostnames, user names
# or host paths.
#
#   --practice-seconds N   wall-clock seconds of the practice incident (optional;
#                          recorded as practice_incident_seconds, else null)
set -euo pipefail
source "$(dirname "$0")/lib.sh"

practice=null
while [[ $# -gt 0 ]]; do
  case "$1" in
    --practice-seconds) practice="${2:?--practice-seconds needs a number}"; shift 2 ;;
    -h|--help) sed -n '2,11p' "$0" | sed 's/^# \{0,1\}//'; exit 0 ;;
    *) echo "unknown argument: $1" >&2; exit 64 ;;
  esac
done
[[ "$practice" == null || "$practice" =~ ^(0|[1-9][0-9]*)(\.[0-9]+)?$ ]] \
  || { echo "--practice-seconds must be a number" >&2; exit 64; }

for t in docker kubectl kind helm jq git; do
  command -v "$t" >/dev/null 2>&1 || { echo "MISSING: $t (run: make ram-check)" >&2; exit 1; }
done
docker info >/dev/null 2>&1 || { echo "Docker daemon is not running" >&2; exit 1; }

NODE="${CLUSTER_NAME}-control-plane"
docker inspect "$NODE" >/dev/null 2>&1 \
  || { echo "kind node $NODE not found (run: make cluster-up)" >&2; exit 1; }

os="$(uname -s | tr '[:upper:]' '[:lower:]')"
case "$(uname -m)" in
  arm64|aarch64) arch=arm64 ;;
  x86_64|amd64) arch=amd64 ;;
  *) arch="$(uname -m)" ;;
esac

if [[ "$os" == darwin ]]; then
  os_version="macOS $(sw_vers -productVersion)"
  cpu_model="$(sysctl -n machdep.cpu.brand_string)"
  ram_bytes="$(sysctl -n hw.memsize)"
  host_cpus="$(sysctl -n hw.ncpu)"
else
  os_version="$( (. /etc/os-release 2>/dev/null && echo "${PRETTY_NAME:-}") || true)"
  [[ -n "$os_version" ]] || os_version="$(uname -sr)"
  cpu_model="$(awk -F': *' '/^model name/ { print $2; exit }' /proc/cpuinfo)"
  [[ -n "$cpu_model" ]] || cpu_model="$(tr -d '\0' < /proc/device-tree/model 2>/dev/null || true)"
  [[ -n "$cpu_model" ]] || cpu_model=unknown   # ARM Linux often has no "model name" line
  ram_bytes="$(awk '/MemTotal/ { printf "%.0f\n", $2 * 1024 }' /proc/meminfo)"
  host_cpus="$(nproc)"
fi
# WSL2 reports a Linux kernel; say so, because Docker's limits then come from .wslconfig.
wsl=false
grep -qi microsoft /proc/sys/kernel/osrelease 2>/dev/null && wsl=true

# How the Docker VM runs amd64 binaries (the Online Boutique images are amd64-only).
# The kind node shares the VM's kernel, so its binfmt_misc table is the VM's.
binfmt() { docker exec "$NODE" sh -c "cat /proc/sys/fs/binfmt_misc/$1 2>/dev/null" || true; }
node_arch="$("${KCTL[@]}" get nodes -o jsonpath='{.items[0].status.nodeInfo.architecture}')"
if [[ "$node_arch" == amd64 ]]; then
  emulation=none
elif binfmt rosetta | grep -q '^enabled'; then
  emulation=rosetta
elif binfmt qemu-x86_64 | grep -q '^enabled'; then
  emulation=qemu
else
  emulation=missing
fi

# "image<TAB>imageID" for every container of every Running pod, sorted and unique.
pod_images="$("${KCTL[@]}" get pods -A --field-selector=status.phase=Running \
  -o jsonpath='{range .items[*]}{range .status.containerStatuses[*]}{.image}{"\t"}{.imageID}{"\n"}{end}{end}' \
  | LC_ALL=C sort -u)"

# The commit `make sync` stamped on the cluster (verdict/commit; null in the JSON if the
# Deployment carries no such annotation), and the newest origin/main commit this
# checkout contains. A failed lookup stops the script.
cluster_commit="$("${KCTL[@]}" -n boutique get deployment frontend \
  -o jsonpath='{.metadata.annotations.verdict/commit}')"
main_commit="$(git -C "$ROOT" merge-base HEAD origin/main 2>/dev/null \
  || git -C "$ROOT" rev-parse HEAD)"

# Collect every remaining fact first: a failed command stops the script here (set -e)
# instead of putting an empty string into the manifest.
docker_version="$(docker version --format '{{.Server.Version}}')"
docker_os="$(docker info --format '{{.OperatingSystem}}')"
docker_arch="$(docker info --format '{{.Architecture}}')"
docker_mem="$(docker info --format '{{.MemTotal}}')"
docker_cpus="$(docker info --format '{{.NCPU}}')"
kind_version="$(kind version | awk '{print $2}')"
kubectl_version="$(kubectl version --client -o json | jq -r .clientVersion.gitVersion)"
helm_version="$(helm version --short)"
node_image="$(docker inspect "$NODE" --format '{{.Config.Image}}')"
node_image_id="$(docker inspect "$NODE" --format '{{.Image}}')"
kubelet="$("${KCTL[@]}" get nodes -o jsonpath='{.items[0].status.nodeInfo.kubeletVersion}')"
runtime="$("${KCTL[@]}" get nodes -o jsonpath='{.items[0].status.nodeInfo.containerRuntimeVersion}')"
for v in os_version cpu_model ram_bytes host_cpus node_arch pod_images main_commit \
         docker_version docker_os docker_arch docker_mem docker_cpus kind_version \
         kubectl_version helm_version node_image node_image_id kubelet runtime; do
  [[ -n "${!v}" ]] || { echo "could not read $v" >&2; exit 1; }
done

jq -n -S \
  --arg os "$os" --arg arch "$arch" --arg os_version "$os_version" \
  --arg cpu_model "$cpu_model" --argjson ram_bytes "$ram_bytes" \
  --argjson host_cpus "$host_cpus" --argjson wsl "$wsl" \
  --arg docker_version "$docker_version" --arg docker_os "$docker_os" \
  --arg docker_arch "$docker_arch" --argjson docker_mem "$docker_mem" \
  --argjson docker_cpus "$docker_cpus" --arg emulation "$emulation" \
  --arg kind "$kind_version" --arg kubectl "$kubectl_version" --arg helm "$helm_version" \
  --arg node_image "$node_image" --arg node_image_id "$node_image_id" \
  --arg node_arch "$node_arch" --arg kubelet "$kubelet" --arg runtime "$runtime" \
  --arg pod_images "$pod_images" \
  --arg cluster_commit "$cluster_commit" --arg main_commit "$main_commit" \
  --argjson practice "$practice" \
  '{
    schema_version: "0.1",
    host: {
      platform: "\($os)/\($arch)", os_version: $os_version, cpu_model: $cpu_model,
      cpus: $host_cpus, ram_bytes: $ram_bytes, wsl: $wsl
    },
    docker: {
      server_version: $docker_version, engine: $docker_os, arch: $docker_arch,
      memory_limit_bytes: $docker_mem, cpu_limit: $docker_cpus,
      amd64_emulation: $emulation
    },
    tools: { kind: $kind, kubectl_client: $kubectl, helm: $helm },
    node: {
      image: $node_image, image_id: $node_image_id, arch: $node_arch,
      kubelet: $kubelet, container_runtime: $runtime
    },
    pod_images: ($pod_images | split("\n") | map(select(length > 0) | split("\t")
      | { image: .[0], image_id: .[1] })),
    commits: { main: $main_commit,
      cluster_sync: (if $cluster_commit == "" then null else $cluster_commit end) },
    practice_incident_seconds: $practice
  }'
