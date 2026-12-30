#!/usr/bin/env bash
# Stops unless kubectl points to the project's kind cluster, so that nothing is
# deployed to another cluster by accident.
set -euo pipefail

expected=kind-sltrace
context="$(kubectl config current-context 2>/dev/null || true)"
if [ "$context" != "$expected" ]; then
  echo "kubectl points to '${context:-no cluster}', not to $expected."
  echo "Switch with: kubectl config use-context $expected"
  echo "If that context doesn't exist: kind export kubeconfig --name sltrace"
  exit 1
fi >&2
