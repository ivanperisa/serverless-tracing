import json
import shutil
import socket
import subprocess
import sys
import tempfile
import time
from pathlib import Path

import pytest
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter
from opentelemetry.trace import StatusCode

from sltrace import Mode, Tracer, _otel, from_env

CONTRACT = Path(__file__).parents[2] / "contract" / "examples" / "valid"


@pytest.fixture
def socket_path():
    # Not tmp_path: Unix socket paths are limited to about 100 characters.
    directory = tempfile.mkdtemp(prefix="sl", dir="/tmp")
    yield f"{directory}/s.sock"
    shutil.rmtree(directory)


@pytest.fixture
def receiver(socket_path):
    sock = socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM)
    sock.bind(socket_path)
    sock.settimeout(1)
    yield sock
    sock.close()


def read_span(receiver):
    return json.loads(receiver.recv(65536))


def test_span_matches_contract(receiver, socket_path):
    minimal = json.loads((CONTRACT / "minimal.json").read_text())

    with Tracer("order-api", socket_path=socket_path).span("create_order"):
        pass

    span = read_span(receiver)
    assert minimal.keys() <= span.keys()
    for key, value in minimal.items():
        assert type(span[key]) is type(value), key
    assert len(span["trace_id"]) == 32
    assert len(span["span_id"]) == 16
    assert span["end_unix_nano"] >= span["start_unix_nano"]
    assert span["status"] == "ok"


def test_continues_incoming_trace(receiver, socket_path):
    tracer = Tracer("order-writer", socket_path=socket_path)
    traceparent = "00-4bf92f3577b34da6a3ce929d0e0e4736-00f067aa0ba902b7-01"

    with tracer.span("store_order", traceparent=traceparent) as span:
        assert span.traceparent.startswith("00-4bf92f3577b34da6a3ce929d0e0e4736-")

    sent = read_span(receiver)
    assert sent["trace_id"] == "4bf92f3577b34da6a3ce929d0e0e4736"
    assert sent["parent_span_id"] == "00f067aa0ba902b7"


def test_child_span_nests_under_open_span(receiver, socket_path):
    tracer = Tracer("order-writer", socket_path=socket_path)

    with tracer.span("handle") as outer:
        with tracer.span("insert"):
            pass

    child, parent = read_span(receiver), read_span(receiver)
    assert child["trace_id"] == parent["trace_id"] == outer.trace_id
    assert child["parent_span_id"] == outer.span_id


def test_explicit_traceparent_overrides_open_span(receiver, socket_path):
    tracer = Tracer("order-writer", socket_path=socket_path)
    traceparent = "00-4bf92f3577b34da6a3ce929d0e0e4736-00f067aa0ba902b7-01"

    with tracer.span("handle"):
        with tracer.span("store_order", traceparent=traceparent):
            pass

    child = read_span(receiver)
    assert child["trace_id"] == "4bf92f3577b34da6a3ce929d0e0e4736"
    assert child["parent_span_id"] == "00f067aa0ba902b7"


def test_sibling_after_child_nests_under_outer_span(receiver, socket_path):
    tracer = Tracer("order-writer", socket_path=socket_path)

    with tracer.span("handle") as outer:
        with tracer.span("first"):
            pass
        with tracer.span("second"):
            pass

    first, second = read_span(receiver), read_span(receiver)
    assert first["parent_span_id"] == second["parent_span_id"] == outer.span_id


@pytest.mark.parametrize(
    "traceparent",
    [
        "garbage",
        "00-00000000000000000000000000000000-00f067aa0ba902b7-01",
        "00-4bf92f3577b34da6a3ce929d0e0e4736-0000000000000000-01",
    ],
)
def test_invalid_traceparent_starts_new_trace(receiver, socket_path, traceparent):
    with Tracer("order-api", socket_path=socket_path).span("x", traceparent=traceparent):
        pass

    sent = read_span(receiver)
    assert sent["trace_id"] not in traceparent
    assert "parent_span_id" not in sent


def test_exception_marks_span_as_error_and_propagates(receiver, socket_path):
    with pytest.raises(ValueError):
        with Tracer("order-api", socket_path=socket_path).span("x"):
            raise ValueError("boom")

    assert read_span(receiver)["status"] == "error"


def test_missing_sidecar_drops_span_without_raising(socket_path):
    tracer = Tracer("order-api", socket_path=socket_path)

    with tracer.span("x"):
        pass

    assert tracer.dropped == 1


def test_full_socket_drops_instead_of_blocking(receiver, socket_path):
    tracer = Tracer("order-api", socket_path=socket_path, resend_capacity=10)

    start = time.monotonic()
    for _ in range(5000):
        with tracer.span("x"):
            pass

    # Nothing reads the socket, so its queue and the resend buffer fill up.
    assert tracer.dropped > 0
    assert time.monotonic() - start < 5


