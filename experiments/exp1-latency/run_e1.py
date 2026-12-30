"""Experiment 1 (plan E1): response latency and in-function execution time of every mode."""

import argparse
import json
import re
import shutil
import sys
import threading
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import common  # noqa: E402

LOAD_SCRIPT = Path(__file__).with_name("load.js")
TIMERS = {
    "order-api": 'sltrace_execution_seconds_{}{{function="order-api"}}',
    "order-writer": 'sltrace_execution_seconds_{}{{function="order-writer"}}',
    "kafka-publish": "sltrace_kafka_publish_seconds_{}",
}


def parse_timers(text):
    """Return {timer: (sum, count)} from a function's /metrics."""
    values = dict(re.findall(r"^(sltrace_\S+) (\S+)$", text, re.MULTILINE))
    return {
        timer: (float(values[name.format("sum")]), float(values[name.format("count")]))
        for timer, name in TIMERS.items()
        if name.format("count") in values
    }


class TimerReader:
    """Adds up the functions' internal timers (PL4, PL6) over all pods.

    It reads each pod directly, so E1 doesn't need Prometheus running on the same laptop. During a
    run it reads every few seconds, because a pod that scales down takes its timers with it.
    """

    def __init__(self, interval):
        self.interval = interval
        self.latest = {}
        self._stop = threading.Event()

    def read(self):
        for pod in common.function_pods():
            name = pod["metadata"]["name"]
            path = f"/api/v1/namespaces/{common.NAMESPACE}/pods/{name}:8080/proxy/metrics"
            # A pod that is starting or stopping doesn't answer.
            text = common.quiet_output(["kubectl", "get", "--raw", path])
            if text:
                self.latest[name] = parse_timers(text)

    def _loop(self):
        while not self._stop.wait(self.interval):
            try:
                self.read()
            except common.ExperimentError as error:
                print(f"WARNING: couldn't read the timers: {error}", flush=True)

    def __enter__(self):
        self.read()
        self.before = dict(self.latest)
        self._thread = threading.Thread(target=self._loop, daemon=True)
        self._thread.start()
        return self

    def __exit__(self, *_):
        self._stop.set()
        self._thread.join()

    def result(self):
        """Read once more, and return the mean duration and number of calls since the start."""
        self.read()
        return timer_means(self.before, self.latest)


def timer_means(before, after):
    result = {}
    for timer in TIMERS:
        seconds = count = 0
        for pod, timers in after.items():
            end = timers.get(timer, (0, 0))
            start = before.get(pod, {}).get(timer, (0, 0))
            seconds += end[0] - start[0]
            count += end[1] - start[1]
        result[timer] = {"mean_ms": 1000 * seconds / count if count else None, "count": int(count)}
    return result


def measure_send_path(directory):
    """Time the client's send path in the functions' own image (CL7, K1), before any load runs."""
    if shutil.which("docker") is None:
        print("WARNING: no docker, so the UDS send time isn't measured", flush=True)
        return
    command = ["docker", "run", "--rm", "--network", "none", "--entrypoint", "python"]
    command += ["dev.local/order-api:dev", "/app/client/bench/send_path.py", "--json"]
    result = json.loads(common.output(command, timeout=120))
    common.write_json(directory / "send-path.json", result)
    print(f"UDS send time per order: {result['per_order_mean_ms']:.3f} ms on average", flush=True)


def run_name(mode, rate, repetition):
    return f"{mode}-rate{rate}-run{repetition}"


