#!/usr/bin/env bash
# Shutdown-order test for risk R1. See README.md in this directory.
#   SCENARIO=in-flight      Delete the pod while a slow request is in flight (default)
#   SCENARIO=scale-to-zero  Send one request, then wait for Knative to scale to zero
# SLOW_SECONDS sets how long the in-flight request takes (default 15).
set -euo pipefail

here="$(cd "$(dirname "$0")" && pwd)"
scenario="${SCENARIO:-in-flight}"
slow="${SLOW_SECONDS:-15}"
ns=shutdown-test
host="shutdown-probe.$ns.knative.test"
gateway=http://localhost:8080
out="$here/results/$(date +%Y%m%d-%H%M%S)-$scenario"

case "$scenario" in
  in-flight | scale-to-zero) ;;
  *)
    echo "SCENARIO must be in-flight or scale-to-zero" >&2
    exit 2
    ;;
esac

step() { printf '\n==> %s\n' "$1"; }

step "Building the probe image"
docker build -q -t dev.local/shutdown-probe:dev "$here" >/dev/null
kind load docker-image --name sltrace dev.local/shutdown-probe:dev

step "Deploying the probe in a fresh namespace"
kubectl delete namespace "$ns" --ignore-not-found --wait=true
kubectl apply -f "$here/service.yaml"
kubectl wait ksvc shutdown-probe -n "$ns" --for=condition=Ready --timeout=180s

# The service may have scaled to zero since it became ready, so wake it up.
deadline=$((SECONDS + 120))
until curl -sf -o /dev/null -H "Host: $host" "$gateway/"; do
  [ "$SECONDS" -lt "$deadline" ] || { echo "The probe did not answer" >&2; exit 1; }
  sleep 1
done
pod="$(kubectl get pods -n "$ns" -l serving.knative.dev/service=shutdown-probe \
  --field-selector=status.phase=Running -o jsonpath='{.items[0].metadata.name}')"
kubectl wait pod "$pod" -n "$ns" --for=condition=Ready --timeout=60s
echo "Watching $pod"

mkdir -p "$out"
kubectl get pod "$pod" -n "$ns" -o json >"$out/pod.json"
followers=()
for container in function sidecar queue-proxy; do
  kubectl logs -f "$pod" -n "$ns" -c "$container" >"$out/$container.log" 2>&1 &
  followers+=("$!")
done
sleep 2

if [ "$scenario" = in-flight ]; then
  step "Deleting the pod with a ${slow} s request in flight"
  curl -s -o /dev/null -w '%{http_code} %{time_total}s\n' -H "Host: $host" \
    "$gateway/slow?seconds=$slow" >"$out/request.txt" &
  request=$!
  sleep 2
  date +%s%N >"$out/t0"
  kubectl delete pod "$pod" -n "$ns" --wait=false
  wait "$request" || true
else
  step "Sending one request, then waiting for Knative to scale to zero (about 90 s)"
  curl -s -o /dev/null -w '%{http_code} %{time_total}s\n' -H "Host: $host" \
    "$gateway/slow?seconds=1" >"$out/request.txt"
  date +%s%N >"$out/t0"
fi

kubectl wait --for=delete "pod/$pod" -n "$ns" --timeout=600s
wait "${followers[@]}" || true

step "Result ($out)"
python3 "$here/analyze.py" "$out" | tee "$out/summary.txt"

kubectl delete namespace "$ns" --wait=false >/dev/null
