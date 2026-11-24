# Experiment 3: resource consumption and autoscaling (RQ3)

Plan: [E3](../../docs/plan.md#e3-resource-consumption-and-autoscaling-rq3). KPIs: K5, K6, K7. This needs `make up-full`.

**Modes:** `none`, `otel-sync`, `otel-batch` and `uds`.

**Workload:** a sustained, stepped, open arrival-rate load, by default 10, 25, 50, 75 and 100 req/s. With an open model, slower requests raise concurrency instead of lowering the rate. Knative uses a reduced per-pod concurrency target (PF10). Workload and autoscaling settings are identical for every mode (R6).

```bash
k6 run experiments/exp3-resources/stepped.js
RATES=5,10,20 STEP_DURATION=1m k6 run experiments/exp3-resources/stepped.js
```

**Measure, in Prometheus and Grafana:**

| Metric | Query starting point | KPI |
|---|---|---|
| Sidecar memory | `container_memory_rss{namespace="functions", container="sidecar"}` | K5 |
| Sidecar CPU | `rate(container_cpu_usage_seconds_total{namespace="functions", container="sidecar"}[1m])` | K5 |
| Function container CPU and memory | Same queries with `container="function"` | K6, K7 |
| Observed request concurrency | Knative autoscaler metrics, not scraped yet (PF9) | K6 |
| Desired and actual replicas | Knative autoscaler metrics, and `kube_deployment_status_replicas{namespace="functions"}` | K6 |

**Calculate:**

- **K5:** sidecar RSS under load, with a target of less than 40 MB, and its CPU use.
- **K6:** compare concurrency, replicas, and total cluster CPU and memory across modes. Report the sidecar's share of pod memory separately (R2).
- **K7:** integrate the active memory of all running function pods (function plus sidecar) over the measurement window in GB·s, divide by completed requests, and multiply by 100,000. `none` is the lower bound.

**Evaluate:** whether synchronous tracing increases execution time, concurrency and replicas, and whether the latency gains of `uds` justify the sidecar's cost.
