# 0007: Settings of the final experiments

Status: Proposed. The final runs used these settings. The team's agreement isn't recorded yet.

## Context

The plan leaves some settings to the workstreams. Others came up while we built the runners, and so far they were only written down in the experiment READMEs and in `docs/risks.md`. They affect RQ1 and RQ3, so they need a record that the report can refer to.

## Decision

| Setting | Value | Why |
|---|---|---|
| `min-scale` | 1 in E1 and E3, 0 in E2 | A cold start in E1 or E3 would be larger than the differences we measure (R5, R6). E2 needs scale-to-zero. |
| `max-scale` | 5 per function | Without a cap, a burst of 20 requests started 13 pods per function. An E3 run gets a warning if Knative wanted more. |
| Rates in E3 | 10, 25, 50, 75, 100 and 150 req/s | Up to 100 req/s, no mode needs a second pod, so E3 couldn't show the replica effect (R6). See the trials below. |
| Jaeger's memory limit | 1 GiB instead of 512 MiB, in every mode | Jaeger keeps every trace in memory and loses them all when it reaches the limit. With 150 req/s, a run has about 52,000 traces, and 48,500 needed 381 MB. |
| Reference machine (R5) | Jonathan's laptop instead of Ioana's | Every trial on 30 December ran on it, so the settings fit it, and it's free for the 12.5 hours that the runs take |
| Sidecar settings (SC8) | The defaults: batches of 100 spans, flushed every 1 s, a buffer of 1,000 spans and 3 retry attempts | In the trials on 30 December, they lost no spans at up to 200 req/s, with at most 8.2 MB of memory. Other values couldn't do better on K2, and K5 is met by far. |
| Repetitions | 4 in E1 and E3, 3 in E2 | Every mode then takes every position in the order once (R5) |
| Pipeline | `order-api` and `order-writer` only | The extension in issue #11 would change the expected spans, and there is no time to repeat the trials |
| "Comparable" latency in K3 | p95 of `uds` at most 10 % higher than that of `otel-batch` | The plan gives no number. 10 % is also K3's threshold against `otel-sync`. |

The runners set the scaling values for every mode in the same way. They aren't in `deploy/functions/base/`, because E2 needs a different `min-scale`.

## Why E3 goes up to 150 req/s

[Decision 0003](0003-autoscaling-target.md) says to change the autoscaling target if `otel-sync` doesn't add replicas at E3's rates. On 30 December, two trials on Jonathan's laptop showed when it does, with one run per mode:

| req/s | `order-api` pods, `otel-sync` | `order-api` pods, `uds` | `order-writer` keeps up |
|---|---|---|---|
| Up to 100 | 1 | 1 | In both modes |
| 150 | 2.5 | 1 | Only with `uds` |
| 200 | 2 | 1 | In neither mode |

We considered two alternatives:

- **A target of 0.5.** At 100 req/s, `order-writer` would then also get a second pod in `uds` and `otel-batch`, so the comparison would depend on small differences around the threshold.
- **200 req/s as well.** `order-writer` can't keep up in either mode, because Kafka delivers one message at a time. E3 would then mostly measure the Kafka consumer.

The target stays at 1.

## Consequences

- E3 can show the replica effect. At 150 req/s, `otel-sync` is close to the threshold for a second pod, so the final runs have to confirm it.
- The report has to show E3 per rate, because the answer changes: in the trials, `uds` used more memory than `otel-sync` up to 100 req/s, and less than half as much at 100 to 200 req/s.
- E3 shows at most 5 replicas per function. If Knative wants more, repeat E3 with a higher cap for every mode. In the trial, it wanted at most 5.
- E1 takes about 4.8 hours of load instead of 3.6, and E3 4 hours instead of 2.6.

## What the final runs showed

The final runs on 31 December confirm the trials only in part. The [results](../../experiments/final-results/README.md) have the details.

- **`order-api` at 150 req/s:** it got more than 1 pod with `otel-sync` in 2 of 4 runs, and never in another mode. So the effect exists, but `otel-sync` is right at the threshold.
- **`order-writer` at 150 req/s:** it fell behind in every mode, also with `uds`, unlike in the trial. It needed 53–55 s to catch up with `otel-sync`, and 25–37 s in the other modes.
- **Memory:** up to 100 req/s, `uds` and `otel-sync` used about the same. In the trial, `uds` had used more.
- **Limits:** no E3 run reached the cap of 5 pods, and Jaeger used at most 429 MB of its 1 GiB.
