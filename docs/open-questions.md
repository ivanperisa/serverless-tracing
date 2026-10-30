# Open questions

These are risks to the project's results. Questions 2 and 3 still need testing on the cluster. Give each one an owner, and turn the answer into a decision record.

## 1. The synchronous baseline is easy to challenge

OpenTelemetry's usual `BatchSpanProcessor` already exports in the background. Only `SimpleSpanProcessor` blocks the request in the way the proposal describes. Comparing only against the blocking setup invites the objection that we beat the worst case.

**Proposal:** add `otel-batch` as a fourth configuration. It also fits RQ2 as the in-function export that can lose spans at shutdown. See [decision 0002](decisions/0002-tracing-modes.md).

## 2. The sidecar and function get SIGTERM at about the same time

On Knative 1.24, pod specs show a `preStop` hook on both the function and the sidecar that waits for the queue-proxy to drain. The termination grace period was 300 s. So in-flight requests should finish before either container gets SIGTERM, but nothing orders the two containers after that.

**To do:** test with an in-flight request during scale-down. If the function can still write spans after SIGTERM, the sidecar should keep reading until the socket has been quiet for a while, rather than flushing once and exiting.

**Also check the baseline:** the same drain gives in-function exporters time to finish too, so measure how much they really lose before assuming the sidecar improves on it. The result depends on whether the function flushes on SIGTERM.

## 3. Which header holds the trace context after Kafka

A KafkaSource delivers messages over HTTP as CloudEvents. For a Kafka message with a `traceparent` header, a function received:

| HTTP header | Trace ID | Parent span |
|---|---|---|
| `Ce-Kafkaheadertraceparent` | Same as sent | Same as sent |
| `Traceparent` | Same as sent | Different: a span that doesn't reach Jaeger |

**To do:** make `order-writer` read `Ce-Kafkaheadertraceparent` first, falling back to `traceparent` for direct HTTP calls. A temporary version of this linked the parent correctly for 52 of 52 messages, including one sent while `order-writer` was scaled to zero and a burst of 50. Those messages were sent by hand with `kafka-console-producer.sh`, because `order-api` doesn't publish to Kafka yet.

## 4. Kafka may hide the effect we are measuring

If `order-api` waits for the Kafka acknowledgement, that wait may swamp the 10–30 ms tracing overhead and make the "sub-50 ms workload" KPI unreachable.

**To do:** measure publish time separately, and consider publishing without waiting or adding an endpoint that skips Kafka.

## 5. The experiments need tighter definitions

- **Noise:** k6 and the cluster share one machine. Choose a reference machine and run all final results on it.
- **Cold starts:** they will distort latency percentiles in Experiment 1. Consider `autoscaling.knative.dev/min-scale: "1"` there.
- **Complete trace:** define it precisely, for example the expected number of spans across both functions.
- **Cost KPI:** no experiment currently calculates cost per 100k invocations. Assign it, probably to Experiment 3.
- **Dropped spans:** the client counts them, but nothing reports the count yet. Experiment 2 needs it to explain any loss.

## 6. The proposal's Section 4 is empty

Questions 1–4 could fill "Potential Pitfalls & Problems".
