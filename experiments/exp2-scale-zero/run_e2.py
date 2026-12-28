"""Experiment 2 (plan E2): which spans reach Jaeger when Knative stops the pods."""

import argparse
import json
import shutil
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request
from collections import Counter
from pathlib import Path

sys.path[:0] = [
    str(Path(__file__).resolve().parents[1]),
    str(Path(__file__).resolve().parents[2] / "scripts"),
]

import common  # noqa: E402
from smoke import EXPECTED_SPANS  # noqa: E402

LOAD_SCRIPT = Path(__file__).with_name("burst.js")
TRACED_MODES = ["otel-sync", "otel-batch", "uds"]
# scale-to-zero: Knative stops idle pods. pending: the pods are stopped while spans are still
# buffered. crash: the function process is killed while spans are buffered (decision 0005).
CASES = ["scale-to-zero", "pending", "crash"]
# Large enough that a burst never fills a batch, so spans leave only on the timer or at shutdown.
BUFFERED_SPANS = 4096


def pending_env(mode, delay_seconds):
    """Return the function's and the sidecar's settings that keep spans in memory (R3).

    Both modes get the same delay and the same batch size, so neither exports earlier.
    """
    if mode == "otel-batch":
        return [
            ("OTEL_BSP_SCHEDULE_DELAY", str(delay_seconds * 1000)),
            ("OTEL_BSP_MAX_QUEUE_SIZE", str(BUFFERED_SPANS)),
            ("OTEL_BSP_MAX_EXPORT_BATCH_SIZE", str(BUFFERED_SPANS)),
        ], []
    if mode == "uds":
        return [], [
            ("SLTRACE_FLUSH_INTERVAL", f"{delay_seconds}s"),
            ("SLTRACE_BATCH_SIZE", str(BUFFERED_SPANS)),
            ("SLTRACE_BUFFER_CAPACITY", str(BUFFERED_SPANS)),
        ]
    return [], []  # otel-sync never holds a finished span.


def jaeger_span_names(jaeger, trace_id):
    """Return the names of a trace's spans, or an empty list if Jaeger doesn't have it."""
    for attempt in range(5):
        try:
            with urllib.request.urlopen(f"{jaeger}/api/traces/{trace_id}", timeout=15) as response:
                traces = json.load(response)["data"]
            return [span["operationName"] for trace in traces for span in trace["spans"]]
        except urllib.error.HTTPError as error:
            if error.code == 404:
                return []
            problem = error
        except OSError as error:
            problem = error
        time.sleep(2 * attempt)
    # An unreachable Jaeger must not look like lost spans.
    raise common.ExperimentError(f"Jaeger doesn't answer at {jaeger}: {problem}")


def completeness(orders, spans_by_trace):
    """Compare each accepted order's spans with the expected ones, counting each span once (R7)."""
    missing = Counter()
    complete = unexpected = 0
    incomplete_orders = []
    for order in orders:
        received = Counter(spans_by_trace.get(order["trace_id"], []))
        lost = [name for name in EXPECTED_SPANS if name not in received]
        unexpected += sum(received.values()) - (len(EXPECTED_SPANS) - len(lost))
        missing.update(lost)
        if lost:
            incomplete_orders.append({**order, "missing": lost})
        else:
            complete += 1
    expected = len(orders) * len(EXPECTED_SPANS)
    received_total = expected - missing.total()
    return {
        "expected_spans": expected,
        "received_spans": received_total,
        "span_delivery_rate": received_total / expected if expected else None,
        "complete_traces": complete,
        "request_completeness": complete / len(orders) if orders else None,
        "missing_by_span": dict(missing),
        "duplicate_or_unexpected_spans": unexpected,
        "incomplete_orders": incomplete_orders,
    }


