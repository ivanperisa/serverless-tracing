# Reducing Latency and Cost in Serverless Tracing

Functions on Knative usually wait for trace data to be sent over the network before they respond. Here, a function writes each span to a Unix domain socket instead and responds right away. A Go sidecar in the same pod batches the spans, sends them to Jaeger, and flushes what is left when the pod shuts down.

We compare this with standard OpenTelemetry export on latency, trace completeness during scale-to-zero, and resource cost. See [architecture](docs/architecture.md).

## Status

This is a walking skeleton: a span travels from a function through the sidecar to Jaeger, but the real logic is not built yet. Look for `TODO` comments and the workstreams below. Read [open questions](docs/open-questions.md) before starting, because some of them affect the validity of our results.

## Quick start

First follow the [setup for your system](#setup). Then create a cluster, deploy the functions, and check that traces arrive:

```bash
make up
make build
make deploy
make smoke
```

Then open the Jaeger UI at <http://localhost:16686>. Run `make down` to delete the cluster, and `make help` to list every command.

`make up` installs only Knative Serving and Jaeger. Use `make up-full` for Eventing, Kafka, PostgreSQL, Prometheus and Grafana. It installs with 4 GB of Docker memory, but the cluster then becomes unstable: webhooks restart and pods stay `Pending`. Give Docker more, probably 8 GB, although no larger size has been tested yet.

**Not tested yet:** delivery of a Kafka message to `order-writer` through the KafkaSource. See [open question 3](docs/open-questions.md#3-trace-context-may-not-arrive-as-a-kafka-header).

Functions are served on port 8080 and routed by `Host` header:

```bash
curl -i -X POST -H 'Host: order-api.functions.knative.test' http://localhost:8080/orders
```

## Setup

You need Docker with at least 4 GB of memory, plus Go, kind, kubectl, helm, k6, Python 3 and make. Run `make check-tools` afterwards to confirm everything is found.

### macOS

Install [Docker Desktop](https://docs.docker.com/desktop/setup/install/mac-install/), then:

```bash
brew install go kind helm k6 kubectl
```

### Windows

The project runs inside WSL2, because it depends on `make` and bash. Running natively in PowerShell or CMD isn't supported.

1. In PowerShell, run `wsl --install -d Ubuntu-24.04`, then restart if asked.
2. Install [Docker Desktop](https://docs.docker.com/desktop/setup/install/windows-install/) with the WSL2 backend.
3. In Docker Desktop, open **Settings > Resources > WSL integration** and turn on Ubuntu-24.04.
4. In the Ubuntu terminal, clone the repo somewhere under `~`, not under `/mnt/c`, which is slower and can break file permissions.
5. From the repo folder, install the tools:

```bash
scripts/install-tools-linux.sh
```

Run every `make` command from the Ubuntu terminal. VS Code can edit the files through its WSL extension.

### Linux

Install [Docker Engine](https://docs.docker.com/engine/install/). On Ubuntu or Debian, install the tools with:

```bash
scripts/install-tools-linux.sh
```

### Docker memory

| System | How to change the limit |
|---|---|
| macOS | Docker Desktop: **Settings > Resources > Memory** |
| Windows | Set `memory=8GB` under `[wsl2]` in `%UserProfile%\.wslconfig`, then run `wsl --shutdown` in PowerShell |
| Linux | No limit by default: Docker can use all the machine's memory |

Leave at least 2 GB for your operating system.

## Tracing modes

Every experiment runs the same function code. Select the mode at deploy time, for example `make deploy MODE=none`.

| Mode | Behaviour | Status |
|---|---|---|
| `none` | No tracing, the baseline | Works |
| `otel-sync` | OpenTelemetry, blocks the request (`SimpleSpanProcessor`) | To do, exits at startup |
| `otel-batch` | OpenTelemetry, background thread (`BatchSpanProcessor`) | To do, exits at startup |
| `uds` | Socket and sidecar, our design | Works, with a stub sidecar |

## Workstreams

Each workstream owns a directory, so five people can work without blocking each other.

| Workstream | Directory | Builds | Owner |
|---|---|---|---|
| Tracing client | `client/` | OpenTelemetry modes, nested spans, overhead benchmark | TBD |
| Sidecar | `sidecar/` | Bounded buffer, batching, SIGTERM flush, retries, metrics | TBD |
| Demo pipeline | `functions/`, `deploy/functions/eventing/` | Kafka publish, CloudEvent handling, trace propagation, PostgreSQL | TBD |
| Platform and observability | `deploy/` | Dashboards, sidecar metrics scraping, autoscaler settings | TBD |
| Experiments and report | `experiments/` | Final k6 scenarios, experiment runs, analysis, KPI evaluation | TBD |

The client and sidecar meet at the [span contract](docs/span-contract.md). Changing it needs approval from both owners.

## Repository layout

```text
client/       Python tracing library
sidecar/      Go helper sidecar
contract/     Example spans tested by both client and sidecar
functions/    order-api and order-writer demo functions
deploy/       Cluster setup, platform components and Knative manifests
experiments/  k6 scripts, protocols and analysis
docs/         Architecture, span contract, decisions and open questions
scripts/      End-to-end smoke test
```

## Working together

- Branch from `main` and open a PR. CI must pass and one person must review.
- Run `make test lint` before pushing.
- Record decisions that affect others in `docs/decisions/`.
