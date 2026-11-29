#!/usr/bin/env bash
# Installs the project's tools on Ubuntu or Debian, including inside WSL2.
# Docker is not installed here: see the setup section of the README.
set -euo pipefail

root="$(cd "$(dirname "$0")/.." && pwd)"
# The versions are pinned in one place (plan PF7).
# shellcheck source=../deploy/versions.env
source "$root/deploy/versions.env"

case "$(uname -m)" in
  x86_64) arch=amd64 ;;
  aarch64 | arm64) arch=arm64 ;;
  *)
    echo "Unsupported architecture: $(uname -m)" >&2
    exit 1
    ;;
esac

sudo=""
if [ "$(id -u)" -ne 0 ]; then
  sudo=sudo
fi

work="$(mktemp -d)"
trap 'rm -rf "$work"' EXIT

$sudo apt-get update -qq
$sudo apt-get install -y -qq build-essential ca-certificates curl python3 python3-venv

# Ubuntu 24.04 ships an older Python, so take the pinned one from the deadsnakes PPA.
if ! apt-cache show "python$PYTHON_VERSION" >/dev/null 2>&1; then
  echo "Adding the deadsnakes PPA for Python $PYTHON_VERSION"
  $sudo apt-get install -y -qq software-properties-common
  $sudo add-apt-repository -y ppa:deadsnakes/ppa
  $sudo apt-get update -qq
fi
$sudo apt-get install -y -qq "python$PYTHON_VERSION" "python$PYTHON_VERSION-venv"

echo "Installing Go $GO_RELEASE"
curl -fsSL "https://go.dev/dl/go$GO_RELEASE.linux-$arch.tar.gz" -o "$work/go.tar.gz"
$sudo rm -rf /usr/local/go
$sudo tar -xzf "$work/go.tar.gz" -C /usr/local
$sudo ln -sf /usr/local/go/bin/go /usr/local/go/bin/gofmt /usr/local/bin/

echo "Installing kind $KIND_VERSION"
curl -fsSL "https://kind.sigs.k8s.io/dl/$KIND_VERSION/kind-linux-$arch" -o "$work/kind"
$sudo install -m 0755 "$work/kind" /usr/local/bin/kind

echo "Installing kubectl $KUBECTL_VERSION"
curl -fsSL "https://dl.k8s.io/release/$KUBECTL_VERSION/bin/linux/$arch/kubectl" -o "$work/kubectl"
$sudo install -m 0755 "$work/kubectl" /usr/local/bin/kubectl

echo "Installing helm $HELM_VERSION"
curl -fsSL "https://get.helm.sh/helm-$HELM_VERSION-linux-$arch.tar.gz" -o "$work/helm.tar.gz"
tar -xzf "$work/helm.tar.gz" -C "$work"
$sudo install -m 0755 "$work/linux-$arch/helm" /usr/local/bin/helm

echo "Installing k6 $K6_VERSION"
curl -fsSL "https://github.com/grafana/k6/releases/download/$K6_VERSION/k6-$K6_VERSION-linux-$arch.tar.gz" \
  -o "$work/k6.tar.gz"
tar -xzf "$work/k6.tar.gz" -C "$work"
$sudo install -m 0755 "$work/k6-$K6_VERSION-linux-$arch/k6" /usr/local/bin/k6

echo "Installing kubeconform $KUBECONFORM_VERSION"
curl -fsSL "https://github.com/yannh/kubeconform/releases/download/$KUBECONFORM_VERSION/kubeconform-linux-$arch.tar.gz" \
  -o "$work/kubeconform.tar.gz"
tar -xzf "$work/kubeconform.tar.gz" -C "$work"
$sudo install -m 0755 "$work/kubeconform" /usr/local/bin/kubeconform

echo "All tools installed"
