"""Shutdown-order probe for risk R1 (docs/plan.md, section 11; docs/risks.md).

One image with two roles. They run in one Knative pod and share the span socket,
like the real function and sidecar:

  function  HTTP server. Sends a numbered datagram every SEND_INTERVAL seconds,
            and keeps sending for SEND_AFTER_TERM seconds after SIGTERM.
            GET /slow?seconds=N answers after N seconds, to keep a request in flight.
  receiver  Listens on the socket like the sidecar, logs every datagram, and keeps
            reading for LINGER seconds after SIGTERM.

Both write one JSON object per line to stdout, with wall-clock times in
nanoseconds. Containers in a pod share the node's clock, so their times compare
directly. analyze.py turns the two logs into a summary.
"""

import json
import os
import signal
import socket
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse

SOCKET_PATH = os.environ.get("SLTRACE_SOCKET_PATH", "/var/run/sltrace/spans.sock")

# Reentrant, because the SIGTERM handler logs and may interrupt a log call.
_log_lock = threading.RLock()


def log(event: str, **fields: object) -> None:
    line = json.dumps({"t": time.time_ns(), "event": event, **fields})
    with _log_lock:
        print(line, flush=True)


def run_function() -> None:
    interval = float(os.environ.get("SEND_INTERVAL", "0.1"))
    after_term = float(os.environ.get("SEND_AFTER_TERM", "20"))
    terminated = threading.Event()
    sock = socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM)
    sock.setblocking(False)  # Like the tracing client (CL4).

    def send_forever() -> None:
        seq = 0
        deadline = None
        while deadline is None or time.monotonic() < deadline:
            if terminated.is_set() and deadline is None:
                deadline = time.monotonic() + after_term
            seq += 1
            phase = "after_sigterm" if terminated.is_set() else "before_sigterm"
            payload = json.dumps({"seq": seq, "t_send": time.time_ns(), "phase": phase})
            try:
                sock.sendto(payload.encode(), SOCKET_PATH)
                log("send", seq=seq, phase=phase, ok=True)
            except OSError as error:
                log("send", seq=seq, phase=phase, ok=False, error=error.strerror)
            time.sleep(interval)
        log("exit")
        os._exit(0)

    class Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def do_GET(self) -> None:
            url = urlparse(self.path)
            seconds = 0.0
            if url.path == "/slow":
                seconds = float(parse_qs(url.query).get("seconds", ["0"])[0])
                log("request_start", seconds=seconds, after_sigterm=terminated.is_set())
                time.sleep(seconds)
            body = b"ok\n"
            self.send_response(200)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
            if url.path == "/slow":
                log("request_end", seconds=seconds, after_sigterm=terminated.is_set())

        def log_message(self, format: str, *args: object) -> None:
            pass

    def on_sigterm(*_: object) -> None:
        log("sigterm")
        terminated.set()

    signal.signal(signal.SIGTERM, on_sigterm)
    # With WAIT_FOR_SOCKET=<seconds>, the HTTP port opens only once the receiver's
    # socket exists, so Knative can't route a request here before spans can be sent.
    wait = float(os.environ.get("WAIT_FOR_SOCKET", "0"))
    deadline = time.monotonic() + wait
    while wait and not os.path.exists(SOCKET_PATH) and time.monotonic() < deadline:
        time.sleep(0.01)
    if wait:
        log("socket_wait_done", found=os.path.exists(SOCKET_PATH))
    server = ThreadingHTTPServer(("", int(os.environ.get("PORT", "8080"))), Handler)
    threading.Thread(target=send_forever, daemon=True).start()
    log("listening", interval=interval, send_after_term=after_term)
    # Keeps serving after SIGTERM, so an in-flight request can finish, until
    # send_forever ends the process.
    server.serve_forever()


def run_receiver() -> None:
    linger = float(os.environ.get("LINGER", "30"))
    try:
        os.remove(SOCKET_PATH)
    except FileNotFoundError:
        pass
    sock = socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM)
    sock.bind(SOCKET_PATH)
    os.chmod(SOCKET_PATH, 0o666)
    sock.settimeout(0.5)

    terminated_at: float | None = None

    def on_sigterm(*_: object) -> None:
        nonlocal terminated_at
        terminated_at = time.monotonic()
        log("sigterm")

    signal.signal(signal.SIGTERM, on_sigterm)
    log("listening", linger=linger)
    while terminated_at is None or time.monotonic() - terminated_at < linger:
        try:
            data = sock.recv(65536)
        except TimeoutError:
            continue
        message = json.loads(data)
        log("recv", seq=message["seq"], phase=message["phase"], t_send=message["t_send"])
    log("exit")


if __name__ == "__main__":
    roles = {"function": run_function, "receiver": run_receiver}
    if len(sys.argv) != 2 or sys.argv[1] not in roles:
        sys.exit(f"usage: probe.py {'|'.join(roles)}")
    roles[sys.argv[1]]()
