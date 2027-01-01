# 0004: The function waits for the sidecar's socket before serving

Status: Rejected. No span was lost at start-up in the final runs of E2 (see [Re-test](#re-test-with-the-real-containers)), so the wait isn't needed. The sections below the re-test describe the proposal.

## Context

The shutdown and start-up tests in `deploy/tests/shutdown/` showed two problems with running the sidecar as a normal second container (R1):

- **Start-up:** on a cold start, the first request reached the function 59–108 ms **before** the sidecar was listening, in all 6 runs. Its spans would be lost. With scale-to-zero, this happens to the first request after every idle period, which E2 depends on.
- **Shutdown:** the function and the sidecar get SIGTERM at the same moment, so the sidecar has to keep reading afterwards (SC5).

We tried three fixes on Knative 1.24:

| Approach | Result |
|---|---|
| Native sidecar: an init container with `restartPolicy: Always`, which Kubernetes starts before and stops after the main container | Not possible: Knative's webhook rejects `restartPolicy` on any container, and no feature flag allows it |
| Readiness probe on the sidecar, with the `multi-container-probing` flag | Accepted, but no effect: on a cold start, the activator routes as soon as the queue-proxy reports the function ready, so the first request still came 61–108 ms too early |
| The function opens its HTTP port only once the socket exists | Fixed: the first request came 36–59 ms **after** the sidecar was listening in all 4 runs, and cold starts weren't slower (1.4–2.1 s with and without) |

## Re-test with the real containers

On 30 December, one repetition of E2 ran on Jonathan's laptop with the real functions and the Go sidecar. Each of the three cases began with a burst of 20 orders after both functions had scaled to zero.

| Case | `uds` pods started from zero | Spans the sidecars received | Client's `unavailable` count |
|---|---|---|---|
| scale-to-zero | 7 | 80 of 80 | 0 |
| pending | 7 | 80 of 80 | 0 |
| crash | 7 | 80 of 80 | Unknown, because the functions were killed |

So no span was lost at start-up. This is one machine and one run per case, and it doesn't show how close the race was. The recommendation was to reject the wait if the final runs also lost nothing: `unavailable` had to be 0 in E2's first two cases, and the sidecars had to receive every span in the crash case.

The final runs on 31 December met both conditions, with 3 runs per case and bursts of 200 orders:

| Case | `uds` pods started from zero | Spans the sidecars received | Client's `unavailable` count |
|---|---|---|---|
| scale-to-zero | 21 | 2,400 of 2,400 | 0 |
| pending | 21 | 2,400 of 2,400 | 0 |
| crash | 21 | 2,400 of 2,400 | Unknown, because the functions were killed |

This still holds only for our machine and containers. On another machine, or with a function that starts faster, the first spans could be lost. The client would count them as `unavailable`.

## Decision

In `uds` mode, the tracing client waits at start-up until the socket exists, for at most a few seconds, before the function starts serving. If the socket doesn't appear in time, the function starts anyway and the client counts dropped spans as before (CL4, CL5). Nothing changes in the request path.

Because `from_env()` runs when the function module is imported, before uvicorn opens the port, the wait can live in the client and the function code stays the same (PL7).

## Consequences

- Spans of the first request after a cold start are no longer lost, which matters for E2 and K2.
- Only `uds` mode waits. The baseline modes don't depend on the sidecar.
- Shutdown still needs SC5: the sidecar keeps reading after SIGTERM until the socket is quiet. Native sidecars would fix that too, if a later Knative version supports them.
- If accepted, add this to the plan as a client requirement, and check the client with `make startup-test`.
