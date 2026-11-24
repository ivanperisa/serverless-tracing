#!/usr/bin/env bash
# Checks that the tools `make up` needs are installed and that Docker can run a
# kind cluster. Versions that differ from deploy/versions.env are a warning,
# because final experiment runs must use the pinned versions (plan PF7).
set -euo pipefail

root="$(cd "$(dirname "$0")/.." && pwd)"
# shellcheck source=../deploy/versions.env
source "$root/deploy/versions.env"

for tool in docker kind kubectl helm k6 kubeconform go python3; do
  command -v "$tool" >/dev/null || { echo "Missing: $tool"; exit 1; }
done
docker info >/dev/null 2>&1 || { echo "Docker is not running"; exit 1; }

# With Docker Engine on Linux, kind's nodes share the host kernel. The default
# inotify limits on Ubuntu are too low, and kube-proxy then crashes with "too
# many open files". Docker Desktop runs its own VM, so its host limits don't apply.
# https://kind.sigs.k8s.io/docs/user/known-issues/#pod-errors-due-to-too-many-open-files
if [ "$(uname -s)" = Linux ] && [ "$(docker info --format '{{.OperatingSystem}}')" != "Docker Desktop" ]; then
  watches="$(cat /proc/sys/fs/inotify/max_user_watches)"
  instances="$(cat /proc/sys/fs/inotify/max_user_instances)"
  if [ "$watches" -lt 524288 ] || [ "$instances" -lt 512 ]; then
    echo "The inotify limits are too low for kind (watches $watches, instances $instances)."
    echo "Raise them until the next reboot with:"
    echo "  sudo sysctl fs.inotify.max_user_watches=524288 fs.inotify.max_user_instances=512"
    echo "See the Linux setup in README.md to make this permanent."
    exit 1
  fi
fi

warn_version() {
  if [ "$2" != "$3" ]; then
    echo "Warning: $1 is $2, but deploy/versions.env pins $3. Use the pinned version for final runs."
  fi
}
warn_version kind "$(kind version | awk '{print $2}')" "$KIND_VERSION"
warn_version kubectl "$(kubectl version --client -o json | python3 -c 'import json,sys; print(json.load(sys.stdin)["clientVersion"]["gitVersion"])')" "$KUBECTL_VERSION"
warn_version helm "$(helm version --short | cut -d+ -f1)" "$HELM_VERSION"
warn_version k6 "$(k6 version | awk 'NR==1 {print $2}')" "$K6_VERSION"
warn_version kubeconform "$(kubeconform -v)" "$KUBECONFORM_VERSION"
# make test runs the client tests with this Python. CI uses the pinned one.
warn_version python3 "$(python3 -c 'import sys; print(f"{sys.version_info[0]}.{sys.version_info[1]}")')" "$PYTHON_VERSION"

echo "All tools found"
