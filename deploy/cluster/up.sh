#!/usr/bin/env bash
# Creates the kind cluster and installs the platform. Safe to run again.
#   up.sh core  Knative Serving and Jaeger: for client and sidecar work
#   up.sh kafka core plus Eventing, Kafka and PostgreSQL: the whole pipeline, enough for `make smoke`
#   up.sh full  kafka plus Prometheus and Grafana
set -euo pipefail

profile="${1:-core}"
root="$(cd "$(dirname "$0")/../.." && pwd)"
# shellcheck source=../versions.env
source "$root/deploy/versions.env"
kn_serving="https://github.com/knative/serving/releases/download/$KNATIVE_VERSION"
kn_kourier="https://github.com/knative-extensions/net-kourier/releases/download/$KNATIVE_VERSION"
kn_eventing="https://github.com/knative/eventing/releases/download/$KNATIVE_VERSION"
kn_kafka="https://github.com/knative-extensions/eventing-kafka-broker/releases/download/$KNATIVE_VERSION"

step() { printf '\n==> %s\n' "$1"; }

wait_deployments() {
  kubectl wait deployment --all -n "$1" --for=condition=Available --timeout=300s
}

install_cluster() {
  step "Creating kind cluster"
  if kind get clusters | grep -qx sltrace; then
    echo "Cluster already exists"
    "$root/scripts/check-context.sh"
  else
    kind create cluster --config "$root/deploy/cluster/kind-config.yaml" \
      --image "kindest/node:$KIND_NODE_KUBERNETES_VERSION"
  fi
}

install_serving() {
  step "Installing Knative Serving and Kourier ($KNATIVE_VERSION)"
  kubectl apply -f "$kn_serving/serving-crds.yaml"
  kubectl wait crd --for=condition=Established --timeout=60s services.serving.knative.dev
  kubectl apply -f "$kn_serving/serving-core.yaml"
  kubectl apply -f "$kn_kourier/kourier.yaml"
  wait_deployments knative-serving
  wait_deployments kourier-system

  kubectl patch configmap config-network -n knative-serving --type merge \
    -p '{"data":{"ingress-class":"kourier.ingress.networking.knative.dev"}}'
  kubectl patch configmap config-domain -n knative-serving --type merge \
    -p '{"data":{"knative.test":""}}'
  # The sidecar shares its socket with the function through an emptyDir volume.
  kubectl patch configmap config-features -n knative-serving --type merge \
    -p '{"data":{"multi-container":"enabled","kubernetes.podspec-volumes-emptydir":"enabled"}}'
  # Knative's metrics export is off by default. The autoscaler's concurrency and
  # replica metrics feed Experiment 3 (plan PF9). Set in every profile, so the
  # control plane does the same work whichever profile the functions run on.
  kubectl patch configmap config-observability -n knative-serving --type merge \
    -p '{"data":{"metrics-protocol":"prometheus"}}'
  # Knative reads the metrics settings only at startup, so restart it to apply them.
  kubectl rollout restart deployment -n knative-serving
  kubectl rollout status deployment -n knative-serving --timeout=300s
  # Matches the port mapping in kind-config.yaml.
  kubectl patch service kourier -n kourier-system --type merge -p '{
    "spec": {"type": "NodePort", "ports": [
      {"name": "http2", "port": 80, "protocol": "TCP", "targetPort": 8080, "nodePort": 31080}
    ]}}'
}

install_jaeger() {
  step "Installing Jaeger ($JAEGER_VERSION)"
  sed "s/JAEGER_VERSION/$JAEGER_VERSION/" "$root/deploy/platform/jaeger/jaeger.yaml" \
    | kubectl apply -f -
  wait_deployments observability
}

install_eventing() {
  step "Installing Knative Eventing and KafkaSource ($KNATIVE_VERSION)"
  kubectl apply -f "$kn_eventing/eventing-crds.yaml"
  kubectl apply -f "$kn_eventing/eventing-core.yaml"
  kubectl apply -f "$kn_kafka/eventing-kafka-controller.yaml"
  kubectl apply -f "$kn_kafka/eventing-kafka-source.yaml"
  wait_deployments knative-eventing
}

install_kafka() {
  step "Installing Strimzi and Kafka ($STRIMZI_VERSION)"
  kubectl create namespace kafka --dry-run=client -o yaml | kubectl apply -f -
  helm upgrade --install strimzi oci://quay.io/strimzi-helm/strimzi-kafka-operator \
    --version "$STRIMZI_VERSION" --namespace kafka --wait --timeout 5m
  kubectl apply -f "$root/deploy/platform/kafka/kafka.yaml"
  kubectl wait kafka/tracing -n kafka --for=condition=Ready --timeout=600s
}

install_postgres() {
  step "Installing PostgreSQL"
  kubectl apply -f "$root/deploy/platform/postgres/postgres.yaml"
  wait_deployments data
}

install_monitoring() {
  step "Installing Prometheus and Grafana ($PROMETHEUS_STACK_VERSION)"
  helm upgrade --install monitoring \
    oci://ghcr.io/prometheus-community/charts/kube-prometheus-stack \
    --version "$PROMETHEUS_STACK_VERSION" --namespace monitoring --create-namespace \
    --values "$root/deploy/platform/monitoring/values.yaml" --wait --timeout 10m
  # Knative ServiceMonitors and the Grafana dashboard. They need the CRDs above.
  kubectl apply -k "$root/deploy/platform/monitoring"
}

case "$profile" in
  core)
    install_cluster
    install_serving
    install_jaeger
    ;;
  kafka)
    install_cluster
    install_serving
    install_jaeger
    install_eventing
    install_kafka
    install_postgres
    ;;
  full)
    install_cluster
    install_serving
    install_jaeger
    install_eventing
    install_kafka
    install_postgres
    install_monitoring
    ;;
  *)
    echo "usage: $0 [core|kafka|full]" >&2
    exit 2
    ;;
esac

step "Cluster ready ($profile profile)"
echo "Jaeger UI: http://localhost:16686"
if [ "$profile" = full ]; then
  echo "Grafana:   http://localhost:3000 (admin / admin)"
fi
