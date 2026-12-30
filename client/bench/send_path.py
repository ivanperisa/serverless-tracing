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


def summarize(samples: list[int]) -> dict[str, float]:
    """Return microseconds."""
    q = statistics.quantiles(samples, n=100)
    return {"p50": q[49] / 1000, "p99": q[98] / 1000, "mean": statistics.fmean(samples) / 1000}


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--spans", type=int, default=10000)
    parser.add_argument("--per-request", type=int, default=4, help="spans per order")
    parser.add_argument("--json", action="store_true", help="print one JSON object instead")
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
        span = summarize(time_spans(tracer, receiver, args.spans))
        time_json(WARMUP)
        encoding = summarize(time_json(args.spans))
        k = args.per_request
        result = {
            "spans": args.spans,
            "span_us": span,
            "json_us": encoding,
            "spans_per_order": k,
            "per_order_mean_ms": k * span["mean"] / 1000,
            "per_order_p99_ms": k * span["p99"] / 1000,
            "dropped": tracer.dropped,
        }
        if args.json:
            print(json.dumps(result))
            return
        for label, values in (("span", span), ("json.dumps", encoding)):
            print(f"{label}: " + ", ".join(f"{name} {us:.1f} us" for name, us in values.items()))
        print(
            f"per order, {k} spans: mean {result['per_order_mean_ms']:.3f} ms, "
            f"p99 {result['per_order_p99_ms']:.3f} ms (K1: < {K1_MS} ms)"
        )
        print(f"dropped: {tracer.dropped}")
    finally:
        receiver.close()
        shutil.rmtree(directory)


if __name__ == "__main__":
    main()
