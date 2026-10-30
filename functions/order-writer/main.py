"""Function B: triggered by a Kafka message, stores the order in PostgreSQL.

TODO(pipeline owner):
  - parse the CloudEvent from the request
  - read the trace context from the event, which may not arrive as a plain
    traceparent header (see docs/open-questions.md, question 3)
  - store the order in PostgreSQL
"""

import json
import os
import signal
import sys
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from sltrace import from_env

tracer = from_env("order-writer")


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def do_POST(self):
        length = int(self.headers.get("Content-Length", 0))
        self.rfile.read(length)

        with tracer.span("order-writer.store_order", self.headers.get("traceparent")) as span:
            pass  # TODO: insert into PostgreSQL here.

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
