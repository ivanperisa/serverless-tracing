# Plan status

The implementation status of every ID in the [technical plan](plan.md). Update a row in the same pull request that changes it.

| Status | Meaning |
|---|---|
| Done | Implemented as the plan describes, and tested where possible |
| Skeleton | A stub or partial version exists, with a `TODO(<ID>)` where the rest goes |
| Not started | Nothing exists yet |
| Open | Needs a choice that the plan leaves to a workstream |

Last updated: 1 January 2027.

## Tracing client (CL), WS-client

| ID | Status | Where | Notes |
|---|---|---|---|
| CL1 | Done | `client/src/sltrace/tracer.py` | Invalid or all-zero IDs start a new trace |
| CL2 | Done | `client/src/sltrace/tracer.py` | A span opened inside another nests under it in every mode. An explicit `traceparent` wins. The functions add their child spans in PL1, PL3 and PL4. |
| CL3 | Done | `client/src/sltrace/tracer.py` | Tested against `contract/examples/` |
| CL4 | Done | `client/src/sltrace/tracer.py` | A full socket no longer drops spans at once ([decision 0006](decisions/0006-client-resend-buffer.md)). |
| CL5 | Done | `client/src/sltrace/tracer.py` | In `uds` mode, the function logs `msg="client span counts" service=... dropped=N unavailable=N full=N resent=N` when it exits, also when nothing was dropped. The runners save these logs, and the analysis reports the counts. A function killed with SIGKILL (E2's crash case) can't log its count. |
| CL6 | Done | `client/src/sltrace/tracer.py`, `client/src/sltrace/_otel.py` | All four modes are implemented. The OTel modes use SDK defaults, an always-on sampler and OTLP/HTTP. `make smoke` passes in both OTel modes. |
| CL7 | Done | `client/bench/send_path.py` | E1 runs it in the functions' image. By hand: `client/.venv/bin/python client/bench/send_path.py`. Prints p50, p99 and mean per span and for JSON encoding alone, and the per-request estimate against K1. Results are in R2 in `docs/risks.md`. |

## Helper sidecar (SC), WS-sidecar

| ID | Status | Where | Notes |
|---|---|---|---|
| SC1 | Done | `sidecar/cmd/sidecar/main.go` | The reader and the exporter run in separate goroutines, with a bounded channel between them. While it is full, the reader waits, and the client drops and counts what the socket can't hold (CL5). |
| SC2 | Done | `sidecar/internal/otlp/` | OpenTelemetry Go `otlptracehttp` client |
| SC3 | Done | `sidecar/cmd/sidecar/main.go` | |
| SC4 | Done | `sidecar/cmd/sidecar/main.go` | The OTLP client's own retries stay off. The sidecar retries, then drops the batch and counts its spans. |
| SC5 | Done | `sidecar/cmd/sidecar/main.go` | Unit tests cover spans written after SIGTERM, also while the buffer is full. In the final runs of E2, the sidecars delivered every span in all three cases. R1's test with a request in flight used a stand-in for the sidecar. |
| SC6 | Done | `sidecar/cmd/sidecar/main.go` | At shutdown, the sidecar logs `msg="sidecar span counts" received=N exported=N dropped=N`. The runners save these logs, and the analysis compares the counts with the expected spans. |
| SC7 | Done | `sidecar/Dockerfile`, `deploy/functions/overlays/uds/` | Static binary on distroless, bounded buffer, 64 MiB limit. Peak RSS in the final runs was 8.1 MB (K5). |
| SC8 | Done | `sidecar/cmd/sidecar/main.go` | The variables and defaults are in [architecture.md](architecture.md#sidecar-settings). The trials on 30 December were the preliminary tests (plan section 3). The final runs used the defaults (decision 0007). `--sidecar-env` sets them for a test series. |

## Trace context (CTX)

| ID | Status | Where | Notes |
|---|---|---|---|
| CTX1 | Done | `client/src/sltrace/tracer.py`, `functions/order-api/main.py` | |
| CTX2 | Done | `functions/order-api/main.py` | The `order-api.kafka_publish` span's context goes in a `traceparent` Kafka header, in traced modes only |
| CTX3 | Done | `functions/order-writer/main.py` | Reads `Ce-Kafkaheadertraceparent`, then `traceparent`. `make smoke` checks that each order's spans form one tree in all four modes. |

## Demo pipeline (PL), WS-pipeline

| ID | Status | Where | Notes |
|---|---|---|---|
| PL1 | Done | `functions/order-api/main.py` | Validates the order (422 if invalid), publishes it to `orders` and waits for the acknowledgement. Returns 202 with the order ID and trace ID, or 503 if Kafka doesn't acknowledge within 5 s. |
| PL2 | Done | `deploy/functions/eventing/kafka-source.yaml`, `functions/order-writer/main.py` | `order-writer` parses the order from the CloudEvent body. KafkaSource sends no `Content-Type` header, so `order-writer` turns off FastAPI's strict content-type check. |
| PL3 | Done | `functions/order-writer/main.py`, `deploy/platform/postgres/postgres.yaml` | An init script in the Postgres manifest creates the `orders` table. A redelivered message leaves one row. PostgreSQL now comes with `make up-kafka`. |
| PL4 | Done | `functions/order-api/main.py` | Timed by `sltrace_kafka_publish_seconds` in every mode, and by the `order-api.kafka_publish` span in traced modes. Measurements are in R4 in `docs/risks.md`. |
| PL5 | Done | `scripts/smoke.py` | `make smoke` sends an order and checks for one database row and one connected trace. It passed in all four modes. Under the R4 load, 18,195 accepted orders gave 18,195 distinct rows. |
| PL6 | Done | `functions/timers.py` | `sltrace_execution_seconds{function}` on each function's `/metrics`, in every mode. A PodMonitor scrapes it with `make up-full`. |
| PL7 | Done | `functions/` | FastAPI on uvicorn, pinned in `functions/requirements.txt` |

## Tracing modes (M)

| ID | Status | Where | Notes |
|---|---|---|---|
| M-none | Done | `deploy/functions/overlays/none/` | Does no tracing work |
| M-otel-sync | Done | `deploy/functions/overlays/otel-sync/` | Spans from both functions reach Jaeger (`make smoke`) |
| M-otel-batch | Done | `deploy/functions/overlays/otel-batch/` | Spans from both functions reach Jaeger (`make smoke`) |
| M-uds | Done | `deploy/functions/overlays/uds/` | Spans from both functions reach Jaeger through the complete sidecar (`make smoke`) |

## Platform, build and deployment (PF), WS-platform

| ID | Status | Where | Notes |
|---|---|---|---|
| PF1 | Done | `docs/span-contract.md`, `contract/examples/` | Both test suites read the examples |
| PF2 | Done | `Makefile`, `functions/Dockerfile`, `sidecar/Dockerfile` | |
| PF3 | Done | `deploy/functions/` | The socket volume is an in-memory `emptyDir` |
| PF4 | Done | `sidecar/cmd/sidecar/main.go`, `experiments/exp2-scale-zero/run_e2.py` | See SC8. E2 sets the values per run. |
| PF5 | Done | `Makefile`, `deploy/cluster/up.sh`, `scripts/smoke.py` | Cluster sizes: `up`, `up-kafka`, `up-full` |
| PF6 | Done | `.github/workflows/ci.yml`, `scripts/validate-manifests.sh` | All four modes and the platform manifests are checked with kubeconform against the Kubernetes schemas and the custom resource schemas in `deploy/schemas/`. CI also runs the experiments' unit tests, and checks pinned versions and the WSL setup. |
| PF7 | Done | `deploy/versions.env`, `scripts/check-versions.sh`, `scripts/check-tools.sh` | Section 7 versions, the kind node's Kubernetes version and the host tools (kind, kubectl, helm, k6, kubeconform) are pinned in one file. `install-tools-linux.sh` installs the pinned Python, and `make test` uses it. The OpenTelemetry Python SDK is pinned. Only pytest and ruff, which the results don't depend on, have just a minimum version. The final runs used these versions, and we keep them for the report ([issue #13](https://github.com/ivanperisa/serverless-tracing/issues/13), closed). |
| PF8 | Done | `experiments/common.py` | Every experiment writes a `metadata.json` with the commit, machine, Docker memory and date. The final runs have one each. |
| PF9 | Skeleton | `deploy/platform/monitoring/`, `deploy/cluster/up.sh` | Knative autoscaler metrics, container CPU and memory, and the Grafana dashboard "Serverless tracing" are set up. The Knative metric names match the Knative 1.24 source. The functions' internal timers (PL4, PL6) are scraped, but not on the dashboard yet. The client's and the sidecar's span counts come from their shutdown logs, in every experiment (CL5, SC6). |
| PF10 | Done | `deploy/functions/base/` | Target 1 and burst capacity 0 for every mode (decision 0003). The final runs used them, with the `min-scale` and `max-scale` from decision 0007. Results are in R6. |

## KPIs (K) and experiments (E), WS-experiments

| ID | Status | Where | Notes |
|---|---|---|---|
| E1 | Done | `experiments/exp1-latency/`, `experiments/analysis/` | 48 final runs on 31 December. See the [final runs](../experiments/final-results/README.md). |
| E2 | Done | `experiments/exp2-scale-zero/`, `experiments/analysis/` | Three cases, the third from decision 0005. 27 final runs on 31 December. |
| E3 | Done | `experiments/exp3-resources/`, `experiments/analysis/` | 16 final runs at 10–150 req/s on 31 December, one of them repeated on 1 January. |
| K1 | Done | `experiments/analysis/analyze.py` | Met: `uds` adds 0.36–0.47 ms per order. Also reported without the Kafka publish (R5). |
| K2 | Done | `experiments/analysis/analyze.py` | Met: `uds` delivered 100 % of the spans in every case. |
| K3 | Done | `experiments/analysis/analyze.py` | Met: the p95 of `uds` is 44–46 % below `otel-sync`, and 2–4 % below `otel-batch`. |
| K4 | Done | `experiments/analysis/analyze.py` | Met: `uds` removes 93–95 % of the overhead of `otel-sync`. |
| K5 | Done | `experiments/analysis/analyze.py` | Met: at most 8.1 MB RSS per sidecar. All sidecars together used 22.8 millicores. |
| K6 | Done | `experiments/analysis/analyze.py` | Reported. `order-api` needed more than 1 pod only with `otel-sync` at 150 req/s, in 2 of 4 runs (R6). |
| K7 | Done | `experiments/analysis/analyze.py` | Reported. Over a whole run: `none` 138, `uds` 157, `otel-batch` 168 and `otel-sync` 171 GB·s per 100k requests. |

## Risks (R)

The status and findings for R1–R8 are in [risks.md](risks.md).
