"""Tracing client: measures spans and writes them to the sidecar's socket.

Requirements: docs/plan.md, section 4.2 (CL1-CL7) and section 6 (modes).
See docs/span-contract.md for the wire format.
"""

import atexit
import json
import os
import queue
import re
import secrets
import socket
import struct
import sys
import threading
import time
from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from enum import StrEnum
from typing import Any

DEFAULT_SOCKET_PATH = "/var/run/sltrace/spans.sock"
CONTRACT_VERSION = 1
# Spans that can wait in the function while the socket's queue is full (decision 0006).
RESEND_CAPACITY = 1000
RESEND_TIMEOUT_SECONDS = 1
EXIT_TIMEOUT_SECONDS = 2

_TRACEPARENT = re.compile(r"^00-([0-9a-f]{32})-([0-9a-f]{16})-[0-9a-f]{2}$")


class Mode(StrEnum):
    NONE = "none"
    OTEL_SYNC = "otel-sync"
    OTEL_BATCH = "otel-batch"
    UDS = "uds"


class Span:
    """A span being measured. With tracing off, all IDs are empty strings."""

    def __init__(self, trace_id: str = "", span_id: str = "", parent_span_id: str = "") -> None:
        self.trace_id = trace_id
        self.span_id = span_id
        self.parent_span_id = parent_span_id
        self.attributes: dict[str, Any] = {}

    @property
    def traceparent(self) -> str | None:
        """W3C header value to pass to the next function."""
        if not self.trace_id:
            return None
        return f"00-{self.trace_id}-{self.span_id}-01"

    def set_attribute(self, key: str, value: str | int | float | bool) -> None:
        self.attributes[key] = value


_current_span: ContextVar[Span | None] = ContextVar("sltrace_current_span", default=None)


class Tracer:
    def __init__(
        self,
        service: str,
        mode: Mode = Mode.UDS,
        socket_path: str = DEFAULT_SOCKET_PATH,
        resend_capacity: int = RESEND_CAPACITY,
    ) -> None:
        self.service = service
        self.mode = mode
        self.socket_path = socket_path
        self._unavailable = 0
        self._full = 0
        self._resent = 0
        self._counts_lock = threading.Lock()
        self._sock: socket.socket | None = None
        if mode is Mode.UDS:
            self._sock = socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM)
            self._sock.setblocking(False)
            self._waiting: queue.Queue[bytes] = queue.Queue(maxsize=resend_capacity)
            threading.Thread(target=self._resend, name="sltrace-resend", daemon=True).start()
            atexit.register(self._close)
        self._otel = None
        if mode in (Mode.OTEL_SYNC, Mode.OTEL_BATCH):
            from sltrace._otel import OtelTracer

            self._otel = OtelTracer(service, batch=mode is Mode.OTEL_BATCH)

    @property
    def dropped(self) -> int:
        """Spans dropped because the sidecar was missing or couldn't keep up."""
        with self._counts_lock:
            return self._unavailable + self._full

    def _close(self) -> None:
        """Give waiting spans a moment to leave, then log the counts (CL5)."""
        deadline = time.monotonic() + EXIT_TIMEOUT_SECONDS
        while self._waiting.unfinished_tasks and time.monotonic() < deadline:
            time.sleep(0.01)
        with self._counts_lock:
            # What is still waiting is lost when the process exits.
            full = self._full + self._waiting.unfinished_tasks
            # Printed even when nothing was dropped, so a missing line means the process was killed.
            print(
                f'msg="client span counts" service={self.service} '
                f"dropped={self._unavailable + full} unavailable={self._unavailable} "
                f"full={full} resent={self._resent}",
                file=sys.stderr,
                flush=True,
            )

    @contextmanager
    def span(self, name: str, traceparent: str | None = None) -> Iterator[Span]:
        """Measure a block of code and send the span when it ends, even if it raises."""
        if self.mode is Mode.NONE:
            # The baseline must do no tracing work at all: no clock reads, IDs or JSON.
            yield Span()
            return
        if traceparent is None and (parent := _current_span.get()) is not None:
            traceparent = parent.traceparent
        spans = self._otel.span if self._otel is not None else self._uds_span
        with contextmanager(spans)(name, traceparent) as current:
            token = _current_span.set(current)
            try:
                yield current
            finally:
                _current_span.reset(token)

    def _uds_span(self, name: str, traceparent: str | None) -> Iterator[Span]:
        trace_id, parent_span_id = _parse_traceparent(traceparent)
        current = Span(trace_id or secrets.token_hex(16), secrets.token_hex(8), parent_span_id)
        start = time.time_ns()
        status = "ok"
        try:
            yield current
        except BaseException:
            status = "error"
            raise
        finally:
            self._send(current, name, start, time.time_ns(), status)

    def _send(self, span: Span, name: str, start: int, end: int, status: str) -> None:
        payload: dict[str, Any] = {
            "v": CONTRACT_VERSION,
            "trace_id": span.trace_id,
            "span_id": span.span_id,
            "name": name,
            "service": self.service,
            "start_unix_nano": start,
            "end_unix_nano": end,
            "status": status,
        }
        if span.parent_span_id:
            payload["parent_span_id"] = span.parent_span_id
        if span.attributes:
            payload["attributes"] = span.attributes

        # Tracing must never slow down or break a request, so nothing here waits (CL4).
        try:
            data = json.dumps(payload, separators=(",", ":")).encode()
            self._sock.sendto(data, self.socket_path)
        except BlockingIOError:
            # The socket's queue is full. In a pod it holds only about 10 spans, so this
            # happens whenever the sidecar isn't scheduled for a moment (decision 0006).
            try:
                self._waiting.put_nowait(data)
            except queue.Full:
                with self._counts_lock:
                    self._full += 1
        except (OSError, TypeError, ValueError):
            with self._counts_lock:
                self._unavailable += 1

    def _resend(self) -> None:
        """Send the spans that didn't fit in the socket's queue, from a background thread."""
        sock = socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM)
        # The kernel wakes this thread when the queue has room. settimeout() can't be used:
        # it polls the socket, which always looks writable because it isn't connected.
        timeout = struct.pack("ll", RESEND_TIMEOUT_SECONDS, 0)
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_SNDTIMEO, timeout)
        while True:
            data = self._waiting.get()
            try:
                sock.sendto(data, self.socket_path)
            except BlockingIOError:  # Still full after the timeout.
                with self._counts_lock:
                    self._full += 1
            except OSError:
                with self._counts_lock:
                    self._unavailable += 1
            else:
                with self._counts_lock:
                    self._resent += 1
            finally:
                self._waiting.task_done()


def from_env(service: str) -> Tracer:
    """Build the tracer from SLTRACE_MODE and SLTRACE_SOCKET_PATH."""
    return Tracer(
        service,
        mode=Mode(os.environ.get("SLTRACE_MODE", Mode.NONE)),
        socket_path=os.environ.get("SLTRACE_SOCKET_PATH", DEFAULT_SOCKET_PATH),
    )


def _parse_traceparent(value: str | None) -> tuple[str, str]:
    """Return (trace_id, parent_span_id), or empty strings if absent or invalid."""
    match = _TRACEPARENT.match(value) if value else None
    if match is None or set(match[1]) == {"0"} or set(match[2]) == {"0"}:
        return "", ""
    return match[1], match[2]
