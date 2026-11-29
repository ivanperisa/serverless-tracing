"""Benchmark of the uds send path against K1 (CL7). Run by hand, not in CI:

    client/.venv/bin/python client/bench/send_path.py [--spans N] [--per-request K]

A span covers ID generation, clock reads, JSON encoding and sendto. The JSON
encoding is also timed on its own.
"""

import argparse
import json
import shutil
import socket
import statistics
import tempfile
import time

from sltrace import Mode, Tracer

K1_MS = 3.0
WARMUP = 1000
PAYLOAD = {
    "v": 1,
    "trace_id": "4bf92f3577b34da6a3ce929d0e0e4736",
    "span_id": "00f067aa0ba902b7",
    "parent_span_id": "53995c3f42cd8ad8",
    "name": "store_order",
    "service": "order-writer",
    "start_unix_nano": 1764400000000000000,
    "end_unix_nano": 1764400000001000000,
    "status": "ok",
    "attributes": {"order.id": "42", "order.items": 3},
}


def drain(receiver: socket.socket) -> None:
    try:
        receiver.recv(65536)
    except BlockingIOError:
        pass


def time_spans(tracer: Tracer, receiver: socket.socket, n: int) -> list[int]:
    samples = []
    for i in range(n):
        start = time.perf_counter_ns()
        with tracer.span("store_order") as span:
            span.set_attribute("order.id", str(i))
            span.set_attribute("order.items", 3)
        samples.append(time.perf_counter_ns() - start)
        drain(receiver)
    return samples


def time_json(n: int) -> list[int]:
    samples = []
    for _ in range(n):
        start = time.perf_counter_ns()
        json.dumps(PAYLOAD, separators=(",", ":")).encode()
        samples.append(time.perf_counter_ns() - start)
    return samples


def report(label: str, samples: list[int]) -> tuple[float, float]:
    q = statistics.quantiles(samples, n=100)
    p50, p99, mean = q[49] / 1000, q[98] / 1000, statistics.fmean(samples) / 1000
    print(f"{label}: p50 {p50:.1f} us, p99 {p99:.1f} us, mean {mean:.1f} us")
    return mean, p99


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--spans", type=int, default=10000)
    parser.add_argument("--per-request", type=int, default=3, help="spans per request")
    args = parser.parse_args()

    # Not the default temp dir: Unix socket paths are limited to about 100 characters.
    directory = tempfile.mkdtemp(prefix="sl", dir="/tmp")
    socket_path = f"{directory}/s.sock"
    receiver = socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM)
    receiver.bind(socket_path)
    receiver.setblocking(False)
    try:
        tracer = Tracer("bench", mode=Mode.UDS, socket_path=socket_path)
        time_spans(tracer, receiver, WARMUP)
        span_mean, span_p99 = report("span", time_spans(tracer, receiver, args.spans))
        time_json(WARMUP)
        report("json.dumps", time_json(args.spans))
        k = args.per_request
        print(
            f"per request, {k} spans: mean {k * span_mean / 1000:.3f} ms, "
            f"p99 {k * span_p99 / 1000:.3f} ms (K1: < {K1_MS} ms)"
        )
        print(f"dropped: {tracer.dropped}")
    finally:
        receiver.close()
        shutil.rmtree(directory)


if __name__ == "__main__":
    main()
