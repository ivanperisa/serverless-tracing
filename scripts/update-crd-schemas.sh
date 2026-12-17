#!/usr/bin/env bash
# Exports the JSON schemas of the custom resources our manifests use from a
# running cluster (make up-full) into deploy/schemas/, for
# scripts/validate-manifests.sh. Run it again after changing a version in
# deploy/versions.env, and commit the result.
set -euo pipefail

root="$(cd "$(dirname "$0")/.." && pwd)"
out="$root/deploy/schemas"

# <CRD name> <version>, one for each custom resource kind in deploy/
crds=(
  "services.serving.knative.dev v1"
  "kafkasources.sources.knative.dev v1"
  "servicemonitors.monitoring.coreos.com v1"
  "podmonitors.monitoring.coreos.com v1"
  "kafkas.kafka.strimzi.io v1"
  "kafkanodepools.kafka.strimzi.io v1"
  "kafkatopics.kafka.strimzi.io v1"
)

for entry in "${crds[@]}"; do
  read -r crd version <<<"$entry"
  kubectl get crd "$crd" -o json | python3 -c '
import json, os, sys
crd = json.load(sys.stdin)
version, out = sys.argv[1], sys.argv[2]
group = crd["spec"]["group"]
kind = crd["spec"]["names"]["kind"].lower()
schema = next(v for v in crd["spec"]["versions"] if v["name"] == version)["schema"]["openAPIV3Schema"]


def forbid_unknown_fields(node):
    """Rejects fields an object does not define, unless the CRD allows any field
    there, so that kubeconform catches typos. openapi2jsonschema does the same."""
    if isinstance(node, dict):
        if (
            "properties" in node
            and "additionalProperties" not in node
            and not node.get("x-kubernetes-preserve-unknown-fields")
        ):
            node["additionalProperties"] = False
        for value in node.values():
            forbid_unknown_fields(value)
    elif isinstance(node, list):
        for value in node:
            forbid_unknown_fields(value)


forbid_unknown_fields(schema)
path = os.path.join(out, group, f"{kind}_{version}.json")
os.makedirs(os.path.dirname(path), exist_ok=True)
with open(path, "w") as f:
    json.dump(schema, f, indent=1, sort_keys=True)
    f.write("\n")
print(os.path.relpath(path))
' "$version" "$out"
done
