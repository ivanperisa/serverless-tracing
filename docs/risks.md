# Risks: status and findings

The plan lists each risk with its impact, likelihood and mitigation, in [section 11](plan.md#11-risks-and-mitigations-r). This file records what we have learned about each one since. When a finding changes a decision, write a [decision record](decisions/README.md).

| Risk | Status | Owner |
|---|---|---|
| [R1: start and shutdown order](#r1-container-start-and-shutdown-order) | Partly tested | Platform, Sidecar |
| [R2: sidecar overhead](#r2-sidecar-overhead-under-load) | Open | Sidecar, Client |
| [R3: baseline exporters](#r3-baseline-exporters-lose-less-than-expected) | Open | Client, Experiments |
| [R4: Kafka hiding overhead](#r4-kafka-hides-the-tracing-overhead) | Open | Pipeline |
| [R5: measurement noise](#r5-measurement-noise) | Open | Experiments |
| [R6: autoscaler defaults](#r6-autoscaler-defaults-hide-the-replica-effect) | Mitigated, provisional | Platform |
| [R7: late spans](#r7-late-spans-counted-as-lost) | Open | Experiments |
| [R8: dependent workstreams](#r8-dependent-workstreams) | Tracking | All |

## R1: container start and shutdown order

**Finding:** on Knative 1.24, pod specs show a `preStop` hook on both the function and the sidecar that waits for the queue-proxy to drain. The termination grace period was 300 s. So in-flight requests should finish before either container gets SIGTERM, but nothing orders the two containers after that.

**Next:** test with an in-flight request during scale-down. If the function can still write spans after SIGTERM, the sidecar must keep reading until the socket has been quiet for a while (SC5), not flush once and exit. Spans written before the sidecar listens are lost by design (decision 0001), and the client counts them (CL5).

## R2: sidecar overhead under load

**Next:** the client benchmark (CL7) shows whether JSON encoding is too slow, and E3 measures the sidecar's RSS against K5. The sidecar runs with a 64 MiB memory limit (`deploy/functions/overlays/uds/`).

## R3: baseline exporters lose less than expected

**Finding:** the queue-proxy drain from R1 also gives in-function exporters time to finish. How much `otel-batch` loses depends on whether the function flushes the OpenTelemetry SDK on SIGTERM.

**Next:** measure what the baselines really lose before claiming that the sidecar improves on them. E2 also stops pods while spans are pending.

## R4: Kafka hides the tracing overhead

**Next:** time the Kafka publish separately (PL4). If it dominates the response time, `order-api` publishes without waiting for the acknowledgement.

## R5: measurement noise

**Next:** choose the reference machine, with 16 GB of RAM or more. Decide whether E1 uses `min-scale: "1"` to avoid cold starts. If it does, set it in `deploy/functions/base/` so that every mode gets it.

## R6: autoscaler defaults hide the replica effect

**Done so far:** a provisional per-pod target of 1 is set in `deploy/functions/base/` for every mode ([decision 0003](decisions/0003-autoscaling-target.md)), and E3 uses an open arrival-rate load.

**Next:** at integration, measure each mode's request duration on the cluster and check that the target makes the replica effect visible.

## R7: late spans counted as lost

**Next:** choose the margin between the last order reaching PostgreSQL and the Jaeger query (E2).

## R8: dependent workstreams

**Next:** check progress at the 22 December integration milestone. [plan-status.md](plan-status.md) shows which IDs are still open.

## Resolved

- **The synchronous baseline is easy to challenge.** Resolved by adding `otel-batch` as a fourth mode (plan section 6, decision 0002).
- **Which header holds the trace context after Kafka.** Resolved in CTX3: `order-writer` reads `Ce-Kafkaheadertraceparent` first. The measurements are in [architecture.md](architecture.md#trace-context).
- **The experiments need tighter definitions.** The plan now defines a complete trace (E2) and cost per 100k invocations (K7, part of E3). The remaining choices are listed in the [experiments README](../experiments/README.md#still-to-decide).
