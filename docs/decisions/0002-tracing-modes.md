# 0002: Compare four tracing modes

Status: Accepted. Part of the technical plan (section 6).

## Context

Comparing our design only with synchronous OpenTelemetry export would mean beating the worst case. Background export with `BatchSpanProcessor` is the most common OpenTelemetry setup, and it doesn't block the request.

## Decision

Select the mode with `SLTRACE_MODE`, set by a Kustomize overlay: `none`, `otel-sync`, `otel-batch` or `uds`. Function code doesn't change between modes.

## Consequences

- Experiments compare our design with both common alternatives. `otel-batch` is the strongest alternative for RQ1 and the main comparison for RQ2 (R3).
- Experiment runs take longer because there is one more mode.
- The client must implement both OpenTelemetry modes. The `none` mode must do no tracing work, so that the baseline stays clean.
- A mode that isn't implemented exits at startup rather than silently measuring the wrong thing.
