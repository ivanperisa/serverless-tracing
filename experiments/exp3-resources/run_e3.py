"""Experiment 3 (plan E3): memory, CPU, concurrency and replicas of every mode under stepped load.

Needs the cluster from `make up-full`, because the measurements come from Prometheus.
"""

import argparse
import json
import sys
import time
import urllib.parse
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import common  # noqa: E402

LOAD_SCRIPT = Path(__file__).with_name("stepped.js")

MEMORY = "container_memory_working_set_bytes"
CPU = "rate(container_cpu_usage_seconds_total{%s}[1m])"
FUNCTION_PODS = f'namespace="{common.NAMESPACE}",container=~"function|sidecar|queue-proxy"'
ANY_CONTAINER = 'container!=""'
SIDECAR = f'namespace="{common.NAMESPACE}",container="sidecar"'
QUERIES = {
    "sidecar_rss_bytes": f"container_memory_rss{{{SIDECAR}}}",
    "sidecar_cpu_cores": CPU % SIDECAR,
    "memory_bytes": f"sum by (container) ({MEMORY}{{{FUNCTION_PODS}}})",
    "cpu_cores": f"sum by (container) ({CPU % FUNCTION_PODS})",
    "cluster_memory_bytes": f"sum({MEMORY}{{{ANY_CONTAINER}}})",
    "cluster_cpu_cores": f"sum({CPU % ANY_CONTAINER})",
    "jaeger_memory_bytes": f'sum({MEMORY}{{namespace="observability",container="jaeger"}})',
    "concurrency": f'kn_revision_concurrency_stable{{k8s_namespace_name="{common.NAMESPACE}"}}',
    "desired_replicas": f'kn_revision_pods_desired{{k8s_namespace_name="{common.NAMESPACE}"}}',
    "replicas": f'kn_revision_pods_count{{k8s_namespace_name="{common.NAMESPACE}"}}',
}
SIDECAR_QUERIES = {"sidecar_rss_bytes", "sidecar_cpu_cores"}


def query_prometheus(query, start, end, step):
    """Query through the Kubernetes API, so that no port-forward is needed."""
    parameters = urllib.parse.urlencode({"query": query, "start": start, "end": end, "step": step})
    path = (
        "/api/v1/namespaces/monitoring/services/prometheus-operated:9090/proxy"
        f"/api/v1/query_range?{parameters}"
    )
    response = json.loads(common.output(["kubectl", "get", "--raw", path], timeout=120))
    if response.get("status") != "success":
        raise common.ExperimentError(f"Prometheus rejected {query}: {response}")
    return response["data"]["result"]


def collect(mode, start, end, step):
    """Return every query's series. A missing metric stops the run, so it can't read as 0."""
    series = {}
    for name, query in QUERIES.items():
        if name in SIDECAR_QUERIES and mode != "uds":
            continue
        series[name] = query_prometheus(query, start, end, step)
        if not series[name]:
            raise common.ExperimentError(f"Prometheus has no data for {name}: {query}")
    return series


def capped_functions(prometheus, revisions, max_scale):
    """Warn when Knative wanted more pods than max-scale allows, so that the cap hid replicas
    (K6, K7). The desired count isn't capped, so reaching the cap alone is fine."""
    warnings = []
    for function, revision in revisions.items():
        highest = max(
            (
                float(value)
                for entry in prometheus["desired_replicas"]
                if entry["metric"].get("kn_revision_name") == revision
                for _, value in entry["values"]
            ),
            default=0,
        )
        if max_scale and highest > max_scale:
            warnings.append(
                f"Knative wanted {highest:.0f} pods of {function}, but max-scale is {max_scale}"
            )
    return warnings


def step_windows(start, rates, ramp, step):
    """Return when each rate was held constant."""
    windows = []
    for rate in rates:
        windows.append({"rate": rate, "start": start + ramp, "end": start + ramp + step})
        start += ramp + step
    return windows


