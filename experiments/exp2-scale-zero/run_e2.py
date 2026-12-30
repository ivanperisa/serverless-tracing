"""Experiment 2 (plan E2): which spans reach Jaeger when Knative stops the pods."""

import argparse
import json
import shutil
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import common  # noqa: E402
from common import completeness  # noqa: E402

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


def function_containers():
    """Return {pod: (restart count, is it running)} of the function containers. Pods that are
    already stopping are left out, because Kubernetes doesn't restart their containers."""
    return {
        pod["metadata"]["name"]: (status["restartCount"], "running" in status.get("state", {}))
        for pod in common.function_pods()
        if "deletionTimestamp" not in pod["metadata"]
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
    before = {pod: count for pod, (count, running) in function_containers().items() if running}
    nodes = [node["metadata"]["name"] for node in common.kubectl_json("get", "nodes")["items"]]
    killed = 0
    for node in nodes:  # In kind, each node is a Docker container with the node's name.
        result = common.output(["docker", "exec", node, "sh", "-c", KILL_FUNCTIONS], attempts=1)
        killed += result.split().count("killed")
    if not killed:
        raise common.ExperimentError("Found no function process to kill")

    def restarted():
        # A pod that Knative removed in the meantime counts as done: it can't restart.
        # Right after the kill, a container is "terminated" with its old count: not done yet.
        now = function_containers()
        return all(
            pod not in now or (now[pod][0] > count and now[pod][1]) for pod, count in before.items()
        )

    common.poll("Kubernetes restarts the killed functions", restarted, timeout)
    return killed


def measure(args, host, case, mode, name, repetition, directory):
    tag = common.run_tag(directory, name)
    print(f"\n--- {name}", flush=True)
    common.wait_for_scale_to_zero(args.scale_down_timeout)
    jaeger = common.jaeger_state()

    logs_directory = directory / f"{name}-{time.time_ns()}-logs"
    with common.LogFollower(logs_directory) as logs:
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
            return {trace: common.jaeger_span_names(args.jaeger, trace) for trace in traces}

        images = common.image_ids()
        before_stop = stopped = killed = None
        if case == "scale-to-zero":
            common.wait_for_scale_to_zero(args.scale_down_timeout)
            logs.before_stop()
        else:
            # Shows whether spans really were pending when the pods were stopped.
            before_stop = completeness(orders, query_jaeger())["received_spans"]
            if case == "crash":
                killed = crash_functions(args.scale_down_timeout)
            logs.before_stop()
            stopped = common.stop_pods(args.scale_down_timeout)

    # The pods that held this run's spans are gone, so only Jaeger can still be busy with them.
    print(f"Waiting {args.query_margin}s before querying Jaeger...", flush=True)
    time.sleep(args.query_margin)
    result = completeness(orders, query_jaeger())

    counts = common.span_counts(logs_directory, len(orders)) if mode == "uds" else None

    warnings = common.span_count_warnings(counts) if counts else []
    if len(orders) < len(requests):
        warnings.append(f"{len(requests) - len(orders)} of {len(requests)} requests failed")
    if common.jaeger_state() != jaeger:
        warnings.append("Jaeger restarted during the run and lost its traces")
    if case != "scale-to-zero" and mode != "otel-sync" and before_stop:
        if before_stop == result["expected_spans"]:
            warnings.append("no span was pending when the pods stopped, so this run tests nothing")
        else:
            warnings.append(
                f"{before_stop} of {result['expected_spans']} spans were exported before the stop, "
                "so only the rest was tested"
            )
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
            "span_counts": counts,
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


def measure_mode(args, case, mode, name, repetition, directory):
    function_env, sidecar_env = [], common.sidecar_env(args, mode)
    if case != "scale-to-zero":
        function_env, pending = pending_env(mode, args.pending_delay)
        sidecar_env = list({**dict(sidecar_env), **dict(pending)}.items())
    overlay = directory / f"deploy-{case}-{mode}"
    common.deploy(mode, overlay, 0, args.max_scale, function_env, sidecar_env)
    host = common.order_api_host()
    common.check_pipeline(args.gateway, host, mode)
    measure(args, host, case, mode, name, repetition, directory)


def experiment(args):
    if "crash" in args.cases and shutil.which("docker") is None:
        raise common.ExperimentError("The crash case needs docker, to reach the kind node")
    series = common.Series("e2", args)
    common.restart_jaeger()
    for repetition in range(1, args.runs + 1):
        for case in args.cases:
            for mode in common.mode_order(args.modes, repetition):
                name = f"{case}-{mode}-run{repetition}"
                if not series.done(name):
                    with series.attempt(name):
                        measure_mode(args, case, mode, name, repetition, series.directory)
    series.finish()


def parse_args():
    parser = argparse.ArgumentParser(description=__doc__)
    common.add_common_arguments(parser, TRACED_MODES, runs=3)
    parser.add_argument("--cases", nargs="+", choices=CASES, default=CASES)
    parser.add_argument("--requests", type=common.positive_int, default=200)
    parser.add_argument("--vus", type=common.positive_int, default=20)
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
