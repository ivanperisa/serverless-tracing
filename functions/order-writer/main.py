"""Function B (order-writer): triggered by a Kafka message, stores the order in PostgreSQL.

Requirements: docs/plan.md, section 5 (PL2, PL3, PL6) and section 4.5 (CTX3).
"""

import os

import timers
import uvicorn
from fastapi import FastAPI, Request
from orders import PublishedOrder
from psycopg_pool import ConnectionPool

from sltrace import from_env

INSERT = (
    "INSERT INTO orders (order_id, item, quantity, trace_id) VALUES (%s, %s, %s, %s)"
    " ON CONFLICT (order_id) DO NOTHING"
)

tracer = from_env("order-writer")
# KafkaSource sends no Content-Type header, which FastAPI's default rejects.
app = FastAPI(strict_content_type=False)
app.include_router(timers.router)
# Connection settings come from the PG* environment variables. Knative may run
# many pods and PostgreSQL allows 100 connections, so an idle pod holds only one.
pool = ConnectionPool("", min_size=1, max_size=4, open=True)


# A plain `def` handler runs in FastAPI's thread pool. A span export that blocks
# (otel-sync) then delays only its own request, not the whole event loop.
@app.post("/", status_code=202)
def store_order(
    # KafkaSource delivers binary-mode CloudEvents: the body is the Kafka value,
    # and Kafka headers arrive as Ce-Kafkaheader<name> (PL2).
    order: PublishedOrder,
    request: Request,
) -> dict[str, str]:
    with timers.EXECUTION.labels(function="order-writer").time():
        # KafkaSource's own traceparent names a parent span that never reaches Jaeger (CTX3).
        traceparent = request.headers.get("ce-kafkaheadertraceparent") or request.headers.get(
            "traceparent"
        )
        with tracer.span("order-writer.store_order", traceparent) as span:
            with tracer.span("order-writer.db_insert"), pool.connection() as connection:
                connection.execute(
                    INSERT, (order.order_id, order.item, order.quantity, span.trace_id or None)
                )
            return {"trace_id": span.trace_id}


if __name__ == "__main__":
    # No access log: per-request logging would distort the latency measurements.
    # uvicorn handles SIGTERM itself, so the pod stops promptly.
    uvicorn.run(app, host="0.0.0.0", port=int(os.environ.get("PORT", "8080")), access_log=False)
