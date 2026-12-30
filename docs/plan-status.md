# Plan status

The implementation status of every ID in the [technical plan](plan.md). Update a row in the same pull request that
changes it.

| Status      | Meaning                                                                   |
|-------------|---------------------------------------------------------------------------|
| Done        | Implemented as the plan describes, and tested where possible              |
| Skeleton    | A stub or partial version exists, with a `TODO(<ID>)` where the rest goes |
| Not started | Nothing exists yet                                                        |
| Open        | Needs a choice that the plan leaves to a workstream                       |

Last updated: 15 December 2026.

## Tracing client (CL), WS-client

| ID  | Status   | Where                                                         | Notes                                                                                                                                                                                                               |
|-----|----------|---------------------------------------------------------------|---------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------|
| CL1 | Done     | `client/src/sltrace/tracer.py`                                | Invalid or all-zero IDs start a new trace                                                                                                                                                                           |
| CL2 | Done     | `client/src/sltrace/tracer.py`                                | A span opened inside another nests under it in every mode. An explicit `traceparent` wins. The functions add their child spans in PL1, PL3 and PL4.                                                                 |
| CL3 | Done     | `client/src/sltrace/tracer.py`                                | Tested against `contract/examples/`                                                                                                                                                                                 |
| CL4 | Done     | `client/src/sltrace/tracer.py`                                |                                                                                                                                                                                                                     |
| CL5 | Skeleton | `Tracer.dropped`                                              | Counted but not reported anywhere                                                                                                                                                                                   |
| CL6 | Done     | `client/src/sltrace/tracer.py`, `client/src/sltrace/_otel.py` | All four modes are implemented. The OTel modes use SDK defaults, an always-on sampler and OTLP/HTTP. `make smoke` passes in both OTel modes.                                                                        |
| CL7 | Done     | `client/bench/send_path.py`                                   | Run by hand with `client/.venv/bin/python client/bench/send_path.py`. Prints p50, p99 and mean per span and for JSON encoding alone, and the per-request estimate against K1. Results are in R2 in `docs/risks.md`. |

## Helper sidecar (SC), WS-sidecar

| ID  | Status | Where                                                  | Notes                                                                                    |
|-----|--------|--------------------------------------------------------|------------------------------------------------------------------------------------------|
| SC1 | Done   | `sidecar/cmd/sidecar/main.go`                          | Reads the socket, but there is no buffer                                                 |
| SC2 | Done   | `sidecar/internal/otlp/`                               | OpenTelemetry Go `otlptracehttp` client                                                  |
| SC3 | Done   |                                                        | Each span is exported as it arrives                                                      |
| SC4 | Done   | `sidecar/internal/otlp/`                               | Retries are switched off until the policy is chosen                                      |
| SC5 | Done   |                                                        | Exits on SIGTERM without flushing                                                        |
| SC6 | Done   |                                                        |                                                                                          |
| SC7 | Done   | `sidecar/Dockerfile`, `deploy/functions/overlays/uds/` | Static binary on distroless, 64 MiB limit. The skeleton uses about 3 MB RSS at 30 req/s. |
| SC8 | Done   |                                                        | Only the socket path and endpoint are configurable                                       |

## Trace context (CTX)

| ID   | Status | Where                                                         | Notes                                                                                                                               |
|------|--------|---------------------------------------------------------------|-------------------------------------------------------------------------------------------------------------------------------------|
| CTX1 | Done   | `client/src/sltrace/tracer.py`, `functions/order-api/main.py` |                                                                                                                                     |
| CTX2 | Done   | `functions/order-api/main.py`                                 | The `order-api.kafka_publish` span's context goes in a `traceparent` Kafka header, in traced modes only                             |
| CTX3 | Done   | `functions/order-writer/main.py`                              | Reads `Ce-Kafkaheadertraceparent`, then `traceparent`. `make smoke` checks that each order's spans form one tree in all four modes. |

## Demo pipeline (PL), WS-pipeline

| ID  | Status | Where                                                                           | Notes                                                                                                                                                                                         |
|-----|--------|---------------------------------------------------------------------------------|-----------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------|
| PL1 | Done   | `functions/order-api/main.py`                                                   | Validates the order (422 if invalid), publishes it to `orders` and waits for the acknowledgement. Returns 202 with the order ID and trace ID, or 503 if Kafka doesn't acknowledge within 5 s. |
| PL2 | Done   | `deploy/functions/eventing/kafka-source.yaml`, `functions/order-writer/main.py` | `order-writer` parses the order from the CloudEvent body. KafkaSource sends no `Content-Type` header, so `order-writer` turns off FastAPI's strict content-type check.                        |
| PL3 | Done   | `functions/order-writer/main.py`, `deploy/platform/postgres/postgres.yaml`      | An init script in the Postgres manifest creates the `orders` table. A redelivered message leaves one row. PostgreSQL now comes with `make up-kafka`.                                          |
| PL4 | Done   | `functions/order-api/main.py`                                                   | Timed by `sltrace_kafka_publish_seconds` in every mode, and by the `order-api.kafka_publish` span in traced modes. Measurements are in R4 in `docs/risks.md`.                                 |
| PL5 | Done   | `scripts/smoke.py`                                                              | `make smoke` sends an order and checks for one database row and one connected trace. It passed in all four modes. Under the R4 load, 18,195 accepted orders gave 18,195 distinct rows.        |
| PL6 | Done   | `functions/timers.py`                                                           | `sltrace_execution_seconds{function}` on each function's `/metrics`, in every mode. A PodMonitor scrapes it with `make up-full`.                                                              |
| PL7 | Done   | `functions/`                                                                    | FastAPI on uvicorn, pinned in `functions/requirements.txt`                                                                                                                                    |

