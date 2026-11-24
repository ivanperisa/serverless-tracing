## What and why

<!-- What changed, and which plan IDs it serves (docs/plan.md), for example SC3 or K5. -->

## Plan

- [ ] This follows `docs/plan.md`, or a record in `docs/decisions/` explains the change, and the team agreed
- [ ] `docs/plan-status.md` is updated for the IDs this moves forward

## How it was tested

- [ ] `make test`
- [ ] `make lint`
- [ ] `make smoke`, if this touches the client, sidecar, functions or `deploy/`

## Could this change experiment results?

<!-- Anything affecting the hot path, resource limits or autoscaling. If yes, say which experiments (E1–E3) need re-running. -->

## Contract change?

- [ ] No
- [ ] Yes: `docs/span-contract.md`, `contract/examples/` and both implementations are updated
