#!/usr/bin/env bash
# Install pinned kind and helm into .tools/bin (repo-local, no sudo, no Homebrew).
# Versions come from platform/versions.env. Downloads are checked against the
# upstream sha256 files. Idempotent: skips a tool that is already at the pinned version.
set -euo pipefail

ROOT="$(cd "$(dirname "$0")/.." && pwd)"
# shellcheck source=../platform/versions.env
source "$ROOT/platform/versions.env"
BIN="$ROOT/.tools/bin"
mkdir -p "$BIN"

os="$(uname -s | tr '[:upper:]' '[:lower:]')"
case "$(uname -m)" in
  arm64|aarch64) arch=arm64 ;;
  x86_64|amd64) arch=amd64 ;;
  *) echo "unsupported architecture: $(uname -m)" >&2; exit 1 ;;
esac

sha256() { if command -v sha256sum >/dev/null; then sha256sum "$1"; else shasum -a 256 "$1"; fi | awk '{print $1}'; }

verify() { # file expected
  local got; got="$(sha256 "$1")"
  if [[ "$got" != "$2" ]]; then
    echo "checksum mismatch for $1: got $got want $2" >&2; rm -f "$1"; exit 1
  fi
}

tmp="$(mktemp -d)"; trap 'rm -rf "$tmp"' EXIT

if [[ -x "$BIN/kind" ]] && "$BIN/kind" version | grep -q "kind ${KIND_VERSION} "; then
  echo "kind ${KIND_VERSION} already installed"
else
  url="https://kind.sigs.k8s.io/dl/${KIND_VERSION}/kind-${os}-${arch}"
  echo "downloading $url"
  curl -fsSL -o "$tmp/kind" "$url"
  verify "$tmp/kind" "$(curl -fsSL "${url}.sha256sum" | awk '{print $1}')"
  install -m 0755 "$tmp/kind" "$BIN/kind"
fi

if [[ -x "$BIN/helm" ]] && "$BIN/helm" version --short | grep -q "^${HELM_VERSION}+"; then
  echo "helm ${HELM_VERSION} already installed"
else
  tarball="helm-${HELM_VERSION}-${os}-${arch}.tar.gz"
  echo "downloading https://get.helm.sh/${tarball}"
  curl -fsSL -o "$tmp/$tarball" "https://get.helm.sh/${tarball}"
  verify "$tmp/$tarball" "$(curl -fsSL "https://get.helm.sh/${tarball}.sha256sum" | awk '{print $1}')"
  tar -xzf "$tmp/$tarball" -C "$tmp"
  install -m 0755 "$tmp/${os}-${arch}/helm" "$BIN/helm"
fi

"$BIN/kind" version
"$BIN/helm" version --short
