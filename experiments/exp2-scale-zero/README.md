# Experiment 2: trace completeness during scale-to-zero (RQ2)

Plan: [E2](../../docs/plan.md#e2-trace-completeness-during-scale-to-zero-rq2). KPI: K2, and the second part of K3.

**Modes:** `otel-sync`, `otel-batch` and `uds`. `otel-batch` is the most relevant comparison, because it holds spans in memory inside the function.

**Workload:** two cases, each repeated across several runs.

1. **Normal scale-down:** a short burst of requests creates pods, then no traffic until Knative scales them to zero.
2. **Stop with spans pending:** for every traced mode, stop pods while spans are still in a buffer, for example by configuring a longer batch flush delay. Without this case, `otel-batch` may have exported everything long before its pod stops (risk R3).

```bash
k6 run experiments/exp2-scale-zero/burst.js
```

**Measure:**

- Successful requests, from k6. This gives the number of expected traces.
- Expected spans: successful requests times the spans expected per order.
- Spans that arrived, and requests with a complete trace, from Jaeger's query API.
- Whether the function flushes the OpenTelemetry SDK on SIGTERM (R3).
- Dropped span counts from the client and sidecar (CL5, SC6), to explain any loss.

**Definitions:**

- **Complete trace:** every span expected for one order, from both functions, has arrived in Jaeger.
- **Query timing:** query Jaeger only after every order has reached PostgreSQL and a fixed margin has passed. Count each expected span once (R7).

**Calculate:** the span delivery rate (spans that arrived ÷ expected spans) and request-level completeness (complete traces ÷ successful requests). K2's target is at least 95 % of expected spans.

**Note:** the sidecar skeleton doesn't flush on SIGTERM yet (SC5), so results mean nothing until the sidecar workstream builds that.

**Still to decide:** the expected spans per order, the scale-down settings and the margin before querying. See the [experiments README](../README.md#still-to-decide). The script can tag each request with a known trace ID, then look each one up through Jaeger's `/api/traces/<id>`.
