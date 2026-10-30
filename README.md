# Reducing Latency and Cost in Serverless Tracing

Functions on Knative usually wait for trace data to be sent over the network before they respond. Here, a function writes each span to a Unix domain socket and responds right away. A Go sidecar in the same pod batches the spans, sends them to Jaeger, and flushes what's left when the pod shuts down.

We compare this with standard OpenTelemetry export on latency, trace completeness during scale-to-zero, and resource cost.

**Status:** this is a working base layer. A span travels from a function through the sidecar to Jaeger, and Kafka delivers messages to `order-writer`, but most of the real logic isn't built yet. See [Workstreams](#workstreams).

## Quick start

After [setup](#setup), create a cluster, deploy the functions, and check that traces arrive:

```bash
make up
make build
make deploy
make smoke
```

`make smoke` prints a link to the trace. You can also browse traces in the Jaeger UI at <http://localhost:16686>.

To send a request yourself:

```bash
curl -i -X POST -H 'Host: order-api.functions.knative.test' http://localhost:8080/orders
```

Run `make down` to delete the cluster, and `make help` to list every command.

## Cluster sizes

| Command | Installs | Docker memory |
|---|---|---|
| `make up` | Knative Serving, Jaeger | 4 GB |
| `make up-kafka` | Above, plus Eventing and Kafka | 4 GB |
| `make up-full` | Above, plus PostgreSQL, Prometheus and Grafana | 6 GB; unstable at 4 GB |

After `make up-kafka` or `make up-full`, run `make deploy-eventing` to connect Kafka to `order-writer`. With `make up-full`, Grafana is at <http://localhost:3000> (username and password `admin`).

## Setup

You need Docker, Go, kind, kubectl, helm, k6, Python 3 and make. Run `make check-tools` to confirm everything is found.

### macOS

Install [Docker Desktop](https://docs.docker.com/desktop/setup/install/mac-install/), then:

```bash
brew install go kind helm k6 kubectl
```

### Windows

The project runs inside WSL2, because it depends on `make` and bash. PowerShell and CMD aren't supported.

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

### Changing Docker's memory

| System | How |
|---|---|
| macOS | Docker Desktop: **Settings > Resources > Memory** |
| Windows | Set `memory=6GB` under `[wsl2]` in `%UserProfile%\.wslconfig`, then run `wsl --shutdown` in PowerShell |
| Linux | Nothing to change: Docker can use all the machine's memory by default |

Leave at least 2 GB for your operating system.

## Tracing modes

Every experiment runs the same function code. Choose the mode at deploy time, for example `make deploy MODE=none`.

| Mode | Behaviour | Status |
|---|---|---|
| `none` | No tracing, the baseline | Works |
| `otel-sync` | OpenTelemetry, blocks the request | Not built: exits at startup |
| `otel-batch` | OpenTelemetry, exports in the background | Not built: exits at startup |
| `uds` | Socket and sidecar, our design | Works, with a stub sidecar |

## Workstreams

Each workstream has an issue with a map of its part of the system, a first task, and a finish line. The [interactive map](https://ivanperisa.github.io/serverless-tracing-map/) shows how they all connect.

| Workstream | Directory | Issue |
|---|---|---|
| Sidecar | `sidecar/` | [#1](https://github.com/ivanperisa/serverless-tracing/issues/1) |
| Pipeline | `functions/`, `deploy/functions/eventing/` | [#2](https://github.com/ivanperisa/serverless-tracing/issues/2) |
| Client | `client/` | [#3](https://github.com/ivanperisa/serverless-tracing/issues/3) |
| Platform | `deploy/` | [#4](https://github.com/ivanperisa/serverless-tracing/issues/4) |
| Experiments | `experiments/` | [#5](https://github.com/ivanperisa/serverless-tracing/issues/5) |

Before you start, read the [open questions](docs/open-questions.md), because some of them affect the validity of our results.

## Documentation

- [Architecture](docs/architecture.md)
- [Span contract](docs/span-contract.md): the format shared by the client and sidecar. Changing it needs approval from both owners.
- [Decisions](docs/decisions/README.md)
- [Experiments](experiments/README.md)

## Working together

- Branch from `main` and open a PR. CI must pass and one person must review.
- Run `make test lint` before pushing.
- Record decisions that affect other workstreams in `docs/decisions/`.
