"""Function A: receives an order over HTTP and publishes it to Kafka.

TODO(pipeline owner):
  - publish the order to the "orders" Kafka topic
  - put span.traceparent in the Kafka message headers
  - record function execution time for Experiment 1
"""

import json
import os
import signal
import sys
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from sltrace import from_env

tracer = from_env("order-api")


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def do_POST(self):
        length = int(self.headers.get("Content-Length", 0))
        self.rfile.read(length)

        if self.path != "/orders":
            self.respond(404, {"error": "not found"})
            return

        with tracer.span("order-api.create_order", self.headers.get("traceparent")) as span:
            pass  # TODO: publish to Kafka here.

        self.respond(202, {"trace_id": span.trace_id})

    def respond(self, status, body):
        data = json.dumps(body).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def log_message(self, format, *args):
        pass  # Per-request logging would distort the latency measurements.


def main():
    # As PID 1, Python would otherwise ignore SIGTERM and delay pod shutdown.
    signal.signal(signal.SIGTERM, lambda *_: sys.exit(0))
    server = ThreadingHTTPServer(("", int(os.environ.get("PORT", "8080"))), Handler)
    server.serve_forever()


if __name__ == "__main__":
    main()
