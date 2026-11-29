# 0004: The function waits for the sidecar's socket before serving

Status: Proposed, on hold. The start-up test used a Python stand-in for both the function and the sidecar. The real function starts slower and the Go sidecar faster, so the race may not happen with them. Re-test with the real function and Go sidecar at integration on 22 December, then decide with the Client and Sidecar workstreams.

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

## Decision

In `uds` mode, the tracing client waits at start-up until the socket exists, for at most a few seconds, before the function starts serving. If the socket doesn't appear in time, the function starts anyway and the client counts dropped spans as before (CL4, CL5). Nothing changes in the request path.

Because `from_env()` runs when the function module is imported, before uvicorn opens the port, the wait can live in the client and the function code stays the same (PL7).

## Consequences

- Spans of the first request after a cold start are no longer lost, which matters for E2 and K2.
- Only `uds` mode waits. The baseline modes don't depend on the sidecar.
- Shutdown still needs SC5: the sidecar keeps reading after SIGTERM until the socket is quiet. Native sidecars would fix that too, if a later Knative version supports them.
- If accepted, add this to the plan as a client requirement, and check the client with `make startup-test`.
