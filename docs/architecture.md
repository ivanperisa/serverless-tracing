# Architecture

```text
                 Knative pod
                ┌───────────────────────────────────────────┐
HTTP request ──▶│ queue-proxy ──▶ function ──────▶ sidecar  │──OTLP/HTTP──▶ Jaeger
                │                 (sltrace)  span  (Go)     │   batches
                │                            over           │
                │                            Unix socket    │
                └───────────────────────────────────────────┘
```

## One request

1. The function receives a request and reads `traceparent`, if present.
2. It measures its work as a span.
3. It writes the span to the socket without blocking. If that fails, the span is counted and dropped.
4. It responds to the caller.
5. The sidecar receives the span, buffers it, and exports it to Jaeger in a batch.

## Shutdown

Knative scales the pod down and sends SIGTERM to its containers. The sidecar sends every remaining span before it exits. Getting this order right is the core of RQ2: see [open question 2](open-questions.md#2-the-sidecar-and-function-get-sigterm-at-about-the-same-time).

## Demo pipeline

```text
k6 ──HTTP──▶ order-api ──▶ Kafka "orders" ──KafkaSource──▶ order-writer ──▶ PostgreSQL
```

The trace ID travels in the Kafka message headers, so each request should appear in Jaeger as one trace across both functions.

## Components

| Part | Technology | Location |
|---|---|---|
| Cluster | kind | `deploy/cluster/` |
| Serverless platform | Knative Serving with Kourier | `deploy/cluster/up.sh` |
| Event routing | Knative Eventing, KafkaSource, Strimzi | `deploy/platform/kafka/`, `deploy/functions/eventing/` |
| Database | PostgreSQL | `deploy/platform/postgres/` |
| Trace backend | Jaeger | `deploy/platform/jaeger/` |
| Metrics | Prometheus, Grafana | `deploy/platform/monitoring/` |
| Load testing | k6 | `experiments/` |

Versions are pinned in `deploy/versions.env`.
