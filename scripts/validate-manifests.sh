#!/usr/bin/env bash
# Checks every manifest in deploy/ against the Kubernetes schemas and, for
# custom resources, the schemas in deploy/schemas/ (plan PF6). The four tracing
# modes are checked as rendered by Kustomize. Needs kubeconform and network
# access for the core Kubernetes schemas.
set -euo pipefail

root="$(cd "$(dirname "$0")/.." && pwd)"
cd "$root"
# shellcheck source=../deploy/versions.env
source deploy/versions.env

render() {
  for mode in none otel-sync otel-batch uds; do
    echo "---"
    kubectl kustomize "deploy/functions/overlays/$mode"
  done
  echo "---"
  kubectl kustomize deploy/platform/monitoring
  for file in deploy/functions/eventing/*.yaml deploy/platform/jaeger/jaeger.yaml \
    deploy/platform/kafka/kafka.yaml deploy/platform/postgres/postgres.yaml; do
    echo "---"
    cat "$file"
  done
}

# -strict rejects fields that the schema doesn't define, which catches typos.
render | kubeconform -strict -summary \
  -kubernetes-version "${KIND_NODE_KUBERNETES_VERSION#v}" \
  -schema-location default \
  -schema-location 'deploy/schemas/{{.Group}}/{{.ResourceKind}}_{{.ResourceAPIVersion}}.json'
