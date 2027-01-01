# Experiment 3: resource consumption and autoscaling (RQ3)

Plan: [E3](../../docs/plan.md#e3-resource-consumption-and-autoscaling-rq3). KPIs: K5, K6, K7. This needs `make up-full`.

**Modes:** `none`, `otel-sync`, `otel-batch` and `uds`.

**Workload:** a sustained, stepped, open arrival-rate load, by default 10, 25, 50, 75 and 100 req/s. With an open model, slower requests raise concurrency instead of lowering the rate. Knative uses a reduced per-pod concurrency target (PF10). Workload and autoscaling settings are identical for every mode (R6).

```bash
python3 experiments/exp3-resources/run_e3.py
python3 experiments/exp3-resources/run_e3.py --rates 5,10,20 --step-duration 1m --runs 1
```

**Measure, in Prometheus and Grafana:**

| Metric | Query starting point | KPI |
|---|---|---|
| Sidecar memory | `container_memory_rss{namespace="functions", container="sidecar"}` | K5 |
| Sidecar CPU | `rate(container_cpu_usage_seconds_total{namespace="functions", container="sidecar"}[1m])` | K5 |
| Function container CPU and memory | Same queries with `container="function"` | K6, K7 |
| Observed request concurrency | `kn_revision_concurrency_stable{k8s_namespace_name="functions"}` | K6 |
| Desired and allocated replicas | `kn_revision_pods_desired` and `kn_revision_pods_count`, same labels | K6 |
| Active memory of all function pods | `sum(container_memory_working_set_bytes{namespace="functions", container=~"function\|sidecar"})` | K7 |

The Grafana dashboard **Serverless tracing** shows all of these. The Knative metric names are the ones Knative 1.24 defines (`kn.revision.concurrency.stable`, `kn.revision.pods.desired` and `kn.revision.pods.count`), with dots replaced by underscores.

**Calculate:**

- **K5:** sidecar RSS under load, with a target of less than 40 MB, and its CPU use.
- **K6:** compare concurrency, replicas, and total cluster CPU and memory across modes. Report the sidecar's share of pod memory separately (R2).
- **K7:** integrate the active memory of all running function pods (function plus sidecar) over the measurement window in GB·s, divide by completed requests, and multiply by 100,000. `none` is the lower bound. The plan leaves out the queue-proxy, but every replica `uds` avoids also saves one, so without it `uds` looks slightly worse than it is. Report the queue-proxy's share next to K7. The dashboard shows it as a separate line.

**Evaluate:** whether synchronous tracing increases execution time, concurrency and replicas, and whether the latency gains of `uds` justify the sidecar's cost.

**Choices:**

- **Cold starts:** `min-scale` is 1 for every mode, and 2 minutes at the lowest rate are discarded before each run (R6).
- **Window:** K7 covers the whole run, including the short ramps. K6's table uses only the time at a constant rate, without the first 60 s of each step: Knative averages concurrency over 60 s, so until then it still shows the previous rate.
- **Rates:** 10, 25, 50, 75, 100 and 150 req/s. In trials, `otel-sync` needed more pods only from 150 req/s. At 200 req/s, `order-writer` can't keep up in any mode ([decision 0007](../../docs/decisions/0007-experiment-settings.md)).
- **Units:** 1 GB is 10⁹ bytes and 1 MB is 10⁶ bytes.
- **`order-writer`:** Kafka delivers to it one message at a time, because the topic has one partition. Its concurrency can't rise above about 1, so the replica effect shows mainly in `order-api`. If it can't keep up, orders wait in Kafka. The result records how long it needs to catch up after the load. In the final runs, it fell behind at 150 req/s in every mode, most with `otel-sync`. K7 ends with the load, so it leaves out the memory used while catching up.
- **Jaeger:** its peak memory is reported, because it restarts and loses its traces at 1 GiB.
- **K5:** the highest RSS that any single sidecar reached in a run.
- The runner queries Prometheus through the Kubernetes API, so no port-forward is needed. It stops if a metric is missing.
- **Cap on pods:** at most 5 per function, the same for every mode. A run gets a warning if Knative wanted more pods than that, because the cap then hid replicas that K6 and K7 look for. If that happens, rerun every mode with a higher `--max-scale`.
- **Lost spans:** after each run in a traced mode, 300 random orders are checked in Jaeger (`--trace-sample`).
