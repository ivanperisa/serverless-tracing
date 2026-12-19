#!/usr/bin/env python3

import json
import subprocess
import sys
import time
import urllib.error
import urllib.request
import uuid
from collections import Counter

GATEWAY = "http://localhost:8080"
JAEGER = "http://localhost:16686"
ORDER_API_HOST = "order-api.functions.knative.test"
EXPECTED_SPANS = {
    "order-api.create_order": ("order-api", None),
    "order-api.kafka_publish": ("order-api", "order-api.create_order"),
    "order-writer.store_order": ("order-writer", "order-api.kafka_publish"),
    "order-writer.db_insert": ("order-writer", "order-writer.store_order"),
}
TIMEOUT_SECONDS = 180
SEND_INTERVAL_SECONDS = 10
POLL_SECONDS = 2


def send_order():
    request = urllib.request.Request(
        GATEWAY + "/orders",
        data=json.dumps({"item": "smoke", "quantity": 1}).encode(),
        method="POST",
        headers={"Host": ORDER_API_HOST, "Content-Type": "application/json"},
    )
    with urllib.request.urlopen(request, timeout=60) as response:
        if response.status != 202:
            print(f"  order-api: HTTP {response.status}, expected 202")
            return None
        body = json.load(response)
    return uuid.UUID(body["order_id"]), body["trace_id"]


def database_trace_ids(order_id):
    query = f"SELECT coalesce(trace_id, '') FROM orders WHERE order_id = '{order_id}'"
    result = subprocess.run(
        ["kubectl", "exec", "-n", "data", "deploy/postgres", "--"]
        + ["psql", "-U", "orders", "-d", "orders", "-tA", "-c", query],
        capture_output=True,
        text=True,
        check=True,
        timeout=10,
    )
    return result.stdout.splitlines()


def trace_problem(trace_id):
    try:
        with urllib.request.urlopen(f"{JAEGER}/api/traces/{trace_id}", timeout=10) as response:
            traces = json.load(response)["data"]
    except urllib.error.HTTPError as error:
        if error.code == 404:
            return "Jaeger has no spans of the trace yet"
        raise
    spans = [(span, trace["processes"]) for trace in traces for span in trace["spans"]]
    names = Counter(span["operationName"] for span, _ in spans)
    expected = Counter(EXPECTED_SPANS.keys())
    if names != expected:
        missing = sorted((expected - names).elements())
        extra = sorted((names - expected).elements())
        return f"the trace has missing spans {missing} and unexpected spans {extra}"
    names_by_id = {span["spanID"]: span["operationName"] for span, _ in spans}
    for span, processes in spans:
        name = span["operationName"]
        service, parent = EXPECTED_SPANS[name]
        actual_service = processes[span["processID"]]["serviceName"]
        if actual_service != service:
            return f"{name} is from {actual_service}, expected {service}"
        parents = [
            names_by_id.get(ref["spanID"], f"span {ref['spanID']} outside the trace")
            for ref in span["references"]
            if ref["refType"] == "CHILD_OF"
        ]
        expected_parents = [parent] if parent else []
        if parents != expected_parents:
            return f"{name} has parents {parents}, expected {expected_parents}"
    return None


def order_problem(order_id, trace_id):
    try:
        rows = database_trace_ids(order_id)
    except subprocess.CalledProcessError as error:
        return f"psql failed: {error.stderr.strip()}"
    except subprocess.TimeoutExpired as error:
        return f"psql gave no answer within {error.timeout}s"
    if len(rows) != 1:
        return f"{len(rows)} database rows, expected 1"
    if rows[0] != trace_id:
        return f"database row has trace ID {rows[0] or 'NULL'}, expected {trace_id or 'NULL'}"
    if not trace_id:
        return None
    try:
        return trace_problem(trace_id)
    except (urllib.error.URLError, TimeoutError) as error:
        return f"Jaeger not reachable ({error})"


def main():
    deadline = time.monotonic() + TIMEOUT_SECONDS
    last_sent = None
    orders = {}
    problems = {}
    while time.monotonic() < deadline:
        if last_sent is None or time.monotonic() - last_sent >= SEND_INTERVAL_SECONDS:
            last_sent = time.monotonic()
            try:
                sent = send_order()
            except (urllib.error.URLError, TimeoutError) as error:
                print(f"  order-api: no order accepted ({error})")
            else:
                if sent is not None:
                    order_id, trace_id = sent
                    print(f"  order {order_id}: trace ID {trace_id or '(none mode)'}")
                    orders[order_id] = trace_id
        for order_id, trace_id in orders.items():
            problems[order_id] = order_problem(order_id, trace_id)
            if problems[order_id] is None:
                result = (
                    f"{JAEGER}/trace/{trace_id}" if trace_id else "none mode: database row only"
                )
                print(f"PASS: order {order_id}, {result}")
                return 0
        time.sleep(POLL_SECONDS)

    print(f"FAIL: no order passed within {TIMEOUT_SECONDS}s")
    if not orders:
        print("  order-api accepted no order")
    for order_id, problem in problems.items():
        print(f"  order {order_id}: {problem}")
    return 1


if __name__ == "__main__":
    sys.exit(main())
