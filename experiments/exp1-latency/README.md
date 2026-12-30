# Experiment 1: in-function overhead and HTTP response latency (RQ1)

Plan: [E1](../../docs/plan.md#e1-in-function-overhead-and-http-response-latency-rq1). KPIs: K1, K3, K4.

**Modes:** `none`, `otel-sync`, `otel-batch` and `uds`.

**Workload:** constant-rate `POST /orders` to `order-api`, 10–50 req/s, for 5 minutes. Discard a warm-up period, and repeat each mode several times so that the variation between runs can be reported.

```bash
python3 experiments/exp1-latency/run_e1.py --rates 10,30,50 --runs 4
```

**Measure:**

| Metric | Source | Used for |
|---|---|---|
| UDS send time | Client benchmark (CL7), which the runner starts once in the functions' image before any load | K1 |
| Execution duration of `order-api` and `order-writer` | Internal timers in the functions (PL6), read from each pod before, during and after the run | K1, K4 |
| HTTP response latency at p50, p90 and p95 | k6 | K3 |
| Throughput and error rate | k6 | Shows the gains don't come at the cost of request processing |

**Calculate:**

- **K1:** in-function tracing overhead of `uds` per request, across all spans and including JSON encoding. The target is under 3 ms.
- **K3:** the reduction in `order-api` response latency of `uds` compared with `otel-sync`, valid only if `none` responds in under 50 ms. The target is at least 10 %. Against `otel-batch`, the target is comparable latency.
- **K4:** overhead is a mode's execution duration minus that of `none`. The target is that `uds` removes at least 50 % of `otel-sync`'s overhead.

**Choices:**

- **Cold starts:** `min-scale` is 1 for every mode, and a 1-minute warm-up is discarded before each run.
- **Repetitions:** 4, with the modes in rotating order.
- **K1:** the result is the sum of both functions' overhead, which is stricter than one function alone. In the trial, the Kafka publish varied by 0.4 ms between modes, more than the overhead of `uds`. The analysis therefore also shows K1 without `order-api`'s Kafka publish. The client benchmark (`client/bench/send_path.py`, CL7) gives the send time itself, and is the most precise number for K1.
- **Timers:** the runner reads them directly from the pods, so E1 runs without Prometheus on the same laptop. They give exact means, not percentiles. A warning appears if they cover less than 99 % of the orders, or clearly more calls than orders, which would mean that they include the warm-up.
- **`order-writer`:** the result records how long it needs to store the last orders after the load ends (`drain_seconds`).
- **Lost spans:** after each run in a traced mode, 300 random orders are checked in Jaeger (`--trace-sample`).
