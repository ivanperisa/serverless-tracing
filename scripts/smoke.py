#!/usr/bin/env python3
"""Checks the walking skeleton: both functions' spans reach Jaeger as one trace.

Sends a request with a known trace ID to each function, then asks Jaeger for
that trace. Retries because a pod may be cold-starting, and spans sent before
its sidecar is listening are dropped by design.
"""

import json
import secrets
import sys
import time
import urllib.error
import urllib.request

GATEWAY = "http://localhost:8080"
JAEGER = "http://localhost:16686"
TARGETS = {
    "order-api": ("order-api.functions.knative.test", "/orders"),
    "order-writer": ("order-writer.functions.knative.test", "/"),
}
TIMEOUT_SECONDS = 180


def send(host, path, traceparent):
    request = urllib.request.Request(
        GATEWAY + path,
        data=b"{}",
        method="POST",
        headers={"Host": host, "Content-Type": "application/json", "traceparent": traceparent},
    )
    with urllib.request.urlopen(request, timeout=60) as response:
        return response.status


def services_in_trace(trace_id):
    try:
        with urllib.request.urlopen(f"{JAEGER}/api/traces/{trace_id}", timeout=10) as response:
            traces = json.load(response)["data"]
    except urllib.error.HTTPError as error:
        if error.code == 404:  # Jaeger has not seen this trace yet.
            return set()
        raise
    return {process["serviceName"] for trace in traces for process in trace["processes"].values()}


def main():
    trace_id = secrets.token_hex(16)
    traceparent = f"00-{trace_id}-{secrets.token_hex(8)}-01"
    expected = set(TARGETS)
    print(f"Trace ID: {trace_id}")

    deadline = time.monotonic() + TIMEOUT_SECONDS
    found = set()
    while time.monotonic() < deadline:
        for name in expected - found:
            host, path = TARGETS[name]
            try:
                print(f"  {name}: HTTP {send(host, path, traceparent)}")
            except (urllib.error.URLError, TimeoutError) as error:
                print(f"  {name}: not reachable yet ({error})")
        time.sleep(2)
        try:
            found = services_in_trace(trace_id)
        except (urllib.error.URLError, TimeoutError) as error:
            print(f"  jaeger: not reachable yet ({error})")
        if expected <= found:
            print(f"PASS: {JAEGER}/trace/{trace_id} has spans from {sorted(found)}")
            return 0

    print(f"FAIL: after {TIMEOUT_SECONDS}s Jaeger only has spans from {sorted(found)}")
    return 1


if __name__ == "__main__":
    sys.exit(main())
