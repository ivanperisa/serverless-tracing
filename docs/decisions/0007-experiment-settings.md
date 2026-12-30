# 0007: Settings of the final experiments

Status: Proposed. The team has to agree before the final runs.

## Context

The plan leaves some settings to the workstreams. Others came up while we built the runners, and so far they were only written down in the experiment READMEs and in `docs/risks.md`. They affect RQ1 and RQ3, so they need a record that the report can refer to.

## Decision

| Setting | Value | Why |
|---|---|---|
| `min-scale` | 1 in E1 and E3, 0 in E2 | A cold start in E1 or E3 would be larger than the differences we measure (R5, R6). E2 needs scale-to-zero. |
| `max-scale` | 5 per function | Without a cap, a burst of 20 requests started 13 pods per function. Runs that reach the cap get a warning. |
| Repetitions | 4 in E1 and E3, 3 in E2 | Every mode then takes every position in the order once (R5) |
| Pipeline | `order-api` and `order-writer` only | The extension in issue #11 would change the expected spans, and there is no time to repeat the trials |
| "Comparable" latency in K3 | p95 of `uds` at most 10 % higher than that of `otel-batch` | The plan gives no number. 10 % is also K3's threshold against `otel-sync`. |

The runners set the scaling values for every mode in the same way. They aren't in `deploy/functions/base/`, because E2 needs a different `min-scale`.

## Consequences

- E3 shows at most 5 replicas per function. If a mode reaches 5, repeat E3 with a higher cap for every mode. In an undisturbed trial on 30 December, every mode stayed at 1 pod up to 100 req/s.
- E1 takes about 4.8 hours of load instead of 3.6, and E3 3.5 hours instead of 2.6.
