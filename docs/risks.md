# Risks: status and findings

The plan lists each risk with its impact, likelihood and mitigation, in [section 11](plan.md#11-risks-and-mitigations-r). This file records what we have learned about each one since. When a finding changes a decision, write a [decision record](decisions/README.md).

| Risk | Status | Owner |
|---|---|---|
| [R1: start and shutdown order](#r1-container-start-and-shutdown-order) | Answered. SC5 is implemented, and no spans were lost at start-up in the final runs | Platform, Sidecar, Client |
| [R2: sidecar overhead](#r2-sidecar-overhead-under-load) | Measured in the final runs, K1 and K5 are met | Sidecar, Client |
| [R3: baseline exporters](#r3-baseline-exporters-lose-less-than-expected) | Confirmed on the cluster, mitigated by decision 0005 | Client, Experiments |
| [R4: Kafka hiding overhead](#r4-kafka-hides-the-tracing-overhead) | Measured, confirmed in E1 | Pipeline |
| [R5: measurement noise](#r5-measurement-noise) | Mitigated | Experiments |
| [R6: autoscaler defaults](#r6-autoscaler-defaults-hide-the-replica-effect) | Mitigated. The effect shows only at 150 req/s, and not in every run | Platform, Experiments |
| [R7: late spans](#r7-late-spans-counted-as-lost) | Mitigated, no spans missing in the final runs | Experiments |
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
- **Partial re-test with the real containers.** On 15 December, in `uds` mode with the real functions and the Go sidecar skeleton, `make smoke` sent its first order after both functions had scaled to zero. In three of three runs, all four spans of that first order reached Jaeger. The client didn't report its drop counter at the time (CL5), so this shows that these three orders lost nothing, not a measured drop count. The re-test at integration still decides decision 0004.
- **Fixes tried:** native sidecars are rejected by Knative 1.24, and a readiness probe on the sidecar doesn't delay cold-start routing. Making the function wait for the socket before it opens its port does fix it, at no measurable cold-start cost. That is proposed in [decision 0004](decisions/0004-wait-for-sidecar-socket.md), which was on hold until the re-test.
- **Final runs (31 December): no span was lost at start-up.** 63 `uds` pods started from zero in E2, and the sidecars received all 7,200 spans. Decision 0004 is rejected.
- **For R3:** in-function exporters also get the 30 s drain before SIGTERM, which is plenty for `BatchSpanProcessor`'s default 5 s delay. After a normal scale-down, `otel-batch` will likely lose nothing, so E2's case with spans still pending matters.

## R2: sidecar overhead under load

**Next:** the client benchmark exists (CL7, `client/bench/send_path.py`). On an i7-13700H in WSL2 with Python 3.13, a span takes p50 17.5 µs, p99 94.8 µs and mean 22.3 µs, of which `json.dumps` is p50 5.1 µs, p99 13.7 µs and mean 6.0 µs. At the mean, the four spans of an order cost about 0.09 ms, well under K1's 3 ms, so JSON encoding doesn't need replacing with a binary format. E3 measures the sidecar's RSS against K5. The sidecar runs with a 64 MiB memory limit (`deploy/functions/overlays/uds/`).

**Sidecar on its own:** on 30 December 2026, the sidecar binary ran outside the cluster (11th Gen Intel(R) Core(TM) i7-1165G7 @ 2.80GHz, Linux) with the default settings, one sender and a stand-in for Jaeger, for 25 s per case. These numbers are preliminary. K5 still comes from E3.

| Case | Spans sent | Dropped by the client | Peak RSS |
|---|---|---|---|
| 200 spans/s | 5,000 | 0 | 19.1 MB |
| 2,000 spans/s | 49,997 | 0 | 19.7 MB |
| 200 spans/s, Jaeger takes 4.5 s per request | 1,573 | 3,427 | 16.6 MB |

- **These runs were outside a container, where the socket's queue can be much longer than in a pod.** In a pod it holds only 10 spans. With a busy CPU, the client then dropped 298 of 4,000 spans in bursts. Since [decision 0006](decisions/0006-client-resend-buffer.md), it drops none in the same test.
- Memory stays bounded when Jaeger is slow. The buffer fills up, and the client drops and counts the rest (CL5).
- So a slow Jaeger can cause span loss that has nothing to do with the tracing mode. In E2 and E3, check the client's and the sidecar's counts before blaming a mode, and take this into account when choosing the buffer capacity (SC8).

**Final runs (31 December):** over about 1.4 million spans, the client and the sidecars dropped none. The client had to resend only 3 of them, in E2's bursts. The highest RSS of a sidecar was 8.1 MB, and its share of the memory in K7 was 15.7 %. Sending an order's 4 spans took 0.064 ms on average, measured in the functions' image.

## R3: baseline exporters lose less than expected

**Finding:** the queue-proxy drain from R1 also gives in-function exporters time to finish. How much `otel-batch` loses depends on whether the function flushes the OpenTelemetry SDK on SIGTERM.

**Finding (19 December): `otel-batch` flushes on SIGTERM in our containers.** We ran a small FastAPI app with our tracing client in `otel-batch` mode and an export delay of 300 s, sent 10 spans, and then SIGTERM. This was on Linux without Knative, with the pinned package versions.

| Python process | Spans exported after SIGTERM |
|---|---|
| PID 1 in its own PID namespace, like the `ENTRYPOINT` in `functions/Dockerfile` | 10 of 10 |
| Normal process | 0 of 10 |

After its graceful shutdown, uvicorn raises SIGTERM again with the default handler. That ends a normal process immediately. Linux ignores it for PID 1, so Python exits normally and the SDK's exit handler exports what is left.

So both of E2's cases may show no loss for `otel-batch`. In that case, `uds` can match it on K2 but not beat it. The sidecar should still have an advantage when the function ends **without** a clean SIGTERM, such as a crash or running out of memory, because the spans are already outside its process. The plan doesn't include that case, so adding it needs a decision by the team.

**Confirmed on the cluster (28 December):** in a trial of E2 with 20 orders per run, `otel-batch` with an export delay of 300 s had 0 of 80 spans in Jaeger before the pods were deleted, and 80 of 80 after. The sidecar behaved the same. So the plan's two cases give a tie on K2.

**Mitigation:** E2 has a third case, in which the function process is killed with SIGKILL while its spans are pending ([decision 0005](decisions/0005-e2-crash-case.md)).

**Final runs (31 December):** the same result with 200 orders per run. In the first two cases, no mode lost spans. After the kill, `otel-batch` delivered 0 of 2,400 spans, and `uds` and `otel-sync` all of them.

## R4: Kafka hides the tracing overhead

**Test:** on 15 December 2026, `none` mode on warm pods, with the constant-rate load of `experiments/exp1-latency/load.js`. There were three 60 s runs at 10 req/s and three at 50 req/s. `order-api` ran on one pod throughout, and no request failed. The timers come from Prometheus (PL4, PL6). The machine was an Apple M3 laptop with 16 GB of RAM, running Docker in OrbStack with 11.5 GB. It isn't the reference machine, so the numbers are preliminary.

| Rate | HTTP response, mean (p95) | `order-api` execution, mean | Kafka publish, mean | Publish share of execution | Publish share of response |
|---|---|---|---|---|---|
| 10 req/s | 5.7–6.6 ms (9.2–11.3 ms) | 0.99–1.16 ms | 0.88–1.05 ms | 88–90 % | 15–16 % |
| 50 req/s | 2.9–3.3 ms (5.4–5.7 ms) | 0.51–0.58 ms | 0.45–0.51 ms | 89 % | 15–17 % |

Each range runs from the lowest to the highest of the three runs. The response times come from k6, and the other columns from the functions' timers.

**What this means:**

- Waiting for Kafka's acknowledgement takes 0.5–1 ms. That is almost all of `order-api`'s own execution time, but only about a sixth of the response time that k6 sees. The rest is spent in Kourier, the queue-proxy and HTTP.
- `none` responds well under the 50 ms limit of K3. Its highest p95 was 11.3 ms.
- The plan's rule is to stop waiting for the acknowledgement when the publish dominates the response time. It doesn't, so `order-api` keeps waiting.
- K4 subtracts `none`'s execution duration, so the publish cancels out there. It only makes relative differences smaller, such as the percentage in K3.
- Responses were faster at 50 req/s than at 10 req/s in all three runs. We didn't measure why. A likely cause is processes waking up from idle between requests at the lower rate.

**Final runs (31 December, reference machine):** with `none`, the publish took 0.67–0.75 ms. That is 86–87 % of `order-api`'s execution time and 16 % of the response time, as before. The p95 of `none` was at most 5.6 ms. So `order-api` keeps waiting for the acknowledgement. If the team decides that "dominates" refers to the execution time instead, `order-api` would publish without waiting, which needs a decision record.

## R5: measurement noise

**Done so far:** the E1 and E3 runners deploy every mode with `min-scale: "1"`, discard a warm-up, rotate the order of the modes, and restart Jaeger before each run. The setting isn't in `deploy/functions/base/`, because E2 needs scale-to-zero. The runners add it to every mode in the same way.

**Reference machine:** Jonathan's laptop, an Intel Core i7-1165G7 with 8 threads and 16 GB of memory, Ubuntu 24.04 with native Docker. All final runs use it. Until 30 December, the plan was to use Ioana's laptop (Windows 11 with WSL2), where a trial of all three experiments ran on 28 December. Results from the two machines can't be mixed.

**Finding (30 December): another program on the laptop can change a result completely.** In an E3 trial, something outside the cluster used the CPU during the `otel-sync` run. The load average reached 28, against less than 4 in the other modes. The run took 5 pods and had a p95 of 52.8 ms. Repeated on the quiet laptop, `otel-sync` needed 1 pod, with a p95 of 10.3 ms. The only warning was about the cap on pods. During the final runs, nothing else may run on the reference machine, and a run that is far off the other repetitions has to be repeated.

**Finding (28 December):** in E1's trial, the mean Kafka publish in `order-api` varied between 1.12 and 1.48 ms from one mode to the next. That is more than the overhead of `uds`, which made K1 come out negative. The analysis also reports K1 without the publish, and the client benchmark (CL7) gives the send time directly.

**Final runs (31 December):** the mean Kafka publish differed by at most 0.06 ms between the modes at the same rate. K1 was positive in every repetition, and nearly the same with and without the publish. The repetitions differ most at 10 req/s, where K1 ranges from 0.31 to 0.70 ms. The laptop stayed quiet during all runs.

## R6: autoscaler defaults hide the replica effect

**Done so far:** a provisional per-pod target of 1 is set in `deploy/functions/base/` for every mode ([decision 0003](decisions/0003-autoscaling-target.md)), and E3 uses an open arrival-rate load.

**Finding (24 November, `uds` mode, 30 req/s from zero):** the cold start made requests pile up, which put Knative into panic mode, and `order-api` jumped to 28 pods. p99 latency was 27.6 s and the maximum 28.3 s, while the median was 4.3 ms. Once the stable window passed, it went back to 1 pod, with an observed concurrency of about 0.12 per pod. With a target of 1, every run that starts from zero begins with a burst of pods that has nothing to do with tracing.

**Next:**

- E1 and E3 must start from warm pods, or discard the scale-up period. `min-scale` or a warm-up phase in k6 would do it, with the same setting for every mode (R5).
- ~~Consider capping the burst with `autoscaling.knative.dev/max-scale`.~~ Done: the runners set `max-scale` 5 for every mode ([decision 0007](decisions/0007-experiment-settings.md), proposed). In E2's trial, without a cap, a burst of 20 requests from zero started 13 pods per function.
- **Finding (28 December, E3 trial at 5 and 10 req/s):** observed concurrency was 0.02–0.10 per pod, and no mode needed more than one pod. The replica effect, if any, can only show at E3's higher rates.
- **Finding (30 December, one E3 repetition at 10–100 req/s on Jonathan's laptop, 8 CPU threads, Linux):** no mode needed a second pod, not even `otel-sync` at 100 req/s. The telemetry effect shows only in the concurrency:

  | At 100 req/s | `none` | `otel-sync` | `otel-batch` | `uds` |
  |---|---|---|---|---|
  | Concurrency of `order-api` | 0.25 | 0.43 | 0.28 | 0.27 |
  | Concurrency of `order-writer` | 0.28 | 0.45 | 0.54 | 0.37 |

  With a target of 1, Knative adds a pod at about 0.7, because it aims for 70 % of the target. Decision 0003 says to change the target in this case.
- **Finding (30 December, E3 trial with `otel-sync` and `uds` at higher rates):** the replica effect appears from 150 req/s, with the target still at 1. One run per mode, with 90 s steps. The values are means after the first 60 s of each step:

  | req/s | Mode | `order-api` concurrency | `order-api` pods | `order-writer` pods | Orders stored per second |
  |---|---|---|---|---|---|
  | 100 | `otel-sync` | 0.44 | 1 | 1 | 100 |
  | 100 | `uds` | 0.27 | 1 | 1 | 100 |
  | 150 | `otel-sync` | 0.64 | 2.5 | 2 | about 115, falls behind |
  | 150 | `uds` | 0.33 | 1 | 1 | 150 |
  | 200 | `otel-sync` | 0.91 | 2 | 2 | about 105, falls behind |
  | 200 | `uds` | 0.39 | 1 | 1 | about 120, falls behind |

  `uds` lost none of 193,996 spans. `order-api` briefly had 5 pods with `otel-sync`. Knative never wanted more than 5, so the cap didn't hide any. At 200 req/s, `order-writer` can't keep up in either mode, because Kafka delivers one message at a time, so that rate measures the Kafka consumer as well.
- **Proposed:** E3 also runs at 150 req/s, the target stays at 1, and Jaeger's memory limit rises to 1 GiB for every mode ([decision 0007](decisions/0007-experiment-settings.md)). The final runs used these settings.
- **Final runs (31 December, 4 per mode):** up to 100 req/s, every function stayed at 1 pod in every mode. At 150 req/s:

  | Mode | Runs with more than 1 `order-api` pod | Runs with more than 1 `order-writer` pod | `order-writer` catches up after |
  |---|---|---|---|
  | `none` | 0 of 4 | 4 of 4 | 25–32 s |
  | `otel-sync` | 2 of 4, with 2 and 3 pods | 4 of 4 | 53–55 s |
  | `otel-batch` | 0 of 4 | 2 of 4 | 34–37 s |
  | `uds` | 0 of 4 | 1 of 4 | 30–32 s |

  So `otel-sync` can cost extra `order-api` pods, but not in every run. `order-writer` is close to the threshold in every mode, even without tracing, so its pods don't show an effect of tracing.

## R7: late spans counted as lost

**Done so far:** E2 queries Jaeger 30 s after every accepted order is in PostgreSQL and the pods that held its spans are gone. Each expected span counts once, even if Kafka delivers an order twice. In the final runs, no span was missing in `uds` or `otel-sync`, and none in `otel-batch` except in the crash case, where they are really lost.

## R8: dependent workstreams

**Next:** check progress at the 22 December integration milestone. [plan-status.md](plan-status.md) shows which IDs are still open.

## Resolved

- **The synchronous baseline is easy to challenge.** Resolved by adding `otel-batch` as a fourth mode (plan section 6, decision 0002).
- **Which header holds the trace context after Kafka.** Resolved in CTX3: `order-writer` reads `Ce-Kafkaheadertraceparent` first. The measurements are in [architecture.md](architecture.md#trace-context).
- **The experiments need tighter definitions.** The plan now defines a complete trace (E2) and cost per 100k invocations (K7, part of E3). The choices for the runs are in the [experiments README](../experiments/README.md#choices).
