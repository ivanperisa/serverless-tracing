# 0002: Compare four tracing modes

Status: Proposed. The proposal lists three configurations, so the team needs to agree on the fourth.

## Context

The proposal compares no tracing, synchronous OpenTelemetry export, and our sidecar. Background export with `BatchSpanProcessor` is also a common OpenTelemetry setup, and it doesn't block the request in the same way.

## Decision

Select the mode with `SLTRACE_MODE`, set by a Kustomize overlay: `none`, `otel-sync`, `otel-batch` or `uds`. Function code doesn't change between modes.

## Consequences

- Experiments compare our design with both common alternatives.
- Experiment runs take longer because there is one more configuration.
- The client must implement both OpenTelemetry modes. The `none` mode must do no tracing work, so that the baseline stays clean.
- A mode that isn't implemented exits at startup rather than silently measuring the wrong thing.
