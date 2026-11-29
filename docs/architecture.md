# Architecture

This describes how the code implements [the plan](plan.md#4-architecture). The requirements themselves, and their IDs, are in the plan.

```text
                 Knative pod
                ┌──────────────────────────────────────────────────────┐
HTTP request ──▶│ queue-proxy ──▶ function ──span──▶ spans.sock ──▶ sidecar │──OTLP/HTTP──▶ Jaeger
                │                 FastAPI,          emptyDir,       Go      │   batches
                │                 sltrace client    in memory               │
                └──────────────────────────────────────────────────────┘
```

## One request

1. The function receives a request and reads `traceparent`, if present (CL1).
2. It measures its work as a span (CL2).
3. It writes the span to the socket without blocking. If that fails, the span is counted and dropped (CL3–CL5).
4. It responds to the caller.
5. The sidecar receives the span, buffers it, and exports it to Jaeger in a batch (SC1–SC3).

## Shutdown

Knative scales the pod down and sends SIGTERM to its containers. The sidecar sends every remaining span before it exits (SC5). Getting this order right is the core of RQ2. See [R1 in risks.md](risks.md#r1-container-start-and-shutdown-order).

The shutdown test on Knative 1.24 (`make shutdown-test`) showed this order:

1. Knative puts a `preStop` hook on the function and the sidecar that waits for the queue-proxy to drain in-flight requests. This takes about 30 s, and the grace period is 300 s.
2. Then the function and the sidecar get SIGTERM at the same moment. So the sidecar has to keep reading until the socket has been quiet (SC5), because the function may still write after SIGTERM.

At start-up, nothing orders the two containers either. On a cold start, the first request can reach the function before the sidecar is listening, and its spans are dropped and counted (CL4, CL5). This was measured with a Python probe in place of the sidecar. [Decision 0004](decisions/0004-wait-for-sidecar-socket.md) proposes a fix, but it waits for a re-test with the Go sidecar.

## Trace context

The context crosses Kafka as described in [CTX1–CTX3](plan.md#45-trace-context-propagation-ctx). We checked which header carries it. For a Kafka message with a `traceparent` header, a KafkaSource delivered these HTTP headers to the function:

| HTTP header | Trace ID | Parent span |
|---|---|---|
| `Ce-Kafkaheadertraceparent` | Same as sent | Same as sent |
| `Traceparent` | Same as sent | Different: a span that doesn't reach Jaeger |

A temporary version of `order-writer` that read `Ce-Kafkaheadertraceparent` first linked the parent correctly for 52 of 52 messages. These included one sent while `order-writer` was scaled to zero, and a burst of 50. The messages were sent by hand with `kafka-console-producer.sh`, because `order-api` doesn't publish to Kafka yet.

## Demo pipeline

```text
k6 ──HTTP──▶ order-api ──▶ Kafka "orders" ──KafkaSource──▶ order-writer ──▶ PostgreSQL
```

## Components

| Part | Technology | Location |
|---|---|---|
| Functions | Python 3.13, FastAPI, uvicorn | `functions/` |
| Tracing client | Python, standard library only for `uds` | `client/` |
| Sidecar | Go, OpenTelemetry Go OTLP/HTTP exporter client | `sidecar/` |
| Span contract | One JSON span per Unix datagram | `docs/span-contract.md`, `contract/` |
| Cluster | kind | `deploy/cluster/` |
| Serverless platform | Knative Serving with Kourier | `deploy/cluster/up.sh` |
| Tracing modes | One Kustomize overlay per mode on a shared base | `deploy/functions/` |
| Event routing | Knative Eventing, KafkaSource, Strimzi | `deploy/platform/kafka/`, `deploy/functions/eventing/` |
| Database | PostgreSQL | `deploy/platform/postgres/` |
| Trace backend | Jaeger, in-memory storage | `deploy/platform/jaeger/` |
| Metrics | Prometheus, Grafana | `deploy/platform/monitoring/` |
| Load testing | k6 | `experiments/` |

The sidecar receives spans that are already finished, so it uses the OpenTelemetry Go SDK's OTLP client (`otlptracehttp`) directly, rather than the SDK's tracer, which is for creating spans. The client sends protobuf over HTTP to Jaeger's port 4318.

Versions are pinned in `deploy/versions.env`, and `make lint` checks that the files that can't read it match.