## Tracing modes (M)

| ID           | Status   | Where                                   | Notes                                                 |
|--------------|----------|-----------------------------------------|-------------------------------------------------------|
| M-none       | Done     | `deploy/functions/overlays/none/`       | Does no tracing work                                  |
| M-otel-sync  | Done     | `deploy/functions/overlays/otel-sync/`  | Spans from both functions reach Jaeger (`make smoke`) |
| M-otel-batch | Done     | `deploy/functions/overlays/otel-batch/` | Spans from both functions reach Jaeger (`make smoke`) |
| M-uds        | Skeleton | `deploy/functions/overlays/uds/`        | Works end to end with the sidecar skeleton            |

## Platform, build and deployment (PF), WS-platform

| ID   | Status      | Where                                                                        | Notes                                                                                                                                                                                                                                                                                           |
|------|-------------|------------------------------------------------------------------------------|-------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------|
| PF1  | Done        | `docs/span-contract.md`, `contract/examples/`                                | Both test suites read the examples                                                                                                                                                                                                                                                              |
| PF2  | Done        | `Makefile`, `functions/Dockerfile`, `sidecar/Dockerfile`                     |                                                                                                                                                                                                                                                                                                 |
| PF3  | Done        | `deploy/functions/`                                                          | The socket volume is an in-memory `emptyDir`                                                                                                                                                                                                                                                    |
| PF4  | Not started |                                                                              | Depends on SC8                                                                                                                                                                                                                                                                                  |
| PF5  | Done        | `Makefile`, `deploy/cluster/up.sh`, `scripts/smoke.py`                       | Cluster sizes: `up`, `up-kafka`, `up-full`                                                                                                                                                                                                                                                      |
| PF6  | Done        | `.github/workflows/ci.yml`, `scripts/validate-manifests.sh`                  | All four modes and the platform manifests are checked with kubeconform against the Kubernetes schemas and the custom resource schemas in `deploy/schemas/`. Also checks pinned versions and the WSL setup.                                                                                      |
| PF7  | Skeleton    | `deploy/versions.env`, `scripts/check-versions.sh`, `scripts/check-tools.sh` | Section 7 versions, the kind node's Kubernetes version and the host tools (kind, kubectl, helm, k6, kubeconform) are pinned in one file. `install-tools-linux.sh` installs the pinned Python, and `make test` uses it. The OpenTelemetry Python SDK is pinned.                                  |
| PF8  | Not started | `experiments/README.md`                                                      | Documented, not automated                                                                                                                                                                                                                                                                       |
| PF9  | Skeleton    | `deploy/platform/monitoring/`, `deploy/cluster/up.sh`                        | Knative autoscaler metrics, container CPU and memory, and the Grafana dashboard "Serverless tracing" are set up. The Knative metric names match the Knative 1.24 source. The functions' internal timers (PL4, PL6) are scraped, but not on the dashboard yet. Span counts wait for CL5 and SC6. |
| PF10 | Open        | `deploy/functions/base/`                                                     | Provisional target 1, burst capacity 0, set for every mode (decision 0003). The final choice is made at integration.                                                                                                                                                                            |

## KPIs (K) and experiments (E), WS-experiments

| ID | Status      | Where                          | Notes                                                            |
|----|-------------|--------------------------------|------------------------------------------------------------------|
| E1 | Skeleton    | `experiments/exp1-latency/`    | Constant-rate k6 script. No warm-up handling or repetitions yet. |
| E2 | Skeleton    | `experiments/exp2-scale-zero/` | Burst k6 script. No Jaeger counting yet.                         |
| E3 | Skeleton    | `experiments/exp3-resources/`  | Stepped open arrival-rate k6 script. No metric export yet.       |
| K1 | Not started |                                | Needs CL7 and PL6                                                |
| K2 | Not started |                                | Needs SC5 and the Jaeger counting script                         |
| K3 | Not started |                                | Needs CL6                                                        |
| K4 | Not started |                                | Needs CL6 and PL6                                                |
| K5 | Not started |                                | Needs PF9                                                        |
| K6 | Not started |                                | Needs PF9 and PF10                                               |
| K7 | Not started |                                | Needs PF9                                                        |

## Risks (R)

The status and findings for R1–R8 are in [risks.md](risks.md).
