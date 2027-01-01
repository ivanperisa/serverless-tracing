# Reducing Latency and Cost in Serverless Tracing

Functions on Knative usually wait for trace data to be sent over the network before they respond. Here, a function writes each span to a Unix domain socket and responds right away. A Go sidecar in the same pod batches the spans, sends them to Jaeger, and flushes what's left when the pod shuts down.

We compare this with standard OpenTelemetry export on latency, trace completeness during scale-to-zero, and resource cost.

The [technical plan](docs/plan.md) is the specification for everything in this repo. [plan-status.md](docs/plan-status.md) shows what is built so far.

**Status:** an order travels from `order-api` through Kafka to `order-writer` and PostgreSQL, and its spans reach Jaeger as one trace in every tracing mode. The sidecar exports spans in batches and flushes what's left on shutdown. The final experiment runs follow. See [Workstreams](#workstreams).

## Quick start

After [setup](#setup), create a cluster, deploy the functions, connect them through Kafka, and check that an order arrives:

```bash
make up-kafka
make build
make deploy
make deploy-eventing
make smoke
```

`make smoke` sends an order and checks that it gives one database row and one trace. It prints a link to the trace. You can also browse traces in the Jaeger UI at <http://localhost:16686>.

To send an order yourself:

```bash
curl -i -X POST -H 'Host: order-api.functions.knative.test' -H 'Content-Type: application/json' \
  -d '{"item": "demo", "quantity": 1}' http://localhost:8080/orders
```

The `make` targets and the experiment runners stop unless kubectl points to `kind-sltrace`, so that nothing lands on another cluster.

Run `make down` to delete the cluster, and `make help` to list every command.

## Cluster sizes

| Command | Installs | Docker memory |
|---|---|---|
| `make up` | Knative Serving, Jaeger | 4 GB |
| `make up-kafka` | Above, plus Eventing, Kafka and PostgreSQL | 4 GB, measured before PostgreSQL was added |
| `make up-full` | Above, plus Prometheus and Grafana | 6 GB; unstable at 4 GB |

The pipeline needs `make up-kafka` or `make up-full`. With `make up`, `order-api` answers 503 because there is no Kafka. After `make up-kafka` or `make up-full`, run `make deploy-eventing` to connect Kafka to `order-writer`. With `make up-full`, Grafana is at <http://localhost:3000> (username and password `admin`), and Prometheus also collects the functions' internal timers.

## Setup

You need Docker, Go, kind, kubectl, helm, k6, kubeconform, Python 3 and make. Run `make check-tools` to confirm everything is found.

### macOS

Install [Docker Desktop](https://docs.docker.com/desktop/setup/install/mac-install/), then:

```bash
brew install go kind helm k6 kubectl kubeconform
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

kind needs higher inotify limits than Ubuntu's defaults. Without them, kube-proxy crashes with "too many open files" and `make up` times out. Raise them permanently with:

```bash
printf 'fs.inotify.max_user_watches=524288\nfs.inotify.max_user_instances=512\n' \
  | sudo tee /etc/sysctl.d/99-kind.conf
sudo sysctl --system
```

`make check-tools` stops with this advice when the limits are too low.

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
| `otel-sync` | OpenTelemetry `SimpleSpanProcessor`, blocks the request | Works |
| `otel-batch` | OpenTelemetry `BatchSpanProcessor`, exports from a background thread | Works |
| `uds` | Socket and sidecar, our design | Works |

The plan describes the modes in [section 6](docs/plan.md#6-tracing-modes-m).

## Workstreams

Each workstream has an issue with a map of its part of the system, a first task, and a finish line. The [interactive map](https://ivanperisa.github.io/serverless-tracing-map/) shows how they all connect. Tasks and dates come from the [work plan](docs/plan.md#12-work-plan-ws).

| Workstream | Plan IDs | Directory | Owner | Dates | Issue |
|---|---|---|---|---|---|
| Sidecar | SC | `sidecar/` | Danil Gorlatov | 25 Nov – 17 Dec | [#1](https://github.com/ivanperisa/serverless-tracing/issues/1) |
| Pipeline | PL, CTX | `functions/`, `deploy/functions/eventing/` | Juraj Povinec | 25 Nov – 17 Dec | [#2](https://github.com/ivanperisa/serverless-tracing/issues/2) |
| Client | CL, M | `client/` | Ivan Perisa | 25 Nov – 17 Dec | [#3](https://github.com/ivanperisa/serverless-tracing/issues/3) |
| Platform | PF | `deploy/`, `scripts/`, `Makefile` | Jonathan Maier | 25 Nov – 17 Dec | [#4](https://github.com/ivanperisa/serverless-tracing/issues/4) |
| Experiments | E, K | `experiments/` | Ioana Salaru | 18 Dec – 3 Jan | [#5](https://github.com/ivanperisa/serverless-tracing/issues/5) |

The integration milestone is 22 December. The [final runs](experiments/final-results/README.md) were done on 31 December. The analysis and report are planned for 11–19 January.

Before you start, read the [risks](docs/risks.md), because some of them affect the validity of our results.

## Documentation

- [Technical plan](docs/plan.md): the specification, with an ID for every requirement, KPI, experiment and risk
- [Plan status](docs/plan-status.md): what is built for each ID
- [Risks](docs/risks.md): what we have learned about each risk
- [Architecture](docs/architecture.md)
- [Span contract](docs/span-contract.md): the format shared by the client and sidecar. Changing it needs approval from both owners.
- [Decisions](docs/decisions/README.md)
- [Experiments](experiments/README.md)

## Working together

- Branch from `main` and open a PR. CI must pass and one person must review.
- Run `make test lint` before pushing.
- Refer to plan IDs in TODOs, commits and PRs, for example `TODO(SC3)`, and update [plan-status.md](docs/plan-status.md) when you move one forward.
- Record decisions that affect other workstreams in `docs/decisions/`. A change that departs from the plan needs one, and needs the team's agreement.
- Coding agents read [AGENTS.md](AGENTS.md). `CLAUDE.md` imports it.
