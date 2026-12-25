# Experiment 2: trace completeness during scale-to-zero (RQ2)

Plan: [E2](../../docs/plan.md#e2-trace-completeness-during-scale-to-zero-rq2). KPI: K2, and the second part of K3.

**Modes:** `otel-sync`, `otel-batch` and `uds`. `otel-batch` is the most relevant comparison, because it holds spans in memory inside the function.

**Workload:** two cases, each repeated across several runs.

1. **Normal scale-down:** a short burst of requests creates pods, then no traffic until Knative scales them to zero.
2. **Stop with spans pending:** once every order is in PostgreSQL, the runner deletes all function pods. `otel-batch` gets an export delay of 300 s, so its spans are still in memory. Without this case, `otel-batch` may have exported everything long before its pod stops (risk R3).

```bash
python3 experiments/exp2-scale-zero/run_e2.py --requests 200 --runs 3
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

**Choices:**

- **Expected spans:** four per order, the same list that `make smoke` checks (`scripts/smoke.py`).
- **Cold starts:** every run starts from zero pods, because that is what happens after a real scale-down. Spans lost while a pod starts (R1) count as lost. The result lists each incomplete order with its time and its missing spans, which helps to tell them apart from spans lost at shutdown.
- **Query margin:** 30 s after the last order is in PostgreSQL **and** the pods that held its spans are gone. Nothing can still export by then, so the margin only covers Jaeger itself.
- **Proof that spans were pending:** in the second case, the runner also counts the spans in Jaeger just before it stops the pods. It warns if nothing was pending.
- **Logs:** the containers' logs are saved until they stop, for the sidecar's counts (SC6) and for export errors.

**Before the results count:**

- The sidecar doesn't flush on SIGTERM yet (SC5).
- The sidecar's flush interval can't be changed yet (SC8). When it can, give it the same delay as `otel-batch`: `--uds-pending-env NAME=VALUE`.
- `otel-batch` flushes on SIGTERM in our containers, so it may lose nothing in either case. See [R3](../../docs/risks.md#r3-baseline-exporters-lose-less-than-expected).
