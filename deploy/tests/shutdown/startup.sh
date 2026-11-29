#!/usr/bin/env bash
# Start-up test for risk R1. See README.md in this directory.
# Measures cold starts of the probe: how long the first request takes, and
# whether it reached the function before or after the sidecar was listening.
#   WAIT_FOR_SOCKET=<seconds>  The function opens its port only once the socket
#                              exists, for at most this long (default 0: off)
#   RUNS=<n>                   Number of cold starts (default 3)
set -euo pipefail

here="$(cd "$(dirname "$0")" && pwd)"
wait="${WAIT_FOR_SOCKET:-0}"
runs="${RUNS:-3}"
ns=shutdown-test
host="shutdown-probe.$ns.knative.test"

docker build -q -t dev.local/shutdown-probe:dev "$here" >/dev/null
kind load docker-image --name sltrace dev.local/shutdown-probe:dev >/dev/null 2>&1

# The probe service, with a 6 s autoscaling window so that it scales to zero
# quickly between runs, and the wait setting for the function.
manifest="$(sed \
  -e 's|^        autoscaling.knative.dev/max-scale: "1"|&\n        autoscaling.knative.dev/window: "6s"|' \
  -e "s|^            - name: SEND_AFTER_TERM|            - name: WAIT_FOR_SOCKET\n              value: \"$wait\"\n&|" \
  "$here/service.yaml")"

kubectl delete namespace "$ns" --ignore-not-found --wait=true >/dev/null
kubectl apply -f - <<<"$manifest" >/dev/null 2>&1
kubectl wait ksvc shutdown-probe -n "$ns" --for=condition=Ready --timeout=180s >/dev/null

echo "WAIT_FOR_SOCKET=$wait"
for run in $(seq 1 "$runs"); do
  until [ -z "$(kubectl get pods -n "$ns" --no-headers 2>/dev/null)" ]; do sleep 3; done
  total="$(curl -s -o /dev/null -w '%{time_total}' -H "Host: $host" "http://localhost:8080/slow?seconds=0")"
  pod="$(kubectl get pods -n "$ns" -o name | head -1)"
  sleep 2
  python3 - "$run" "$total" \
    <(kubectl logs -n "$ns" "$pod" -c function) <(kubectl logs -n "$ns" "$pod" -c sidecar) <<'EOF'
import json
import sys

run, total, function_log, sidecar_log = sys.argv[1:5]


def events(path):
    return [json.loads(line) for line in open(path) if line.startswith("{")]


listening = next(e["t"] for e in events(sidecar_log) if e["event"] == "listening")
request = next(e["t"] for e in events(function_log) if e["event"] == "request_start")
margin = (request - listening) / 1e6
order = "after" if margin >= 0 else "BEFORE"
print(
    f"  run {run}: cold-start request {float(total):.2f} s, "
    f"reached the function {abs(margin):.0f} ms {order} the sidecar was listening"
)
EOF
done

kubectl delete namespace "$ns" --wait=false >/dev/null
