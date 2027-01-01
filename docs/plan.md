# Technical plan

This is our project proposal, *Reducing Latency and Cost in Serverless Tracing* (Group 20, 22 November 2026), written out as the specification for the code. It makes the same commitments as the submitted proposal and slides, and gives each one an ID that code, issues and pull requests can refer to. Changes since then are in [decisions/](decisions/README.md). Two small ones have no record: the Experiments workstream moved from 25 Nov – 17 Dec to 18 Dec – 3 Jan, so the trials of the experiments came after the integration instead of during it, and R8 is rated High/Low instead of Medium/Medium.

- **This file is the specification.** If the code disagrees with it, the code is wrong, unless a record in [decisions/](decisions/README.md) says otherwise.
- **It changes only when the team agrees.** Record the reason in a decision record, and update this file in the same pull request.
- **Progress on each ID** is tracked in [plan-status.md](plan-status.md). Findings about each risk are in [risks.md](risks.md).

## IDs

| Prefix | Meaning | Section |
|---|---|---|
| `RQ` | Research question | [2](#2-research-questions) |
| `US` | Intended usage stage | [3](#3-stakeholders-and-intended-usage) |
| `CL` | Tracing client requirement | [4.2](#42-tracing-client-cl) |
| `SC` | Helper sidecar requirement | [4.3](#43-helper-sidecar-sc) |
| `CTX` | Trace context propagation | [4.5](#45-trace-context-propagation-ctx) |
| `PL` | Demo pipeline requirement | [5](#5-demo-application-pl) |
| `M` | Tracing mode | [6](#6-tracing-modes-m) |
| `PF` | Platform, build and deployment requirement | [8](#8-implementation-and-deployment-pf) |
| `K` | KPI | [9](#9-kpis-k) |
| `E` | Experiment | [10](#10-experiments-e) |
| `R` | Risk | [11](#11-risks-and-mitigations-r) |
| `WS` | Workstream | [12](#12-work-plan-ws) |

## 1. Problem and objective

**Problem.** Standard tracing tools create, serialize and export spans inside the function. This can add up to 175 % latency [1], and short functions that run for only a few milliseconds suffer the most. On Knative, there are two further effects:

- **Extra replicas.** Synchronous export keeps each request running longer. Under overlapping load, this raises the concurrency that the Knative Pod Autoscaler (KPA) sees [2], so it may add replicas because of telemetry, not application logic.
- **Lost spans at scale-to-zero.** Knative removes idle pods [3]. If a function is still exporting buffered spans in the background when its pod is stopped, those spans are lost and traces are incomplete.

**Objective.** Build out-of-band tracing for self-hosted Knative. The function writes each span to a pod-local Unix domain socket, which should take well under 1 ms, and responds right away. A Go sidecar in the same pod reads the spans, buffers them, and exports them to Jaeger in OTLP batches. When Knative stops the pod, the sidecar catches SIGTERM and sends the remaining spans before it exits.

**Positioning.** The Datadog Lambda Extension also moves telemetry out of the function, but only on AWS Lambda [4]. The OpenTelemetry Collector is a general telemetry pipeline [5]. Our contribution is the combination of local UDS communication, asynchronous OTLP batching and a flush at scale-to-zero, in one small sidecar per Knative pod. Keep the sidecar small and specific: it is not a general-purpose collector.

## 2. Research questions

| ID | Topic | Question | Answered by |
|---|---|---|---|
| RQ1 | Latency | How much execution and response latency do we save by writing spans to a local UDS sidecar, compared with synchronous and background OpenTelemetry export? | E1 |
| RQ2 | Trace completeness | Does handling SIGTERM in the sidecar reduce trace loss during Knative scale-to-zero, compared with in-function export? | E2 |
| RQ3 | Resource trade-off | Do the latency gains outweigh the extra CPU and memory of running a sidecar in every pod? | E3 |

## 3. Stakeholders and intended usage

| Stakeholder | What they need from us |
|---|---|
| Serverless developers | End-to-end traces without export delay or lost spans |
| Platform and DevOps engineers | No scale-out caused by tracing, bounded sidecar cost, OTLP and Jaeger compatibility |
| Engineering managers and infrastructure owners | Lower CPU and memory spend from avoided replicas, with a small sidecar footprint |
| SREs (downstream) | Complete trace trees in Jaeger, including across scale-to-zero |

The Jaeger backend is never modified. Usage has three stages:

| ID | Stage | What happens |
|---|---|---|
| US1 | Development time | The developer imports the tracing client. Spans go to the local socket, not the network. |
| US2 | Deployment time | A Kustomize overlay adds the Go sidecar to the Knative service. The sidecar batches spans and exports them to Jaeger over OTLP. |
| US3 | Execution time | Functions write spans locally and return. The sidecar exports OTLP batches in the background, and flushes what is left when Knative scales the pod down, targeting at least 95 % complete traces. |

The sidecar's batch size, flush interval, buffer capacity and retry policy are chosen through preliminary testing, weighing export efficiency, trace completeness, memory use and latency. Once chosen, they stay fixed for all main experiments, so that the modes are comparable.

## 4. Architecture

### 4.1 Function pod

```text
                         One Knative pod
          ┌─────────────────────────────────────────────────────────────────┐
request ─▶│ queue-proxy ─▶ function container ──span──▶ spans.sock ──▶ sidecar │──OTLP batches──▶ Jaeger
          │  (Knative)     app + tracing client       shared emptyDir   (Go)  │
          │                                           medium: Memory          │
          └─────────────────────────────────────────────────────────────────┘
   on scale-down: SIGTERM to all containers
```

1. **Write and return.** The function writes each finished span to the socket and responds. There is no network I/O in the request path.
2. **Buffer and batch.** The sidecar reads the socket into a bounded buffer and exports OTLP batches to Jaeger, with retries.
3. **Flush on shutdown.** When the pod is scaled down, the sidecar keeps reading until the socket has been quiet for a short time, sends what is left, then exits.

A helper container next to the main one is a common container pattern [6, 7], and Knative supports it through multi-container pods [8].

### 4.2 Tracing client (CL)

A small Python library that the function imports.

| ID | Requirement |
|---|---|
| CL1 | Reads the trace context from the `traceparent` header of the incoming request [9], or starts a new trace if there is none. |
| CL2 | Measures spans for the function's work, for example a Kafka publish or a database insert. |
| CL3 | Writes each finished span as one JSON message to a datagram socket on a shared in-memory volume, so that one message is exactly one span. |
| CL4 | Sends without blocking. If the sidecar is unavailable, the span is dropped instead of slowing the request. If the socket is full, the span waits in a small bounded buffer that a background thread empties, and is dropped if that is full too ([decision 0006](decisions/0006-client-resend-buffer.md)). |
| CL5 | Counts dropped spans, so that experiments can report them. |
| CL6 | Implements all four tracing modes (section 6), selected by `SLTRACE_MODE`. |
| CL7 | The send path is benchmarked, including the time spent on JSON encoding. If JSON turns out too slow, switch to a binary format (R2). |

### 4.3 Helper sidecar (SC)

A separate Go container in the same pod.

| ID | Requirement |
|---|---|
| SC1 | Reads spans from the socket into a bounded in-memory buffer. |
| SC2 | Exports spans to Jaeger in OTLP format [10], which Jaeger accepts directly [11]. It uses the OpenTelemetry Go SDK's OTLP exporter [18], so we don't implement the protocol ourselves. |
| SC3 | Sends a batch when the buffer reaches a fixed number of spans or after a fixed time interval, whichever comes first. |
| SC4 | Retries a failed export a few times before dropping it. |
| SC5 | On SIGTERM, keeps reading the socket until it has been quiet for a short time, sends everything that is left, then exits (R1). |
| SC6 | Records span counts (received, exported and dropped) through metrics or shutdown logs. |
| SC7 | Stays small: a static Go binary on a distroless image, with a bounded buffer and a memory limit. Its overhead is measured in E3, against the KPI of < 40 MB RSS (K5). Sidecars have their own CPU and memory cost [12]. |
| SC8 | Batch size, flush interval, buffer capacity and retry policy are environment variables, so that they can change between runs without rebuilding the image. |

### 4.4 Knative queue-proxy

Knative adds the queue-proxy to every function pod. Every request passes through it, it reports request concurrency to the autoscaler, and it drains requests before shutdown. We don't change it.

### 4.5 Trace context propagation (CTX)

Each request has one trace ID, which must reach every function that handles the request.

| ID | Hop | How the context travels |
|---|---|---|
| CTX1 | Client to `order-api` | Standard W3C `traceparent` HTTP header [9] |
| CTX2 | `order-api` to Kafka | `traceparent` in the Kafka message headers [13] |
| CTX3 | Kafka to `order-writer` | KafkaSource delivers each message as a CloudEvent over HTTP and copies Kafka headers into CloudEvent extensions starting with `kafkaheader` [14]. `order-writer` reads the `Ce-Kafkaheadertraceparent` header first and falls back to `traceparent` if it is missing. |

The result is that the spans of both functions appear in Jaeger as one trace.

## 5. Demo application (PL)

A small order pipeline with two functions and a queue between them. The queue is deliberate, because passing trace context through a queue is a common place for traces to break.

```text
Kubernetes cluster (kind)
  k6 ──1. POST /orders──▶ [Pod A: queue-proxy ─▶ order-api ─3. spans─▶ sidecar] ──6. OTLP──▶ Jaeger
                                                     │ 2. order + traceparent
                                                     ▼
                                                   Kafka (Strimzi)
                                                     │ 4. KafkaSource, CloudEvent
                                                     ▼
                         [Pod B: queue-proxy ─▶ order-writer ─5. spans─▶ sidecar] ──6. OTLP──▶ Jaeger
                                                     │ 5. save
                                                     ▼
                                                 PostgreSQL           Prometheus + Grafana: all pods
```

The two functions are Knative services. Kafka, PostgreSQL, Jaeger, Prometheus and Grafana run as always-on pods.

| ID | Requirement |
|---|---|
| PL1 | `order-api` accepts `POST /orders`, starts a trace (CL1), publishes the order to a Kafka topic with the trace context in the message headers (CTX2), and returns `202 Accepted`. |
| PL2 | A KafkaSource delivers each message to `order-writer` as a CloudEvent over HTTP. If `order-writer` has no running pod, Knative starts one. `order-writer` stays a plain HTTP service with no Kafka code. |
| PL3 | `order-writer` continues the same trace (CTX3) and saves the order in PostgreSQL. |
| PL4 | The Kafka publish is timed separately (R4). |
| PL5 | Each order produces one trace in Jaeger and one row in the database. |
| PL6 | Both functions record their own execution duration with internal timers, for E1. |
| PL7 | Both functions are written in Python with FastAPI, and the function code is the same in every tracing mode. |

## 6. Tracing modes (M)

Both functions support four tracing modes, selected with one environment variable, `SLTRACE_MODE`.

| ID | `SLTRACE_MODE` | Behaviour |
|---|---|---|
| M-none | `none` | No tracing at all, the baseline. It shows the cost of the function alone. |
| M-otel-sync | `otel-sync` | OpenTelemetry Python SDK with a `SimpleSpanProcessor`: each span is exported before the request continues [15]. |
| M-otel-batch | `otel-batch` | OpenTelemetry Python SDK with a `BatchSpanProcessor`: spans are queued and exported from a background thread inside the function [15, 16]. |
| M-uds | `uds` | Our design: the client writes to the socket and the sidecar exports. |

Rules for every mode:

- The function code and the workload are the same in every run. Only `SLTRACE_MODE` and the Kustomize overlay change.
- `none` does no tracing work at all.
- A mode that isn't implemented yet stops at startup, so that it can't silently measure the wrong thing.
- `otel-batch` is included because it is the most common OpenTelemetry setup and doesn't block the request. That makes it the strongest alternative for RQ1, and, as in-function export that can lose buffered spans at shutdown, the main comparison for RQ2.

## 7. Technical stack

All of these are open source and run on a self-hosted cluster, so the project needs no commercial cloud services. Versions marked – are pinned before the final experiments.

| Part | Technology | Version |
|---|---|---|
| Cluster | Kubernetes, run locally with kind | kind 0.33.0, Kubernetes 1.37.0 |
| Serverless platform | Knative Serving, Kourier ingress | 1.24.0 |
| Event routing | Knative Eventing, KafkaSource | 1.24.0 |
| Message queue | Apache Kafka via Strimzi (KRaft, single node) | Strimzi 1.3.0 |
| Database | PostgreSQL | 17 |
| Functions and tracing client | Python, FastAPI | Python 3.13 |
| Helper sidecar | Go, OpenTelemetry Go SDK | Go 1.27 |
| Trace format and backend | OTLP, Jaeger | Jaeger 2.22.0 |
| Baseline tracing | OpenTelemetry Python SDK | – |
| Load testing | k6 | 2.3.0 |
| Resource metrics | Prometheus, Grafana (kube-prometheus-stack) | 92.16.1 |
| Build and deployment | Docker, Kustomize, Make, GitHub Actions | Host / CI |

Why each one was chosen:

- **kind** runs a full Kubernetes cluster in Docker [17]. Everyone can create the same cluster on a laptop in a few minutes and reset it easily. It is meant for development and testing, which is enough because we compare modes against each other rather than measuring production performance.
- **Knative Serving** provides scale-to-zero (the cause of the trace loss in RQ2), concurrency-based autoscaling [2] (how slow tracing can cause extra replicas in RQ3), and multi-container pods [8] (so we can add the sidecar without changing the platform).
- **Kourier** is the lightest ingress. A service mesh such as Istio would add its own proxy sidecar to every pod and distort the measurements.
- **Python and FastAPI** are common for serverless functions, FastAPI supports async handling with little code, and the OpenTelemetry Python SDK [15] runs in the same functions. This makes the baseline fair: the only difference between modes is how tracing is done.
- **Kafka and KafkaSource:** Kafka supports message headers [13] for the trace context, and KafkaSource [14] lets Knative scale `order-writer` from zero like any HTTP function. A single Strimzi node in KRaft mode gives a realistic queue boundary without the memory cost of a highly available cluster.
- **PostgreSQL** is simple and well known, and gives each trace a realistic database span. A single instance is enough.
- **Go for the sidecar:** a single static binary gives a small image and low memory use. Goroutines make it simple to read and export at the same time, the standard library handles Unix sockets and signals, and the official OpenTelemetry SDK has an OTLP exporter [18].
- **Unix datagram socket with JSON:** no network stack, so it is faster than local HTTP. A datagram socket keeps message boundaries, and a non-blocking send fails immediately instead of waiting. JSON is easy to debug but costs more CPU than a binary format (R2).
- **OTLP and Jaeger:** OTLP is the standard OpenTelemetry format [10], so the sidecar works with any OTLP backend. Jaeger accepts OTLP directly [11], so no collector is needed. Its UI shows whether a request forms one connected trace, and its query API lets us count spans for E2. One Jaeger instance with in-memory storage is enough.
- **k6** [19] reports p50, p90 and p95 latency, throughput and errors, and can script the load patterns of E1–E3.
- **Prometheus and Grafana** [20] record and chart CPU and memory per container, Knative request concurrency and replica counts.

## 8. Implementation and deployment (PF)

| ID | Requirement |
|---|---|
| PF1 | The span format between client and sidecar is a versioned contract with example messages. Both implementations are tested against the same examples, so that they can be developed in parallel. |
| PF2 | The functions and sidecar are built as Docker images and loaded directly into kind, so no image registry is needed. The sidecar is a static Go binary on a minimal distroless image. |
| PF3 | Both functions share one base manifest, which is the untraced baseline. Each tracing mode is a small Kustomize overlay on top of it. The `uds` overlay adds the sidecar container, the shared in-memory volume (`emptyDir` with `medium: Memory`), and resource limits for the sidecar. |
| PF4 | Settings such as batch size and flush interval are environment variables, so that they can change between runs without rebuilding images (SC8). |
| PF5 | A Makefile creates the cluster in three sizes to fit the available memory, builds and loads the images, deploys a chosen mode, and runs a smoke test that checks that spans from both functions reach Jaeger. |
| PF6 | CI runs the unit tests and linters for the client and sidecar on every pull request, and checks that the manifests for all four modes are valid. |
| PF7 | Pinned cluster and runtime versions (section 7) are kept in one configuration file. The remaining tool versions are locked before the final runs. |
| PF8 | Every final experiment run records the commit, machine, memory limit and date. |
| PF9 | Prometheus and Grafana track CPU and memory per container, Knative request concurrency and replica counts over the whole run. The client's and sidecar's span counts (CL5, SC6) are also recorded, through metrics or shutdown logs. |
| PF10 | Knative is configured with a lower per-pod concurrency target, so that scaling is observable at laptop request rates (R6). Knative and autoscaling settings are identical for every mode (R5). The target is 1, with a target burst capacity of 0 ([decision 0003](decisions/0003-autoscaling-target.md)). |

## 9. KPIs (K)

| ID | Type | KPI | Target | Measured in |
|---|---|---|---|---|
| K1 | Technical | In-function overhead of `uds` per request, across all spans and including JSON encoding | < 3 ms | E1 |
| K2 | Technical | Expected spans captured during Knative scale-down and termination | ≥ 95 % | E2 |
| K3 | Performance | `order-api` HTTP response latency compared with `otel-sync`, on workloads where `none` responds in under 50 ms, at comparable throughput | ≥ 10 % lower | E1 |
| K4 | Performance | Share of `otel-sync`'s in-function tracing overhead removed. Overhead is a mode's execution duration minus that of `none`. | ≥ 50 % | E1 |
| K5 | Resource | Sidecar memory, with its CPU use measured under load | < 40 MB RSS | E3 |
| K6 | Resource | Request concurrency, Knative replica counts, and total cluster CPU and memory, compared across modes under identical load | Comparison, no target | E3 |
| K7 | Cost | Normalized compute footprint in GB·s per 100,000 invocations | Comparison, no target | E3 |

Notes:

- **K3 against `otel-batch`:** the target is comparable response latency, meaning a p95 at most 10 % higher ([decision 0007](decisions/0007-experiment-settings.md)), while avoiding in-function background export and achieving higher trace completeness on forced scale-down (E2).
- **K6:** in a self-hosted cluster there is a net saving when the avoided replicas outweigh the sidecar's fixed per-pod CPU and memory.
- **K7:** integrate the total active memory of all running pods (function plus sidecar) over the measurement window, in GB·s, divide by the number of completed requests, and multiply by 100,000. `none` is the untraced lower bound, and `uds` is compared with `otel-sync` and `otel-batch`. Actual billed cost is outside the scope of the local evaluation.

## 10. Experiments (E)

All experiments run on a local kind cluster with the demo pipeline. Results come from one reference machine (R5).

### E1: in-function overhead and HTTP response latency (RQ1)

- **Modes:** `none`, `otel-sync`, `otel-batch`, `uds`.
- **Workload:** k6 sends constant-rate `POST /orders` to `order-api` at 10–50 req/s for 5 minutes. A warm-up period is discarded, and each mode is repeated several times, so that we can report the variation between runs.
- **Metrics:** UDS send time, execution duration of both functions (internal timers, PL6), and HTTP response latency at p50, p90 and p95 from k6. Throughput and error rate are recorded too, to show that the gains don't come at the cost of request processing.
- **KPIs:** K1, K3, K4.

### E2: trace completeness during scale-to-zero (RQ2)

- **Modes:** `otel-sync`, `otel-batch` and `uds`. `otel-batch` is the most relevant comparison, because it holds spans in memory inside the function.
- **Workload:** a short k6 burst creates pods, then traffic stops until Knative scales them to zero. This is repeated across several runs. For every traced mode, we also stop pods while spans are still pending, for example by configuring a longer batch flush delay (R3), and kill the function process while spans are pending ([decision 0005](decisions/0005-e2-crash-case.md)).
- **Metrics:** successful requests (from k6) and the number of spans they should produce. After waiting long enough for export, query Jaeger for the expected spans that arrived and the requests with complete traces. Report whether the function flushes the OpenTelemetry SDK on SIGTERM (R3).
- **Complete trace:** every span expected for one order, from both functions, has arrived in Jaeger.
- **Query timing:** Jaeger is queried only after every order has reached PostgreSQL and a fixed margin has passed, and each expected span is counted once (R7).
- **Results:** the span delivery rate, and request-level trace completeness.
- **KPIs:** K2, and the second part of K3.

### E3: resource consumption and autoscaling (RQ3)

- **Modes:** `none`, `otel-sync`, `otel-batch`, `uds`.
- **Workload:** a sustained, stepped, open arrival-rate load in k6 [24], so that slower requests raise concurrency. The steps are 10, 25, 50, 75, 100 and 150 req/s ([decision 0007](decisions/0007-experiment-settings.md)). It uses a reduced per-pod concurrency target (PF10). Workload and autoscaling settings are identical across modes.
- **Metrics:** in Prometheus and Grafana, the sidecar's RSS and CPU, the function containers' resource use, observed request concurrency, Knative's desired replica count, and the actual number of replicas over time.
- **Evaluation:** whether synchronous tracing increases execution time and, under overlapping load, concurrency and replica count. Whether the latency gains of `uds` justify the sidecar's resource cost. Report the sidecar's share of pod memory separately (R2). K7 is calculated from the same measurements.
- **KPIs:** K5, K6, K7.

## 11. Risks and mitigations (R)

| ID | Risk | Impact | Likelihood | Mitigation |
|---|---|---|---|---|
| R1 | **Container start and shutdown order.** At scale-down, the queue-proxy first lets in-flight requests finish [21]. After that, Kubernetes sends SIGTERM to the function and the sidecar in no fixed order [22]. Spans are lost if the sidecar exits while the function is still writing, or if they are written before the sidecar is listening. | High | Medium | The sidecar keeps reading after SIGTERM until the socket has been quiet for a short time (SC5), tested with a request still in flight. The client counts dropped spans (CL5), so loss while a pod starts is reported rather than hidden. |
| R2 | **Sidecar overhead under load.** The sidecar uses its own CPU and memory, and the client spends CPU on JSON encoding. Under heavy load, the sidecar could exceed 40 MB RSS or fall behind, so that the client drops spans. At low traffic, when no replicas are saved, `uds` uses more cluster memory than `none` or `otel-batch`. | Medium | High | Benchmark the send path and switch to a binary format if JSON is too slow (CL7). Run the sidecar with a bounded buffer and a memory limit (SC1, SC7). Report the sidecar's share of pod memory separately (E3). |
| R3 | **Baseline exporters lose less than expected.** Knative's request draining also gives in-function exporters time to finish, so they may lose few spans after a normal burst. | Medium | High | Also stop pods while spans are pending, for every mode (E2), and report whether the function flushes the OpenTelemetry SDK on SIGTERM. |
| R4 | **Kafka hides the tracing overhead.** If `order-api` waits for Kafka to acknowledge each message, the wait may be longer than the tracing overhead, and could push the baseline above the 50 ms limit of K3. | Medium | Medium | Time the Kafka publish separately (PL4). If it dominates the response time, `order-api` publishes without waiting for the acknowledgement. |
| R5 | **Measurement noise.** k6 runs on the same laptop as the cluster, and the competition between them varies between runs. Cold starts add delays, and for small deployments the Knative activator may stay in the request path [23]. Each can be as large as the differences measured for RQ1. | Medium | High | Run all final experiments on one reference machine with other applications closed, and use the same Knative settings for every mode. In E1, discard a warm-up period and repeat each mode several times. |
| R6 | **Autoscaler defaults hide the replica effect.** Knative targets about 70 concurrent requests per pod [23] and averages concurrency over 60 seconds [2]. A few milliseconds of tracing adds well under one concurrent request at laptop rates, so replicas may not change at all. | High | High | Use an open arrival-rate load in k6 [24] and a lower per-pod concurrency target in Knative, identical across modes (PF10). |
| R7 | **Late spans counted as lost.** KafkaSource sends the next message of a partition only after the previous one has been answered [14]. If `order-writer` is scaled to zero, every queued order waits for its cold start, and its spans reach Jaeger much later than those of `order-api`. | High | Medium | k6 counts the successful requests, which gives the expected traces. Query Jaeger only after every order has reached PostgreSQL and a fixed margin has passed, and count each expected span once (E2). |
| R8 | **Dependent workstreams.** The experiments can only run when the other four workstreams are done. | High | Low | The shared span contract (PF1) lets the client and sidecar be built in parallel. The 22 December integration milestone shows delays early enough to adjust January. Team members help a workstream that falls behind. |

## 12. Work plan (WS)

The four component workstreams start in parallel. The experiments workstream starts once they are done, so that its scripts are written against the finished components.

| ID | Workstream | Main tasks | Owner | Dates |
|---|---|---|---|---|
| WS-sidecar | Sidecar | Read spans from the socket, batch and retry OTLP exports, flush on SIGTERM once the socket is quiet, report span counts, and test shutdown with a request in flight. | Danil Gorlatov | 25 Nov – 17 Dec |
| WS-pipeline | Pipeline | Publish orders to Kafka with trace context and time the publish separately, and store each order in PostgreSQL. Read `Ce-Kafkaheadertraceparent` with `traceparent` as fallback, and check that each order gives one trace and one database row. | Juraj Povinec | 25 Nov – 17 Dec |
| WS-client | Client | Build the client that writes spans to the socket, implement the OpenTelemetry modes, keep the baseline free of tracing work, count dropped spans, and benchmark the send path. | Ivan Perisa | 25 Nov – 17 Dec |
| WS-platform | Platform | Automate the cluster setup, set up Prometheus and Grafana for span counts, RSS, CPU, concurrency and replicas, choose the autoscaler settings, and test the shutdown order with the Sidecar workstream. | Jonathan Maier | 25 Nov – 17 Dec |
| WS-experiments | Experiments | Define the expected spans per order and cold-start handling, and write the k6 and analysis scripts. | Ioana Salaru | 18 Dec – 3 Jan |
| WS-integration | Integration | Deploy each mode and check the full order path. | All | 18 – 22 Dec |
| WS-final-runs | Final runs | Run E1–E3 on the reference machine and record each run's setup (PF8). | Jonathan Maier (decision 0007) | 31 Dec |
| WS-report | Analysis and report | Evaluate the KPIs, answer RQ1–RQ3, prepare figures, and write and present the report. | All | 11 – 19 Jan |

Milestones: integration on **22 December**, optional prototype on **25 December**.

## References

1. A. Nõu, S. Talluri, A. Iosup, D. Bonetta. "Investigating performance overhead of distributed tracing in microservices and serverless systems." ICPE '25 Companion, pp. 162–166.
2. Knative. Knative Pod Autoscaler (KPA). <https://knative.dev/docs/serving/autoscaling/kpa-specific/>
3. Knative. Configuring scale to zero. <https://knative.dev/docs/serving/autoscaling/scale-to-zero/>
4. Datadog. Datadog Lambda Extension. <https://docs.datadoghq.com/serverless/libraries_integrations/extension/>
5. OpenTelemetry. Collector architecture. <https://opentelemetry.io/docs/collector/architecture/>
6. B. Burns, D. Oppenheimer. "Design patterns for container-based distributed systems." HotCloud '16.
7. Kubernetes. Sidecar containers. <https://kubernetes.io/docs/concepts/workloads/pods/sidecar-containers/>
8. Knative. Feature and extension flags. <https://knative.dev/docs/serving/configuration/feature-flags/>
9. W3C. Trace Context. <https://www.w3.org/TR/trace-context/>
10. OpenTelemetry. OTLP specification. <https://opentelemetry.io/docs/specs/otlp/>
11. Jaeger. Jaeger APIs. <https://www.jaegertracing.io/docs/latest/apis/>
12. X. Zhu et al. "Dissecting overheads of service mesh sidecars." SoCC '23, pp. 142–157.
13. Apache Kafka. KIP-82: Add record headers. <https://cwiki.apache.org/confluence/display/KAFKA/KIP-82+-+Add+Record+Headers>
14. Knative. Knative source for Apache Kafka. <https://knative.dev/docs/eventing/sources/kafka-source/>
15. OpenTelemetry. opentelemetry.sdk.trace.export. <https://opentelemetry-python.readthedocs.io/en/stable/sdk/trace.export.html>
16. OpenTelemetry. Working with fork process models. <https://opentelemetry-python.readthedocs.io/en/latest/examples/fork-process-model/README.html>
17. Kubernetes. kind. <https://kind.sigs.k8s.io/>
18. OpenTelemetry. OpenTelemetry Go: Exporters. <https://opentelemetry.io/docs/languages/go/exporters/>
19. Grafana Labs. Grafana k6 documentation. <https://grafana.com/docs/k6/latest/>
20. Prometheus. Overview. <https://prometheus.io/docs/introduction/overview/>
21. Knative. HTTP request flow. <https://knative.dev/docs/serving/request-flow/>
22. Kubernetes. Termination of pods. <https://kubernetes.io/docs/concepts/workloads/pods/pod-termination/>
23. Knative. Demystifying activator on the path. <https://knative.dev/blog/articles/demystifying-activator-on-path/>
24. Grafana Labs. Open and closed models. <https://grafana.com/docs/k6/latest/using-k6/scenarios/concepts/open-vs-closed/>
