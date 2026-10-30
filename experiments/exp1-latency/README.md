# Experiment 1: in-function overhead and end-to-end latency (RQ1)

**Compare:** `none`, `otel-sync`, `otel-batch` (see [decision 0002](../../docs/decisions/0002-tracing-modes.md)) and `uds`.

**Workload:** constant-rate POST requests to `order-api`, 10–50 req/s, for 5 minutes.

```bash
RATE=50 k6 run experiments/exp1-latency/load.js
```

**Measure:** function duration from internal timers, and end-to-end p50, p90 and p95 from k6.

**Still to decide:**

- How the function reports its internal timer
- Warm-up period, and whether to set `min-scale`
- Number of repetitions per configuration
