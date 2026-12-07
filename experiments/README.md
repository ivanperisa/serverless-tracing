# Experiments

Each experiment evaluates one research question. The experiments use the order-processing application deployed on the local Kubernetes cluster.

The protocols below describe the workloads, configurations and measurements specified in the proposal. The k6 scripts are starting points and may contain implementation-specific adjustments.

| Experiment | Research question | Configurations | Main KPIs |
|---|---|---|---|
| [E1: latency](exp1-latency/) | RQ1 – Latency | `none`, `otel-sync`, `uds` | In-function overhead below 3 ms; at least 10% lower response latency on sub-50 ms workloads |
| [E2: scale-to-zero](exp2-scale-zero/) | RQ2 – Trace Completeness | `otel-sync`, `uds` | At least 95% of expected spans captured during graceful scale-to-zero |
| [E3: resources](exp3-resources/) | RQ3 – Resource Trade-off | `none`, `otel-sync`, `uds` | Sidecar RSS below 40 MB; resource consumption and cost compared with the untraced baseline |

## Running an experiment

Deploy the required configuration and run the corresponding k6 script. For example:

```bash
make deploy MODE=uds
k6 run --summary-export experiments/results/exp1-uds-run1.json experiments/exp1-latency/load.js
```

Create `experiments/results/` before running experiments. It is ignored by git, so copy the results used in the report to shared storage.

Use this file naming format:

```text
<experiment>-<mode>-run<number>.json
```

For every final run, record the commit, machine, Docker memory limit and date.

## Experiment overview

### E1 – In-Function Overhead and End-to-End Latency

Compare three configurations:

- `none`: functions without distributed tracing (baseline)
- `otel-sync`: synchronous OpenTelemetry HTTP export to Jaeger
- `uds`: local Unix domain socket communication with the helper sidecar

Use k6 to send constant-rate HTTP POST requests to `order-api` at 10–50 requests per second for 5 minutes.

Measure:
- Function execution duration using internal timers
- End-to-end response latency (p50, p90 and p95) using k6

Evaluate the in-function overhead and response latency reduction relative to synchronous tracing and the untraced baseline.

### E2 – Trace Completeness During Scale-to-Zero

Compare synchronous in-function export with the signal-handling Go sidecar.

Inject a brief burst of requests using k6, stop all traffic and allow Knative Serving to scale the pods down to zero replicas.

Measure:
- Successful HTTP requests reported by k6
- Complete, unbroken traces stored in Jaeger

Calculate the trace delivery rate and data loss percentage.

### E3 – Resource Consumption and Pod Footprint

Use a sustained, stepped workload ranging from 10 to 100 concurrent requests.

Measure using Prometheus and Grafana:
- Go sidecar memory footprint (RSS)
- Go sidecar CPU utilization
- Knative pod replica counts over time

Compare resource consumption across configurations to evaluate whether the latency improvements justify the additional sidecar footprint.

## Main project targets

- UDS in-function execution overhead below 3 ms
- Sidecar memory usage below 40 MB RSS
- At least 95% trace completeness during graceful scale-to-zero
- At least 10% lower end-to-end response latency on sub-50 ms workloads
- Baseline request throughput maintained
- Total execution cost inflation limited to 5% compared with the untraced baseline
