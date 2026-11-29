# Shutdown-order test (risk R1)

When Knative removes a pod, its containers get SIGTERM in no fixed order ([R1](../../../docs/risks.md#r1-container-start-and-shutdown-order)). This test shows what that means for spans: whether the function can still write to the socket after SIGTERM, and how far apart the function and the sidecar receive the signal. The Sidecar workstream needs the answer for SC5.

The real function and sidecar aren't used. `probe.py` stands in for both, with the same container names, socket path and autoscaling settings:

- **function** sends a numbered datagram every 100 ms, and keeps sending for 20 s after SIGTERM. `GET /slow?seconds=N` keeps a request in flight.
- **sidecar** logs every datagram it receives, and keeps reading for 30 s after SIGTERM.

## Running it

It needs a cluster from `make up`.

```bash
make shutdown-test                          # Deletes the pod with a 15 s request in flight
make shutdown-test SCENARIO=scale-to-zero   # Lets Knative scale the pod to zero, about 2 minutes
```

Each run writes the container logs, the pod spec and a `summary.txt` to `results/`, which git ignores. The summary gives:

- the preStop hooks and grace period Knative put on each container
- when each container got SIGTERM and exited, relative to the moment termination was triggered
- whether the in-flight request finished, and whether that was before or after SIGTERM
- how many datagrams were sent and received, and how many of them after SIGTERM

Copy the findings into R1 in `docs/risks.md`.

## Start-up test

```bash
make startup-test                     # Cold starts as the functions start today
make startup-test WAIT_FOR_SOCKET=5   # The function opens its port only once the socket exists
```

Each run scales the probe to zero, sends one request, and reports how long it took and whether it reached the function before or after the sidecar was listening. A request that arrives before then would lose its spans. Decision 0004 is based on this test.

The probe stands in for both containers, so the result may not hold for the real function and Go sidecar. This test can't run with them: it compares log lines, and the real function must not log per request. The re-test at integration needs a different check, for example a cold-start request with a known trace ID, followed by a Jaeger query for that trace.

Times compare directly because the containers share the node's clock. The trigger time comes from the host, which shares that clock on Linux. On Docker Desktop it may be off by a few milliseconds.