def measure(args, host, mode, rate, repetition, directory):
    """Run the load once and write the result. Return the number of orders, warm-up included."""
    name = run_name(mode, rate, repetition)
    tag = common.run_tag(directory, name)
    print(f"\n--- {name}", flush=True)
    env = {"RATE": rate, "TARGET": f"{args.gateway}/orders", "HOST": host}

    common.restart_jaeger()
    warmup_tag = f"{tag}-warmup"
    warmup = common.run_k6(
        LOAD_SCRIPT,
        {**env, "DURATION": args.warmup, "TAG": warmup_tag},
        directory / f"{name}-warmup-k6.json",
    )
    warmup_accepted = common.k6_count(warmup, "accepted_requests")
    common.wait_for_orders(warmup_tag, warmup_accepted, args.drain_timeout)

    jaeger = common.jaeger_state()
    with TimerReader(args.timer_interval) as reader:
        metrics = common.run_k6(
            LOAD_SCRIPT,
            {**env, "DURATION": args.duration, "TAG": tag},
            directory / f"{name}-k6.json",
        )
        load = common.load_summary(metrics)
        sent_at = time.monotonic()
        stored = common.wait_for_orders(tag, load["accepted"], args.drain_timeout)
        drain_seconds = time.monotonic() - sent_at
    execution = reader.result()
    traces, trace_warning = common.check_traces(args, mode, tag)

    warnings = common.load_warnings(load)
    if trace_warning:
        warnings.append(trace_warning)
    if common.jaeger_state() != jaeger:
        warnings.append("Jaeger restarted during the run")
    for timer in ("order-api", "order-writer"):
        count = execution[timer]["count"]
        if count < 0.99 * load["accepted"]:
            warnings.append(f"the {timer} timer covers {count} of {load['accepted']} orders")
        # A few more calls than orders is normal: Kafka may deliver an order twice. Many more
        # mean that the first read of a pod failed, so its timer includes the warm-up.
        elif count > 1.02 * load["accepted"] + 10:
            warnings.append(
                f"the {timer} timer counted {count} calls for {load['accepted']} orders, "
                "so it may include the warm-up"
            )
    common.write_json(
        directory / f"{name}.json",
        {
            "experiment": "e1",
            "mode": mode,
            "rate": rate,
            "run": repetition,
            "load": load,
            "stored_orders": stored,
            "drain_seconds": drain_seconds,
            "execution": execution,
            "traces": traces,
            "images": common.image_ids(),
            "warnings": warnings,
        },
    )
    for warning in warnings:
        print(f"WARNING: {warning}", flush=True)
    return warmup_accepted + load["accepted"]


def measure_mode(args, series, mode, rates, repetition):
    """Deploy a mode once and measure every rate on it."""
    directory = series.directory
    name = f"{mode}-run{repetition}"
    common.deploy(
        mode,
        directory / f"deploy-{mode}",
        1,
        args.max_scale,
        sidecar_env=common.sidecar_env(args, mode),
    )
    host = common.order_api_host()
    logs_directory = directory / f"{name}-{time.time_ns()}-logs"
    with common.LogFollower(logs_directory) as logs:
        common.check_pipeline(args.gateway, host, mode)
        orders = [1]  # The order from check_pipeline.
        for rate in rates:
            orders.append(None)  # Stays None if the run fails.
            with series.attempt(run_name(mode, rate, repetition)):
                orders[-1] = measure(args, host, mode, rate, repetition, directory)
        if mode == "uds":  # The client and the sidecar log their counts when they stop.
            logs.before_stop()
            common.stop_pods(args.scale_down_timeout)
    if mode == "uds":
        total = None if None in orders else sum(orders)
        common.save_span_counts(directory, name, logs_directory, total)


def experiment(args):
    series = common.Series("e1", args)
    if not (series.directory / "send-path.json").exists():
        measure_send_path(series.directory)
    for repetition in range(1, args.runs + 1):
        for mode in common.mode_order(args.modes, repetition):
            rates = [r for r in args.rates if not series.done(run_name(mode, r, repetition))]
            if rates:
                with series.attempt(f"{mode}-run{repetition}"):
                    measure_mode(args, series, mode, rates, repetition)
    series.finish()


def parse_args():
    parser = argparse.ArgumentParser(description=__doc__)
    common.add_common_arguments(parser, common.MODES, runs=4)
    parser.add_argument(
        "--rates", type=common.int_list, default=[10, 30, 50], help="requests/s, e.g. 10,30,50"
    )
    parser.add_argument("--duration", type=common.duration, default="5m")
    parser.add_argument("--warmup", type=common.duration, default="1m", help="discarded")
    parser.add_argument("--timer-interval", type=common.positive_int, default=15, help="seconds")
    parser.add_argument("--drain-timeout", type=common.positive_int, default=300, help="seconds")
    parser.add_argument(
        "--scale-down-timeout", type=common.positive_int, default=600, help="seconds"
    )
    common.add_trace_check_arguments(parser)
    return parser.parse_args()


if __name__ == "__main__":
    common.main(experiment, parse_args())