class LogFollower:
    """Saves the containers' logs until they stop, for SC6's counts and for export errors."""

    def __init__(self, directory):
        self.directory = directory
        self.processes = {}
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._loop, daemon=True)

    def _follow_new_containers(self):
        for pod in common.function_pods():
            for status in pod.get("status", {}).get("containerStatuses", []):
                key = (pod["metadata"]["name"], status["name"])
                started = "running" in status.get("state", {})
                if status["name"] == "queue-proxy" or not started or key in self.processes:
                    continue
                with (self.directory / f"{key[0]}-{key[1]}.log").open("wb") as file:
                    self.processes[key] = subprocess.Popen(
                        ["kubectl", "logs", "-f", "-n", common.NAMESPACE, key[0], "-c", key[1]],
                        stdout=file,
                        stderr=subprocess.DEVNULL,
                    )

    def _loop(self):
        while not self._stop.wait(2):
            try:
                self._follow_new_containers()
            except common.ExperimentError as error:
                print(f"WARNING: couldn't follow the logs: {error}", flush=True)

    def __enter__(self):
        self.directory.mkdir(parents=True, exist_ok=True)
        self._thread.start()
        return self

    def __exit__(self, *_):
        self._stop.set()
        self._thread.join()
        for process in self.processes.values():
            process.terminate()


def stop_pods(timeout):
    """Delete every function pod, which sends SIGTERM after the queue-proxy has drained (R1)."""
    names = {pod["metadata"]["name"] for pod in common.function_pods()}
    if not names:
        raise common.ExperimentError("No pod left to stop: it scaled down by itself already")
    common.run(
        ["kubectl", "delete", "pods", "-n", common.NAMESPACE, "--wait=false", *sorted(names)]
    )
    common.poll(
        "the deleted pods stop",
        lambda: not names & {pod["metadata"]["name"] for pod in common.function_pods()},
        timeout,
        interval=3,
    )
    return len(names)


def function_restarts():
    """Return {pod: restart count of its function container}."""
    return {
        pod["metadata"]["name"]: status["restartCount"]
        for pod in common.function_pods()
        for status in pod.get("status", {}).get("containerStatuses", [])
        if status["name"] == "function"
    }


KILL_FUNCTIONS = (
    "for c in $(crictl ps -q --name '^function$' "
    "--label io.kubernetes.pod.namespace=functions); do "
    'kill -9 "$(crictl inspect -o go-template --template "{{.info.pid}}" "$c")" && echo killed; '
    "done"
)


def crash_functions(timeout):
    """Kill every function process with SIGKILL, as a crash or an out-of-memory kill would.

    The kill comes from the kind node, because a process can't SIGKILL its own container's
    PID 1. The sidecar and the queue-proxy keep running, and Kubernetes restarts the function.
    """
    before = function_restarts()
    nodes = [node["metadata"]["name"] for node in common.kubectl_json("get", "nodes")["items"]]
    killed = 0
    for node in nodes:  # In kind, each node is a Docker container with the node's name.
        result = common.output(["docker", "exec", node, "sh", "-c", KILL_FUNCTIONS])
        killed += result.split().count("killed")
    if killed < len(before):
        raise common.ExperimentError(f"Killed {killed} function processes of {len(before)} pods")

    def restarted():
        now = function_restarts()
        return all(now.get(pod, count) > count for pod, count in before.items())

    common.poll("Kubernetes restarts the killed functions", restarted, timeout)
    return killed


