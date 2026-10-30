# 0001: Send one JSON span per Unix datagram

Status: Proposed

## Context

The client must hand spans to the sidecar in well under 3 ms, and must never block a request if the sidecar is missing or slow.

## Decision

Use a `SOCK_DGRAM` Unix socket in non-blocking mode, with one JSON-encoded span per datagram.

## Consequences

- There is no connection to manage and no message framing to write.
- A send fails immediately when the sidecar is missing or its queue is full, which gives us "drop, don't block" with little code.
- Spans sent before the sidecar starts listening are lost. Experiments should wait until pods are ready or account for this.
- JSON costs more CPU than a binary format. It is easy to debug, so we start here. If the client benchmark shows serialization matters, compare it with a binary format and bump `v`.
