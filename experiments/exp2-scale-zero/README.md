# Experiment 2: trace completeness during scale-to-zero (RQ2)

Plan: [E2](../../docs/plan.md#e2-trace-completeness-during-scale-to-zero-rq2). KPI: K2, and the second part of K3.

**Modes:** `otel-sync`, `otel-batch` and `uds`. `otel-batch` is the most relevant comparison, because it holds spans in memory inside the function.

**Workload:** three cases, each repeated across several runs.

1. **Normal scale-down:** a short burst of requests creates pods, then no traffic until Knative scales them to zero.
2. **Stop with spans pending:** once every order is in PostgreSQL, the runner deletes all function pods. `otel-batch` gets an export delay of 300 s, so its spans are still in memory. Without this case, `otel-batch` may have exported everything long before its pod stops (risk R3). The sidecar gets the same delay and batch size.
3. **Crash with spans pending:** like the second case, but first the runner kills every function process with SIGKILL, as a crash or an out-of-memory kill would. The sidecar keeps running. Once Kubernetes has restarted the functions, the pods are deleted. This case isn't in the proposal. [Decision 0005](../../docs/decisions/0005-e2-crash-case.md) explains why we added it.

```bash
python3 experiments/exp2-scale-zero/run_e2.py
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
- **Proof that spans were pending:** in the second and third cases, the runner also counts the spans in Jaeger just before it stops the pods. It warns if nothing was pending.
- **Logs:** the containers' logs are saved until they stop, for export errors and for the counts of the client and the sidecar (CL5, SC6), which the result includes. The client's `unavailable` count shows spans lost before the sidecar was listening. A killed function can't log its counts, so in the crash case the client's counts are only a lower bound.
- **Pods:** at most 5 per function (`--max-scale`), the same for every mode. Without a cap, a burst of 20 requests started 13 pods per function.

**Trial (28 December, 20 orders per run, sidecar from PR 1):** no span was lost in the first two cases, in any mode. The sidecar's flush on SIGTERM works: Jaeger had 0 of 80 spans before the pods stopped and 80 of 80 after. `otel-batch` also delivered everything, because the Python SDK flushes at exit (R3). That is why the crash case exists.
