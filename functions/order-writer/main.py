"""Function B (order-writer): triggered by a Kafka message, stores the order in PostgreSQL.

Requirements: docs/plan.md, section 5 (PL2, PL3, PL6) and section 4.5 (CTX3).

TODO(PL2): parse the CloudEvent that KafkaSource delivers.
TODO(CTX3): read Ce-Kafkaheadertraceparent first, then fall back to traceparent.
TODO(PL3): store the order in PostgreSQL.
TODO(PL6): record the function's execution duration for Experiment 1.
"""

import os

import uvicorn
from fastapi import FastAPI, Request

from sltrace import from_env

# Fails at startup if SLTRACE_MODE names a mode that isn't implemented yet.
tracer = from_env("order-writer")
app = FastAPI()


# A plain `def` handler runs in FastAPI's thread pool. A span export that blocks
# (otel-sync) then delays only its own request, not the whole event loop.
@app.post("/", status_code=202)
def store_order(request: Request) -> dict[str, str]:
    # TODO(CTX3): this reads only traceparent, so traces break after Kafka.
    with tracer.span("order-writer.store_order", request.headers.get("traceparent")) as span:
        pass  # TODO(PL3): insert into PostgreSQL here.
    return {"trace_id": span.trace_id}


if __name__ == "__main__":
    # No access log: per-request logging would distort the latency measurements.
    # uvicorn handles SIGTERM itself, so the pod stops promptly.
    uvicorn.run(app, host="0.0.0.0", port=int(os.environ.get("PORT", "8080")), access_log=False)