def measure(args, host, case, mode, repetition, directory):
    name = f"{case}-{mode}-run{repetition}"
    tag = f"{directory.name}-{name}"
    print(f"\n--- {name}", flush=True)
    common.wait_for_scale_to_zero(args.scale_down_timeout)
    jaeger = common.jaeger_state()

    with LogFollower(directory / f"{name}-logs"):
        requests_file = directory / f"{name}-requests.jsonl"
        common.run_k6(
            LOAD_SCRIPT,
            {
                "REQUESTS": args.requests,
                "VUS": args.vus,
                "TARGET": f"{args.gateway}/orders",
                "HOST": host,
                "TAG": tag,
            },
            directory / f"{name}-k6.json",
            requests_file,
        )
        lines = requests_file.read_text(encoding="utf-8").splitlines()
        requests = [json.loads(line) for line in lines if line]
        orders = [request for request in requests if request["accepted"]]
        if not orders:
            raise common.ExperimentError("order-api accepted no order")
        if any(not order["trace_id"] for order in orders):
            raise common.ExperimentError("order-api returned an order without a trace ID")

        accepted_ids = {order["order_id"] for order in orders}
        common.poll(
            f"{len(orders)} orders reach PostgreSQL",
            lambda: accepted_ids <= common.stored_orders(tag),
            args.drain_timeout,
        )

        def query_jaeger():
            traces = {order["trace_id"] for order in orders}
            return {trace: jaeger_span_names(args.jaeger, trace) for trace in traces}

        images = common.image_ids()
        before_stop = stopped = killed = None
        if case == "scale-to-zero":
            common.wait_for_scale_to_zero(args.scale_down_timeout)
        else:
            # Shows whether spans really were pending when the pods were stopped.
            before_stop = completeness(orders, query_jaeger())["received_spans"]
            if case == "crash":
                killed = crash_functions(args.scale_down_timeout)
            stopped = stop_pods(args.scale_down_timeout)

    # The pods that held this run's spans are gone, so only Jaeger can still be busy with them.
    print(f"Waiting {args.query_margin}s before querying Jaeger...", flush=True)
    time.sleep(args.query_margin)
    result = completeness(orders, query_jaeger())

    warnings = []
    if len(orders) < len(requests):
        warnings.append(f"{len(requests) - len(orders)} of {len(requests)} requests failed")
    if common.jaeger_state() != jaeger:
        warnings.append("Jaeger restarted during the run and lost its traces")
    if case != "scale-to-zero" and mode != "otel-sync" and before_stop == result["expected_spans"]:
        warnings.append("no span was pending when the pods stopped, so this run doesn't test loss")
    common.write_json(
        directory / f"{name}.json",
        {
            "experiment": "e2",
            "case": case,
            "mode": mode,
            "run": repetition,
            "requests": len(requests),
            "accepted": len(orders),
            "received_before_stop": before_stop,
            "stopped_pods": stopped,
            "killed_functions": killed,
            **result,
            "images": images,
            "warnings": warnings,
        },
    )
    print(
        f"Spans {result['span_delivery_rate']:.2%}, "
        f"complete traces {result['request_completeness']:.2%}, missing {result['missing_by_span']}"
    )
    for warning in warnings:
        print(f"WARNING: {warning}", flush=True)


def experiment(args):
    if "crash" in args.cases and shutil.which("docker") is None:
        raise common.ExperimentError("The crash case needs docker, to reach the kind node")
    directory = common.new_experiment("e2", vars(args))
    common.restart_jaeger()
    for repetition in range(1, args.runs + 1):
        for case in args.cases:
            for mode in common.mode_order(args.modes, repetition):
                function_env, sidecar_env = [], []
                if case != "scale-to-zero":
                    function_env, sidecar_env = pending_env(mode, args.pending_delay)
                overlay = directory / f"deploy-{case}-{mode}"
                common.deploy(mode, overlay, 0, args.max_scale, function_env, sidecar_env)
                host = common.order_api_host()
                common.check_pipeline(args.gateway, host, mode)
                measure(args, host, case, mode, repetition, directory)
    print(f"\nE2 finished. Next: python3 experiments/analysis/analyze.py {directory}")


def parse_args():
    parser = argparse.ArgumentParser(description=__doc__)
    common.add_common_arguments(parser, TRACED_MODES)
    parser.add_argument("--cases", nargs="+", choices=CASES, default=CASES)
    parser.add_argument("--requests", type=common.positive_int, default=200)
    parser.add_argument("--vus", type=common.positive_int, default=20)
    parser.add_argument("--jaeger", default="http://localhost:16686")
    parser.add_argument(
        "--pending-delay",
        type=common.positive_int,
        default=300,
        help="export delay of otel-batch and of the sidecar in the pending and crash cases (s)",
    )
    parser.add_argument("--query-margin", type=int, default=30, help="seconds")
    parser.add_argument("--drain-timeout", type=common.positive_int, default=300, help="seconds")
    parser.add_argument(
        "--scale-down-timeout", type=common.positive_int, default=600, help="seconds"
    )
    return parser.parse_args()


if __name__ == "__main__":
    common.main(experiment, parse_args())