def test_spans_wait_while_the_sidecar_is_busy(receiver, socket_path):
    """Decision 0006: a burst larger than the socket's queue reaches a sidecar that reads late."""
    sent = 0
    tracer = Tracer("order-api", socket_path=socket_path)
    while tracer._waiting.empty():  # The queue holds 10 spans in a pod, and 512 on most hosts.
        with tracer.span("x"):
            sent += 1
    for _ in range(100):
        with tracer.span("x"):
            sent += 1

    span_ids = {read_span(receiver)["span_id"] for _ in range(sent)}

    assert len(span_ids) == sent
    assert tracer.dropped == 0


@pytest.mark.parametrize(
    ("listening", "counts"),
    [
        (True, "dropped=0 unavailable=0 full=0 resent=0"),
        (False, "dropped=1 unavailable=1 full=0 resent=0"),
    ],
)
def test_counts_are_logged_at_exit(request, socket_path, listening, counts):
    if listening:
        request.getfixturevalue("receiver")
    script = (
        "import sys; from sltrace import Tracer\n"
        "with Tracer('order-api', socket_path=sys.argv[1]).span('x'): pass"
    )
    result = subprocess.run(
        [sys.executable, "-c", script, socket_path], capture_output=True, text=True, timeout=30
    )
    assert result.stderr == f'msg="client span counts" service=order-api {counts}\n'


def test_waiting_spans_are_sent_before_exit(receiver, socket_path):
    """The process ends while spans still wait, and the sidecar starts reading only then."""
    script = (
        "import sys; from sltrace import Tracer\n"
        "t = Tracer('order-api', socket_path=sys.argv[1])\n"
        "n = 0\n"
        "while t._waiting.qsize() < 50:\n"
        "    with t.span('x'): n += 1\n"
        "print(n, flush=True)"
    )
    with subprocess.Popen(
        [sys.executable, "-c", script, socket_path],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    ) as process:
        sent = int(process.stdout.readline())
        for _ in range(sent):
            read_span(receiver)
        assert "dropped=0 unavailable=0 full=0" in process.stderr.read()


def test_none_mode_does_no_tracing_work(receiver, socket_path):
    tracer = Tracer("order-api", mode=Mode.NONE, socket_path=socket_path)

    with tracer.span("x") as span:
        assert span.trace_id == ""
        assert span.traceparent is None

    receiver.settimeout(0.05)
    with pytest.raises(TimeoutError):
        receiver.recv(65536)


def test_unknown_mode_fails_at_startup(monkeypatch):
    monkeypatch.setenv("SLTRACE_MODE", "otel")

    with pytest.raises(ValueError):
        from_env("order-api")


@pytest.fixture
def exported(monkeypatch):
    exporter = InMemorySpanExporter()
    monkeypatch.setattr(_otel, "OTLPSpanExporter", lambda: exporter)
    return exporter


def test_otel_sync_exports_same_span_content(exported):
    tracer = Tracer("order-writer", mode=Mode.OTEL_SYNC)
    traceparent = "00-4bf92f3577b34da6a3ce929d0e0e4736-00f067aa0ba902b7-01"

    with pytest.raises(ValueError):
        with tracer.span("store_order", traceparent=traceparent) as span:
            span.set_attribute("order.id", "42")
            raise ValueError("boom")

    [sent] = exported.get_finished_spans()
    assert span.trace_id == "4bf92f3577b34da6a3ce929d0e0e4736"
    assert format(sent.context.span_id, "016x") == span.span_id
    assert span.parent_span_id == "00f067aa0ba902b7"
    assert sent.resource.attributes["service.name"] == "order-writer"
    assert sent.attributes["order.id"] == "42"
    assert sent.status.status_code is StatusCode.ERROR
    assert not sent.events


def test_otel_sync_nests_child_span(exported):
    tracer = Tracer("order-writer", mode=Mode.OTEL_SYNC)

    with tracer.span("handle") as outer:
        with tracer.span("insert") as child:
            pass

    sent_child, sent_outer = exported.get_finished_spans()
    assert child.trace_id == outer.trace_id
    assert child.parent_span_id == outer.span_id
    assert format(sent_child.parent.span_id, "016x") == outer.span_id
    assert sent_child.context.trace_id == sent_outer.context.trace_id


def test_otel_batch_starts(exported, monkeypatch):
    monkeypatch.setenv("SLTRACE_MODE", "otel-batch")

    with from_env("order-api").span("x") as span:
        assert len(span.trace_id) == 32
