# Experiment 2: trace completeness during scale-to-zero (RQ2)

**Compare:** in-function export (`otel-sync`, `otel-batch`) and `uds`.

**Workload:** a short burst of requests that creates pods, then no traffic until Knative scales to zero.

```bash
k6 run experiments/exp2-scale-zero/burst.js
```

**Measure:** successful requests from k6 against complete traces in Jaeger, which gives the delivery rate and data loss percentage.

**Note:** the sidecar stub doesn't flush on SIGTERM, so results mean nothing until the sidecar owner builds that.

**Still to decide:**

- What counts as a complete trace
- How to count traces: the script can tag each request with a known trace ID, then look each one up through Jaeger's `/api/traces/<id>`
- Knative scale-down settings, so runs don't take too long