def measure(args, host, mode, revisions, name, repetition, directory):
    """Run the load once and write the result. Return the number of orders, warm-up included."""
    tag = common.run_tag(directory, name)
    print(f"\n--- {name}", flush=True)
    env = {
        "TARGET": f"{args.gateway}/orders",
        "HOST": host,
        "RAMP_DURATION": args.ramp_duration,
        "MAX_VUS": args.max_vus,
        "PREALLOCATED_VUS": min(100, args.max_vus),
    }

    common.restart_jaeger()
    warmup_tag = f"{tag}-warmup"
    warmup = common.run_k6(
        LOAD_SCRIPT,
        {**env, "RATES": args.rates[0], "STEP_DURATION": args.warmup, "TAG": warmup_tag},
        directory / f"{name}-warmup-k6.json",
    )
    warmup_accepted = common.k6_count(warmup, "accepted_requests")
    common.wait_for_orders(warmup_tag, warmup_accepted, args.drain_timeout)

    jaeger = common.jaeger_state()
    start = time.time()
    metrics = common.run_k6(
        LOAD_SCRIPT,
        {
            **env,
            "RATES": ",".join(map(str, args.rates)),
            "STEP_DURATION": args.step_duration,
            "TAG": tag,
        },
        directory / f"{name}-k6.json",
    )
    end = time.time()
    load = common.load_summary(metrics)
    images = common.image_ids()
    stored = common.wait_for_orders(tag, load["accepted"], args.drain_timeout)
    drain_seconds = time.time() - end
    traces, trace_warning = common.check_traces(args, mode, tag)

    warnings = common.load_warnings(load)
    if trace_warning:
        warnings.append(trace_warning)
    if common.jaeger_state() != jaeger:
        warnings.append("Jaeger restarted during the run")
    # Prometheus scrapes every 15 to 30 s, so the last samples arrive later.
    time.sleep(args.scrape_margin)
    windows = step_windows(
        start,
        args.rates,
        common.parse_seconds(args.ramp_duration),
        common.parse_seconds(args.step_duration),
    )
    prometheus = collect(mode, start, end, args.prometheus_step)
    warnings += capped_functions(prometheus, revisions, args.max_scale)
    common.write_json(
        directory / f"{name}.json",
        {
            "experiment": "e3",
            "mode": mode,
            "run": repetition,
            "revisions": revisions,
            "start": start,
            "end": end,
            "steps": windows,
            "load": load,
            "stored_orders": stored,
            "drain_seconds": drain_seconds,
            "traces": traces,
            "prometheus": prometheus,
            "images": images,
            "warnings": warnings,
        },
    )
    for warning in warnings:
        print(f"WARNING: {warning}", flush=True)
    return warmup_accepted + load["accepted"]


def measure_mode(args, mode, name, repetition, directory):
    overlay = directory / f"deploy-{mode}"
    environment = common.sidecar_env(args, mode)
    revisions = common.deploy(mode, overlay, 1, args.max_scale, sidecar_env=environment)
    host = common.order_api_host()
    logs_directory = directory / f"{name}-{time.time_ns()}-logs"
    with common.LogFollower(logs_directory) as logs:
        common.check_pipeline(args.gateway, host, mode)
        orders = 1 + measure(args, host, mode, revisions, name, repetition, directory)
        if mode == "uds":  # The client and the sidecar log their counts when they stop.
            logs.before_stop()
            common.stop_pods(args.scale_down_timeout)
    if mode == "uds":
        common.save_span_counts(directory, name, logs_directory, orders)


def experiment(args):
    # Fails right away if the cluster has no Prometheus.
    query_prometheus("up", time.time() - 60, time.time(), args.prometheus_step)
    series = common.Series("e3", args)
    for repetition in range(1, args.runs + 1):
        for mode in common.mode_order(args.modes, repetition):
            name = f"{mode}-run{repetition}"
            if not series.done(name):
                with series.attempt(name):
                    measure_mode(args, mode, name, repetition, series.directory)
    series.finish()


def parse_args():
    parser = argparse.ArgumentParser(description=__doc__)
    common.add_common_arguments(parser, common.MODES, runs=4)
    parser.add_argument(
        "--rates", type=common.int_list, default=[10, 25, 50, 75, 100, 150], help="requests/s"
    )
    parser.add_argument("--step-duration", type=common.duration, default="2m")
    parser.add_argument("--ramp-duration", type=common.duration, default="10s")
    parser.add_argument("--warmup", type=common.duration, default="2m", help="discarded")
    parser.add_argument("--max-vus", type=common.positive_int, default=500)
    parser.add_argument("--prometheus-step", type=common.positive_int, default=5, help="seconds")
    parser.add_argument("--scrape-margin", type=int, default=45, help="seconds")
    parser.add_argument("--drain-timeout", type=common.positive_int, default=600, help="seconds")
    parser.add_argument(
        "--scale-down-timeout", type=common.positive_int, default=600, help="seconds"
    )
    common.add_trace_check_arguments(parser)
    return parser.parse_args()


if __name__ == "__main__":
    common.main(experiment, parse_args())
