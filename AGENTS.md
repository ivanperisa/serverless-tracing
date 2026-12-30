# Instructions for coding agents

This repository holds out-of-band tracing for Knative. A Python function writes each span to a Unix domain socket and responds, and a Go sidecar in the same pod exports the spans to Jaeger in batches and flushes them on shutdown. The [README](README.md) covers setup.

## The plan is the specification

[docs/plan.md](docs/plan.md) is the team's technical plan. Every commitment in it has an ID, such as `SC5` (sidecar requirement), `K1` (KPI) or `R6` (risk). The table at the top of the plan lists the prefixes.

1. **Before you change code,** read the plan sections for the IDs your task touches, and check their rows in [docs/plan-status.md](docs/plan-status.md).
2. **Implement what the plan says.** If a task or request would contradict the plan, stop and say which ID it contradicts. Don't work around it silently.
3. **Propose better approaches.** The plan was written before the code, so parts of it may not fit reality or may have a better solution. When you find one, back it up with evidence, such as a test on the cluster or a measurement, and propose it as a decision record with the status Proposed. Keep following the plan until the team accepts it.
4. **The plan changes only by team decision.** That needs a record in [docs/decisions/](docs/decisions/README.md) and an update to `docs/plan.md` in the same pull request. Don't edit the plan to match the code.
5. **Keep the status current.** When a change moves an ID forward, update its row in `docs/plan-status.md` in the same change. When you learn something about a risk, add it to [docs/risks.md](docs/risks.md).
6. **Refer to IDs** in TODO comments (`TODO(SC3): ...`), commit messages and pull request descriptions.

## Rules that protect the results

Breaking one of these makes experiment results invalid, even if the tests still pass.

- **`none` does no tracing work:** no clock reads, ID generation, JSON or socket calls (M-none).
- **In `uds` mode, nothing in the request path waits for the sidecar or the network.** If the socket is full, a background thread sends the span later. A span that can't be sent is counted and dropped (CL4, CL5, [decision 0006](docs/decisions/0006-client-resend-buffer.md)).
- **A mode that isn't implemented fails at startup.** Never fall back to another mode (section 6 of the plan).
- **Function code is the same in every mode.** Modes differ only in `SLTRACE_MODE` and their Kustomize overlay (PL7, PF3).
- **Knative, autoscaling and resource settings are identical for every mode.** Put them in `deploy/functions/base/`, never in a single overlay (PF10, R5, R6).
- **No per-request logging in the functions,** because it distorts latency.
- **The span contract** ([docs/span-contract.md](docs/span-contract.md)) changes only together with `contract/examples/` and both implementations, and needs approval from the client and sidecar owners (PF1).
- **Versions are pinned in [deploy/versions.env](deploy/versions.env).** Files that can't read it must match it, and `make lint` checks this (PF7).
- **Sidecar settings that experiments tune** (batch size, flush interval, buffer capacity, retries) are environment variables, not constants (SC8, PF4).

## Where things are

| Workstream | Plan IDs | Code | Owner | Issue |
|---|---|---|---|---|
| Sidecar | SC | `sidecar/` | Danil Gorlatov (@bookwormowl) | [#1](https://github.com/ivanperisa/serverless-tracing/issues/1) |
| Pipeline | PL, CTX | `functions/`, `deploy/functions/eventing/` | Juraj Povinec (@ilikejuraj) | [#2](https://github.com/ivanperisa/serverless-tracing/issues/2) |
| Client | CL, M | `client/` | Ivan Perisa (@ivanperisa) | [#3](https://github.com/ivanperisa/serverless-tracing/issues/3) |
| Platform | PF | `deploy/`, `scripts/`, `Makefile` | Jonathan Maier (@jonnyCap) | [#4](https://github.com/ivanperisa/serverless-tracing/issues/4) |
| Experiments | E, K | `experiments/` | Ioana Salaru (@salaruioana) | [#5](https://github.com/ivanperisa/serverless-tracing/issues/5) |

The other docs:

- [docs/architecture.md](docs/architecture.md) describes how the code implements the plan.
- [docs/span-contract.md](docs/span-contract.md) is the wire format between the client and the sidecar.
- [experiments/](experiments/README.md) holds the experiment protocols and k6 scripts.

## Commands

```bash
make test lint                      # Run before every commit; CI runs the same checks
make up-kafka && make build && make deploy MODE=uds && make deploy-eventing && make smoke
make help                           # Lists every target
```

The Go toolchain version comes from `sidecar/go.mod`. With the default `GOTOOLCHAIN=auto`, an older local Go downloads it automatically.
