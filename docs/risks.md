# Risks: status and findings

The plan lists each risk with its impact, likelihood and mitigation, in [section 11](plan.md#11-risks-and-mitigations-r). This file records what we have learned about each one since. When a finding changes a decision, write a [decision record](decisions/README.md).

| Risk | Status | Owner |
|---|---|---|
| [R1: start and shutdown order](#r1-container-start-and-shutdown-order) | Answered, needs SC5. Start-up loss re-tested at integration | Platform, Sidecar, Client |
| [R2: sidecar overhead](#r2-sidecar-overhead-under-load) | Open | Sidecar, Client |
| [R3: baseline exporters](#r3-baseline-exporters-lose-less-than-expected) | Open | Client, Experiments |
| [R4: Kafka hiding overhead](#r4-kafka-hides-the-tracing-overhead) | Open | Pipeline |
| [R5: measurement noise](#r5-measurement-noise) | Open | Experiments |
| [R6: autoscaler defaults](#r6-autoscaler-defaults-hide-the-replica-effect) | Mitigated, provisional, see cold-start finding | Platform, Experiments |
| [R7: late spans](#r7-late-spans-counted-as-lost) | Open | Experiments |
| [R8: dependent workstreams](#r8-dependent-workstreams) | Tracking | All |

## R1: container start and shutdown order

**Test:** `make shutdown-test` runs a probe in place of the function and sidecar ([deploy/tests/shutdown/](../deploy/tests/shutdown/README.md)). It was run on 24 November 2026 on Linux (kind, Knative 1.24), in both scenarios: deleting the pod with a 15 s request in flight, and a real scale-to-zero.

**Findings:**

| | In-flight request, pod deleted | Scale-to-zero after one request |
|---|---|---|
| preStop hook | `GET /wait-for-drain` on port 8022, on both the function and the sidecar | Same |
| Grace period | 300 s | 300 s |
| SIGTERM to the function and to the sidecar | Both at +30.2 s, in the same millisecond | Both at +122.3 s, in the same millisecond |
| In-flight request | Finished at +13 s, **before** SIGTERM, with HTTP 200 | No request in flight |
| Spans sent after SIGTERM | 200 of 200 received, because the receiver kept reading | 200 of 200 received |
| Spans lost at start-up | 3: the function started 215 ms before the receiver was listening | 2 |

Times are relative to the trigger: the pod deletion, or the end of the last request.

**What this means:**

- The queue-proxy drains in-flight requests before either container gets SIGTERM. After the trigger, every container waits about 30 s in its preStop hook, so spans recorded inside a request are normally written before SIGTERM.
- The function and the sidecar get SIGTERM **at the same moment**, not one after the other. Anything the function writes after SIGTERM, such as a final flush, is received only if the sidecar keeps reading. So SC5 has to keep reading until the socket has been quiet for a while, not flush once and exit. The datagram socket stays usable as long as the sidecar holds it open.
- **At start-up, spans are lost** when the function starts before the sidecar listens. In the shutdown test that was 2–3 spans per pod. The start-up test (`make startup-test`) shows that on a cold start, the **first request** reaches the function 59–108 ms before the sidecar is listening, so its spans are lost after every scale-from-zero. **Caveat:** the probe stands in for both containers. The real function imports FastAPI and starts slower, and the Go sidecar starts faster, so the race may not happen with the real containers. Re-test at integration on 22 December.
- **Fixes tried:** native sidecars are rejected by Knative 1.24, and a readiness probe on the sidecar doesn't delay cold-start routing. Making the function wait for the socket before it opens its port does fix it, at no measurable cold-start cost. That is proposed in [decision 0004](decisions/0004-wait-for-sidecar-socket.md), which is on hold until the re-test.
- **For R3:** in-function exporters also get the 30 s drain before SIGTERM, which is plenty for `BatchSpanProcessor`'s default 5 s delay. After a normal scale-down, `otel-batch` will likely lose nothing, so E2's case with spans still pending matters.

## R2: sidecar overhead under load

**Next:** the client benchmark exists (CL7, `client/bench/send_path.py`). On an i7-13700H in WSL2 with Python 3.13, a span takes p50 17.5 µs, p99 94.8 µs and mean 22.3 µs, of which `json.dumps` is p50 5.1 µs, p99 13.7 µs and mean 6.0 µs. Three spans per request cost a mean of 0.067 ms and a p99 of 0.284 ms, well under K1's 3 ms, so JSON encoding doesn't need replacing with a binary format. E3 measures the sidecar's RSS against K5. The sidecar runs with a 64 MiB memory limit (`deploy/functions/overlays/uds/`).

## R3: baseline exporters lose less than expected

**Finding:** the queue-proxy drain from R1 also gives in-function exporters time to finish. How much `otel-batch` loses depends on whether the function flushes the OpenTelemetry SDK on SIGTERM.

**Next:** measure what the baselines really lose before claiming that the sidecar improves on them. E2 also stops pods while spans are pending.

## R4: Kafka hides the tracing overhead

**Next:** time the Kafka publish separately (PL4). If it dominates the response time, `order-api` publishes without waiting for the acknowledgement.

## R5: measurement noise

**Next:** choose the reference machine, with 16 GB of RAM or more. Decide whether E1 uses `min-scale: "1"` to avoid cold starts. If it does, set it in `deploy/functions/base/` so that every mode gets it.

## R6: autoscaler defaults hide the replica effect

**Done so far:** a provisional per-pod target of 1 is set in `deploy/functions/base/` for every mode ([decision 0003](decisions/0003-autoscaling-target.md)), and E3 uses an open arrival-rate load.

**Finding (24 November, `uds` mode, 30 req/s from zero):** the cold start made requests pile up, which put Knative into panic mode, and `order-api` jumped to 28 pods. p99 latency was 27.6 s and the maximum 28.3 s, while the median was 4.3 ms. Once the stable window passed, it went back to 1 pod, with an observed concurrency of about 0.12 per pod. With a target of 1, every run that starts from zero begins with a burst of pods that has nothing to do with tracing.

**Next:**

- E1 and E3 must start from warm pods, or discard the scale-up period. `min-scale` or a warm-up phase in k6 would do it, with the same setting for every mode (R5).
- Consider capping the burst with `autoscaling.knative.dev/max-scale`, or a higher panic threshold. On a laptop, 28 pods also costs memory.
- At integration, measure each mode's request duration on the cluster and check that the target makes the replica effect visible.

## R7: late spans counted as lost

**Next:** choose the margin between the last order reaching PostgreSQL and the Jaeger query (E2).

## R8: dependent workstreams

**Next:** check progress at the 22 December integration milestone. [plan-status.md](plan-status.md) shows which IDs are still open.

## Resolved

- **The synchronous baseline is easy to challenge.** Resolved by adding `otel-batch` as a fourth mode (plan section 6, decision 0002).
- **Which header holds the trace context after Kafka.** Resolved in CTX3: `order-writer` reads `Ce-Kafkaheadertraceparent` first. The measurements are in [architecture.md](architecture.md#trace-context).
- **The experiments need tighter definitions.** The plan now defines a complete trace (E2) and cost per 100k invocations (K7, part of E3). The remaining choices are listed in the [experiments README](../experiments/README.md#still-to-decide).
