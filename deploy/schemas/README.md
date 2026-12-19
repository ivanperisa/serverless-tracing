# Custom resource schemas

JSON schemas of the custom resources in `deploy/`: Knative Service and KafkaSource, Prometheus Operator ServiceMonitor and PodMonitor, and Strimzi Kafka, KafkaNodePool and KafkaTopic. `scripts/validate-manifests.sh` checks the manifests against them in `make lint` and CI (plan PF6).

They come from the versions pinned in `deploy/versions.env`, and they reject fields the resource doesn't define, so that typos are caught. Don't edit them by hand. After changing a version, start a cluster with `make up-full` and run `scripts/update-crd-schemas.sh`.
