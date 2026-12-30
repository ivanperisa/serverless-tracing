# Architecture

This describes how the code implements [the plan](plan.md#4-architecture). The requirements themselves, and their IDs,
are in the plan.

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

Knative scales the pod down and sends SIGTERM to its containers. The sidecar sends every remaining span before it exits
(SC5). Getting this order right is the core of RQ2.
See [R1 in risks.md](risks.md#r1-container-start-and-shutdown-order).

The shutdown test on Knative 1.24 (`make shutdown-test`) showed this order:

1. Knative puts a `preStop` hook on the function and the sidecar that waits for the queue-proxy to drain in-flight
   requests. This takes about 30 s, and the grace period is 300 s.
2. Then the function and the sidecar get SIGTERM at the same moment. So the sidecar has to keep reading until the socket
   has been quiet (SC5), because the function may still write after SIGTERM.

At start-up, nothing orders the two containers either. On a cold start, the first request can reach the function before
the sidecar is listening, and its spans are dropped and counted (CL4, CL5). This was measured with a Python probe in
place of the sidecar. [Decision 0004](decisions/0004-wait-for-sidecar-socket.md) proposes a fix, but it waits for a
re-test with the Go sidecar.

## Trace context

The context crosses Kafka as described in [CTX1–CTX3](plan.md#45-trace-context-propagation-ctx). We checked which header
carries it. For a Kafka message with a `traceparent` header, a KafkaSource delivered these HTTP headers to the function:

| HTTP header                 | Trace ID     | Parent span                                 |
|-----------------------------|--------------|---------------------------------------------|
| `Ce-Kafkaheadertraceparent` | Same as sent | Same as sent                                |
| `Traceparent`               | Same as sent | Different: a span that doesn't reach Jaeger |

A temporary version of `order-writer` that read `Ce-Kafkaheadertraceparent` first linked the parent correctly for 52 of
52 messages. These included one sent while `order-writer` was scaled to zero, and a burst of 50. The messages were sent
by hand with `kafka-console-producer.sh`. `order-writer` now reads the header this way, and `make smoke` checks the link
for an order sent through `order-api`.

The KafkaSource delivers a binary-mode CloudEvent. The HTTP body is the Kafka message value, and there is no
`Content-Type` header. FastAPI rejects such a body by default, so `order-writer` turns that check off.

## Demo pipeline

```text
k6 ──HTTP──▶ order-api ──▶ Kafka "orders" ──KafkaSource──▶ order-writer ──▶ PostgreSQL
```

1. `order-api` receives `POST /orders` with `{"item": "demo", "quantity": 1}`. `item` must not be empty and `quantity`
   must be at least 1, or it returns 422.
2. It assigns an order ID and publishes `{"order_id", "item", "quantity"}` to the `orders` topic. In traced modes, a
   `traceparent` Kafka header carries the context.
3. It waits for Kafka's acknowledgement, then returns 202 with `{"order_id", "trace_id"}`. The trace ID is empty in
   `none` mode. If Kafka doesn't acknowledge within 5 s, it returns 503.
4. `order-writer` inserts the order into the `orders` table with the trace ID, or NULL in `none` mode. A message that
   arrives twice still leaves one row.

The `orders` table is created by an init script in `deploy/platform/postgres/postgres.yaml`.

### Spans per order

In every traced mode, one order gives one trace with four spans:

| Span                       | Service        | Parent                              |
|----------------------------|----------------|-------------------------------------|
| `order-api.create_order`   | `order-api`    | The caller's `traceparent`, or none |
| `order-api.kafka_publish`  | `order-api`    | `order-api.create_order`            |
| `order-writer.store_order` | `order-writer` | `order-api.kafka_publish`           |
| `order-writer.db_insert`   | `order-writer` | `order-writer.store_order`          |

### Internal timers

Both functions serve Prometheus metrics on `/metrics`, on their HTTP port, in every mode (PL4, PL6). With
`make up-full`, the PodMonitor in `deploy/platform/monitoring/functions-monitor.yaml` scrapes them every 15 s.

| Metric                                                                            | What it measures                                                    |
|-----------------------------------------------------------------------------------|---------------------------------------------------------------------|
| `sltrace_execution_seconds{function="order-api"}` and `{function="order-writer"}` | The whole request handler, including its spans and their export     |
| `sltrace_kafka_publish_seconds`                                                   | `order-api` producing the order and waiting for the acknowledgement |

Both are histograms with the same buckets, defined in `functions/timers.py`. The buckets are fine below 3 ms (K1) and
reach 50 ms (K3). `_sum` divided by `_count` gives the exact mean. Requests that fail validation never reach the
handler, so they aren't timed.

## Components

| Part                | Technology                                      | Location                                               |
|---------------------|-------------------------------------------------|--------------------------------------------------------|
| Functions           | Python 3.13, FastAPI, uvicorn                   | `functions/`                                           |
| Tracing client      | Python, standard library only for `uds`         | `client/`                                              |
| Sidecar             | Go, OpenTelemetry Go OTLP/HTTP exporter client  | `sidecar/`                                             |
| Span contract       | One JSON span per Unix datagram                 | `docs/span-contract.md`, `contract/`                   |
| Cluster             | kind                                            | `deploy/cluster/`                                      |
| Serverless platform | Knative Serving with Kourier                    | `deploy/cluster/up.sh`                                 |
| Tracing modes       | One Kustomize overlay per mode on a shared base | `deploy/functions/`                                    |
| Event routing       | Knative Eventing, KafkaSource, Strimzi          | `deploy/platform/kafka/`, `deploy/functions/eventing/` |
| Database            | PostgreSQL                                      | `deploy/platform/postgres/`                            |
| Trace backend       | Jaeger, in-memory storage                       | `deploy/platform/jaeger/`                              |
| Metrics             | Prometheus, Grafana                             | `deploy/platform/monitoring/`                          |
| Load testing        | k6                                              | `experiments/`                                         |

The sidecar receives spans that are already finished, so it uses the OpenTelemetry Go SDK's OTLP client
(`otlptracehttp`) directly, rather than the SDK's tracer, which is for creating spans. The client sends protobuf over
HTTP to Jaeger's port 4318.

Versions are pinned in `deploy/versions.env`, and `make lint` checks that the files that can't read it match.

## Sidecar configuration

| Variable                      | default |
|-------------------------------|---------|
| SLTRACE_BATCH_SIZE            | 100     |
| SLTRACE_FLUSH_INTERVAL        | 15      |
| SLTRACE_BUFFER_CAPACITY       | 1000    |
| SLTRACE_RETRY_ATTEMPTS        | 2       |
| SLTRACE_RETRY_DELAY           | 100     |
| SLTRACE_SHUTDOWN_QUIET_PERIOD | 250     |

