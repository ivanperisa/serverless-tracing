"""Function A (order-api): receives an order over HTTP and publishes it to Kafka.

Requirements: docs/plan.md, section 5 (PL1, PL4, PL6) and section 4.5 (CTX1, CTX2).
"""

import json
import os
import threading
import uuid
from concurrent.futures import Future

import timers
import uvicorn
from confluent_kafka import KafkaError, KafkaException, Message, Producer
from fastapi import FastAPI, HTTPException, Request
from orders import Order
from prometheus_client import Histogram

from sltrace import from_env

TOPIC = "orders"
PUBLISH_TIMEOUT_SECONDS = 5

tracer = from_env("order-api")
app = FastAPI()
app.include_router(timers.router)

producer = Producer(
    {
        "bootstrap.servers": os.environ["KAFKA_BOOTSTRAP_SERVERS"],
        # Each request waits for its own acknowledgement, so batching only adds delay (R4).
        "linger.ms": 0,
        "message.timeout.ms": PUBLISH_TIMEOUT_SECONDS * 1_000,
    }
)

kafka_publish = Histogram(
    "sltrace_kafka_publish_seconds",
    "Time order-api spends producing an order and waiting for Kafka to acknowledge it.",
    buckets=timers.BUCKETS,
)


def _serve_delivery_reports() -> None:
    while True:
        producer.poll(1)


threading.Thread(target=_serve_delivery_reports, daemon=True).start()


def publish_and_wait(value: bytes, traceparent: str | None) -> None:
    delivered: Future[None] = Future()

    def on_delivery(error: KafkaError | None, _message: Message) -> None:
        if error is None:
            delivered.set_result(None)
        else:
            delivered.set_exception(KafkaException(error))

    headers = [("traceparent", traceparent)] if traceparent else None
    producer.produce(TOPIC, value, headers=headers, on_delivery=on_delivery)
    delivered.result(timeout=PUBLISH_TIMEOUT_SECONDS + 1)


# A plain `def` handler runs in FastAPI's thread pool. A span export that blocks
# (otel-sync) then delays only its own request, not the whole event loop.
@app.post("/orders", status_code=202)
def create_order(order: Order, request: Request) -> dict[str, str]:
    with (
        timers.EXECUTION.labels(function="order-api").time(),
        tracer.span("order-api.create_order", request.headers.get("traceparent")) as span,
    ):
        order_id = str(uuid.uuid4())
        value = json.dumps({"order_id": order_id, "item": order.item, "quantity": order.quantity})
        with tracer.span("order-api.kafka_publish") as publish_span, kafka_publish.time():
            try:
                publish_and_wait(value.encode(), publish_span.traceparent)
            except (BufferError, KafkaException, TimeoutError) as error:
                raise HTTPException(503) from error
        return {"order_id": order_id, "trace_id": span.trace_id}


if __name__ == "__main__":
    # No access log: per-request logging would distort the latency measurements.
    # uvicorn handles SIGTERM itself, so the pod stops promptly.
    uvicorn.run(app, host="0.0.0.0", port=int(os.environ.get("PORT", "8080")), access_log=False)
