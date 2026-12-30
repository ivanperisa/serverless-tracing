# 0006: The client keeps spans briefly when the socket is full

Status: Proposed. Changes CL4 in the plan, so the team has to agree.

## Context

CL4 says that a span is dropped when the sidecar's buffer is full. In practice, the socket's own queue fills up first. Its length is `net.unix.max_dgram_qlen`, which is 10 in a new network namespace, so in every pod. On many hosts it is 512, which is why tests outside a container didn't show the problem.

With 10 slots, the client drops spans whenever the sidecar isn't scheduled for a few milliseconds during a burst. On 30 December, we ran the real `order-api` and the Go sidecar in local containers that imitate a pod: a queue of 10, the CPU shares of our manifests, a mock Kafka, and E2's `burst.js` with 200 requests from 20 users. The machine was an 8-core Linux laptop.

| Setup | Spans dropped by the client |
|---|---|
| Idle CPU, 6 bursts | 0 of 2,400 |
| 10 processes competing for the CPU, 10 bursts | 298 of 4,000 |
| Same, with the socket's queue at 512, 3 bursts | 0 of 1,200 |
| Same, with the sidecar's CPU share raised to the function's, 3 bursts | 13 of 1,200 |

E2 starts up to 10 pods at once, so its CPU is busy. The loss would count against K2, although it has nothing to do with shutdown. We can't raise the queue length from our manifests, and more CPU for the sidecar only helps a little.

## Decision

The request still makes one non-blocking send. If the queue is full, the client puts the encoded span into a buffer of at most 1,000 spans, and a background thread sends it as soon as the socket has room. If that buffer is full too, or the socket stays full for 1 s, the span is dropped and counted. If the sidecar isn't there, the span is dropped at once, as before.

When the function exits, the client waits up to 2 s for the buffer to empty. It then logs how many spans it dropped because the sidecar was `unavailable` or because everything was `full`, and how many it `resent`.

## Consequences

- With the same 10 bursts under CPU load, the client dropped 0 of 4,000 spans. It resent 351.
- Requests still never wait for the sidecar. Without a full queue, the send path is the same as before.
- Spans in the buffer are lost if the function is killed. They usually stay there for milliseconds, while `otel-batch` holds its spans for 5 s by default.
- The report has to describe the buffer, because the proposal says that such spans are dropped.
- `unavailable` shows spans lost before the sidecar was listening, which decision 0004 needs.
