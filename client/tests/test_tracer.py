import json
import shutil
import socket
import tempfile
import time
from pathlib import Path

import pytest

from sltrace import Mode, Tracer, from_env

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
    tracer = Tracer("order-api", socket_path=socket_path)

    start = time.monotonic()
    for _ in range(5000):
        with tracer.span("x"):
            pass

    # Nothing reads the socket, so its queue fills up and later spans are dropped.
    assert tracer.dropped > 0
    assert time.monotonic() - start < 5


def test_none_mode_does_no_tracing_work(receiver, socket_path):
    tracer = Tracer("order-api", mode=Mode.NONE, socket_path=socket_path)

    with tracer.span("x") as span:
        assert span.trace_id == ""
        assert span.traceparent is None

    receiver.settimeout(0.05)
    with pytest.raises(TimeoutError):
        receiver.recv(65536)


@pytest.mark.parametrize("mode", ["otel-sync", "otel-batch"])
def test_unimplemented_modes_fail_at_startup(monkeypatch, mode):
    monkeypatch.setenv("SLTRACE_MODE", mode)

    with pytest.raises(NotImplementedError):
        from_env("order-api")
