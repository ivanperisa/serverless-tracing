"""Function A (order-api): receives an order over HTTP and publishes it to Kafka.

Requirements: docs/plan.md, section 5 (PL1, PL4, PL6) and section 4.5 (CTX1, CTX2).

TODO(PL1): publish the order to the "orders" Kafka topic.
TODO(CTX2): put span.traceparent in the Kafka message headers.
TODO(PL4): time the Kafka publish separately (risk R4).
TODO(PL6): record the function's execution duration for Experiment 1.
"""

import os

import uvicorn
from fastapi import FastAPI, Request

from sltrace import from_env

# Fails at startup if SLTRACE_MODE names a mode that isn't implemented yet.
tracer = from_env("order-api")
app = FastAPI()


# A plain `def` handler runs in FastAPI's thread pool. A span export that blocks
# (otel-sync) then delays only its own request, not the whole event loop.
@app.post("/orders", status_code=202)
def create_order(request: Request) -> dict[str, str]:
    with tracer.span("order-api.create_order", request.headers.get("traceparent")) as span:
        pass  # TODO(PL1): publish to Kafka here.
    return {"trace_id": span.trace_id}


if __name__ == "__main__":
    # No access log: per-request logging would distort the latency measurements.
    # uvicorn handles SIGTERM itself, so the pod stops promptly.
    uvicorn.run(app, host="0.0.0.0", port=int(os.environ.get("PORT", "8080")), access_log=False)
