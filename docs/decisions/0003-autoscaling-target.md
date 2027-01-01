# 0003: Per-pod concurrency target

Status: Accepted. The final runs used this target.

## Context

The plan asks for a lower per-pod concurrency target, identical for every mode (PF10), because Knative's default of about 70 concurrent requests per pod hides any replica effect at laptop request rates (R6).

Concurrency is roughly request rate times request duration. E3 runs at 10–100 req/s, and an untraced request takes a few milliseconds, so `none` and `uds` stay well below one concurrent request. If `otel-sync` adds 10–30 ms per request, it adds up to about 3 concurrent requests at 100 req/s. Only a target near 1 turns that difference into replicas.

With a low target, Knative's default target burst capacity (211) keeps the activator in the request path at all times, which adds latency and noise (R5).

## Decision

Set these annotations in `deploy/functions/base/`, so that both functions get them in every mode:

- `autoscaling.knative.dev/target: "1"`
- `autoscaling.knative.dev/target-burst-capacity: "0"`, so that the activator is in the path only while a function is scaled to zero

## Consequences

- E1 and E3 run under the same autoscaling. In E1, modes with slower requests may get more replicas, which is part of what RQ1 and RQ3 measure.
- The value is a guess. At integration, measure each mode's request duration on the cluster. If `otel-sync` doesn't add replicas at E3's rates, or `none` already scales out, change the target here and record why.
- Scale-from-zero still goes through the activator, which affects E2 and the first requests of every run.

## Observed

On 24 November, 30 req/s from zero in `uds` mode scaled `order-api` to 28 pods in panic mode before it settled back to 1 pod (see R6 in `docs/risks.md`). The target works as intended once the function is warm. Cold starts, though, need a warm-up or `min-scale` in E1 and E3, and possibly a `max-scale` cap. Decide this at integration.

On 30 December, one repetition of E3 at 10–100 req/s kept every mode at 1 pod. At 100 req/s, `order-api` had a concurrency of 0.43 with `otel-sync` and 0.25 with `none`, and Knative adds a pod at about 0.7. So `otel-sync` doesn't add replicas at E3's rates, and [decision 0007](0007-experiment-settings.md) proposes to keep the target and add 150 req/s to E3. In a second trial with the same target, `otel-sync` got more pods from 150 req/s, while `uds` stayed at 1 pod up to 200 req/s (see R6 in `docs/risks.md`).

In the final runs on 31 December, `order-api` stayed at 1 pod in every mode up to 100 req/s. At 150 req/s it got more pods only with `otel-sync`, in 2 of 4 runs.
