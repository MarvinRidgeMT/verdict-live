#!/usr/bin/env bash
# Install pinned CI tools into .tools/bin (git-ignored), verifying sha256 against the values
# below (copied from each release's checksum file). Prints the bin dir on stdout.
#   scripts/ci/tools.sh [gitleaks|kubeconform|kustomize]...   (default: all)
# Bump a version: update VERSION and all three hashes from the release's checksums file.
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
BIN="$ROOT/.tools/bin"
mkdir -p "$BIN"

GITLEAKS_VERSION=8.30.1
KUBECONFORM_VERSION=0.8.0
KUSTOMIZE_VERSION=5.8.3

case "$(uname -s)-$(uname -m)" in
  Linux-x86_64)   PLAT=linux-amd64 ;;
  Darwin-arm64)   PLAT=darwin-arm64 ;;
  Darwin-x86_64)  PLAT=darwin-amd64 ;;
  *) echo "tools.sh: unsupported platform $(uname -s)-$(uname -m)" >&2; exit 2 ;;
esac

sha_for() {  # tool plat -> pinned sha256
  case "$1-$2" in
    gitleaks-linux-amd64)    echo 551f6fc83ea457d62a0d98237cbad105af8d557003051f41f3e7ca7b3f2470eb ;;
    gitleaks-darwin-arm64)   echo b40ab0ae55c505963e365f271a8d3846efbc170aa17f2607f13df610a9aeb6a5 ;;
    gitleaks-darwin-amd64)   echo dfe101a4db2255fc85120ac7f3d25e4342c3c20cf749f2c20a18081af1952709 ;;
    kubeconform-linux-amd64) echo 9bc2bffbf71f261128533edaf912153948b7ff238f9a531ae6d34466ec287883 ;;
    kubeconform-darwin-arm64) echo f84f4dfbebf4a6b0b230385fa065a39ea35e02608c2b50d025dcf64775a69d67 ;;
    kubeconform-darwin-amd64) echo 71dbc87ac9f24099a62b93570e65aa06312ba6ac8aea63b7f86e9d999edf5a92 ;;
    kustomize-linux-amd64)   echo cb9e31198d3f63b44848bd0afc4c8efc56e6cfef9c93a4a39a211940e6decd61 ;;
    kustomize-darwin-arm64)  echo 4cbb08e209d8fff47cd60bfb6407daaf5ee699f9b9295849a1065024fac2d1ef ;;
    kustomize-darwin-amd64)  echo d08fb85846c3d977f0e2a66e7ff45f1b5264c294685e5e726e1a8bdfe0da8dee ;;
    *) return 1 ;;
  esac
}

url_for() {  # tool plat -> release tarball url
  local os=${2%-*} arch=${2#*-}
  case "$1" in
    gitleaks)
      local garch=$arch; [[ $arch == amd64 ]] && garch=x64
      echo "https://github.com/gitleaks/gitleaks/releases/download/v${GITLEAKS_VERSION}/gitleaks_${GITLEAKS_VERSION}_${os}_${garch}.tar.gz" ;;
    kubeconform)
      echo "https://github.com/yannh/kubeconform/releases/download/v${KUBECONFORM_VERSION}/kubeconform-${os}-${arch}.tar.gz" ;;
    kustomize)
      echo "https://github.com/kubernetes-sigs/kustomize/releases/download/kustomize%2Fv${KUSTOMIZE_VERSION}/kustomize_v${KUSTOMIZE_VERSION}_${os}_${arch}.tar.gz" ;;
  esac
}

version_for() {
  case "$1" in
    gitleaks) echo "$GITLEAKS_VERSION" ;;
    kubeconform) echo "$KUBECONFORM_VERSION" ;;
    kustomize) echo "$KUSTOMIZE_VERSION" ;;
  esac
}

sha256_of() {
  if command -v sha256sum >/dev/null; then sha256sum "$1" | cut -d' ' -f1
  else shasum -a 256 "$1" | cut -d' ' -f1; fi
}

install_tool() {
  local tool=$1 stamp
  stamp="$BIN/.$1-$(version_for "$1")"
  [[ -x "$BIN/$tool" && -f "$stamp" ]] && return 0
  local expected url tmp
  expected=$(sha_for "$tool" "$PLAT") || { echo "tools.sh: no pinned hash for $tool on $PLAT" >&2; exit 2; }
  url=$(url_for "$tool" "$PLAT")
  tmp=$(mktemp -d)
  trap 'rm -rf "$tmp"' RETURN
  curl -fsSL --retry 3 -o "$tmp/pkg.tar.gz" "$url"
  local actual; actual=$(sha256_of "$tmp/pkg.tar.gz")
  if [[ "$actual" != "$expected" ]]; then
    echo "tools.sh: sha256 mismatch for $tool ($actual != $expected); refusing to install" >&2
    exit 3
  fi
  tar -xzf "$tmp/pkg.tar.gz" -C "$tmp" "$tool"
  install -m 0755 "$tmp/$tool" "$BIN/$tool"
  rm -f "$BIN/.$tool-"*
  touch "$stamp"
  echo "tools.sh: installed $tool $(version_for "$tool") ($PLAT)" >&2
}

tools=("$@")
[[ ${#tools[@]} -eq 0 ]] && tools=(gitleaks kubeconform kustomize)
for t in "${tools[@]}"; do install_tool "$t"; done
echo "$BIN"
