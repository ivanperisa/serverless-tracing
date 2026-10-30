# Experiment 3: resource consumption and pod footprint (RQ3)

**Compare:** `none`, `otel-sync`, `otel-batch` and `uds`. This needs `make up-full`.

**Workload:** stepped load from 10 to 100 concurrent requests.

```bash
k6 run experiments/exp3-resources/stepped.js
```

**Measure, in Prometheus and Grafana:**

| Metric | Query starting point |
|---|---|
| Sidecar memory | `container_memory_rss{namespace="functions", container="sidecar"}` |
| Sidecar CPU | `rate(container_cpu_usage_seconds_total{namespace="functions", container="sidecar"}[1m])` |
| Replicas | `kube_deployment_status_replicas{namespace="functions"}` |

**Still to decide:**

- How to calculate cost per 100k invocations in GB·s from these metrics
- Whether requests or actual usage should count towards cost
