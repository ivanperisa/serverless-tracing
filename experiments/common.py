"""Shared by the three experiment runners: deploying a mode, k6, pods, PostgreSQL and run metadata.

Standard library only, so the runners work on a plain Python 3 in WSL, Linux, macOS or Windows.
"""

import json
import os
import platform
import re
import shutil
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request
from collections import Counter
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

from smoke import EXPECTED_SPANS  # noqa: E402  The same four spans that `make smoke` checks.

RESULTS_DIR = ROOT / "experiments" / "results"
OVERLAYS_DIR = ROOT / "deploy" / "functions" / "overlays"

MODES = ["none", "otel-sync", "otel-batch", "uds"]
SERVICES = ["order-api", "order-writer"]
NAMESPACE = "functions"
POD_SELECTOR = "serving.knative.dev/service in (order-api,order-writer)"
REVISION_LABEL = "serving.knative.dev/revision"
KUBE_CONTEXT = "kind-sltrace"
MAX_FAILURES_IN_A_ROW = 3


class ExperimentError(RuntimeError):
    """This run can't give a valid result."""


class SeriesAborted(RuntimeError):
    """Something is wrong with more than one run, so the experiment stops."""


# --- Commands -----------------------------------------------------------------------------------


def run(command, **kwargs):
    """Run a command and show it, with its output going to the terminal."""
    print(f"$ {' '.join(map(str, command))}", flush=True)
    subprocess.run(command, cwd=ROOT, check=True, **kwargs)


def output(command, timeout=60, attempts=3):
    """Run a command quietly and return what it prints.

    A failed call is tried again a few times, because one slow answer from the API server must
    not end hours of measurements. Use attempts=1 for a command that must not run twice.
    """
    for attempt in range(1, attempts + 1):
        try:
            result = subprocess.run(
                command, cwd=ROOT, capture_output=True, text=True, encoding="utf-8", timeout=timeout
            )
            problem = result.stderr.strip()
            if result.returncode == 0:
                return result.stdout
        except subprocess.TimeoutExpired:
            problem = f"no answer within {timeout}s"
        if attempt < attempts:
            time.sleep(5 * attempt)
    raise ExperimentError(f"{' '.join(map(str, command))} failed: {problem}")


def kubectl_json(*args):
    return json.loads(output(["kubectl", *args, "-o", "json"]))


def poll(description, check, timeout, interval=2):
    """Call check until it returns something truthy. Raise if it takes longer than timeout.

    An error inside check counts as "not yet", so a single failed call doesn't end the run.
    """
    deadline = time.monotonic() + timeout
    problem = None
    while True:
        try:
            result = check()
        except (ExperimentError, OSError, ValueError, subprocess.SubprocessError) as error:
            result, problem = None, error
            print(f"WARNING: {description}: {error}. Trying again.", flush=True)
        if result:
            return result
        if time.monotonic() > deadline:
            reason = f" The last error was: {problem}" if problem else ""
            raise ExperimentError(f"Timed out after {timeout}s: {description}.{reason}")
        time.sleep(interval)


def check_tools():
    missing = [tool for tool in ("kubectl", "k6") if shutil.which(tool) is None]
    if missing:
        raise ExperimentError(f"Missing required tools: {', '.join(missing)}")


def check_context():
    """Make sure that nothing is deployed to another cluster by accident."""
    context = output(["kubectl", "config", "current-context"], attempts=1).strip()
    if context != KUBE_CONTEXT:
        raise ExperimentError(
            f"kubectl points to {context}. Run: kubectl config use-context {KUBE_CONTEXT}"
        )


# --- Deploying a mode ---------------------------------------------------------------------------


def write_overlay(mode, directory, annotations, function_env=(), sidecar_env=()):
    """Write a Kustomize layer on top of the mode's overlay, without changing any file in deploy/.

    The annotations are the same for every mode, because a difference in autoscaling between modes
    would make the results invalid (PF10, R5, R6).
    """
    template = "/spec/template"
    operations = [
        {
            "op": "add",
            "path": f"{template}/metadata/annotations/{name.replace('/', '~1')}",
            "value": value,
        }
        for name, value in annotations.items()
    ]
    for container, variables in ((0, function_env), (1, sidecar_env)):
        operations += [
            {
                "op": "add",
                "path": f"{template}/spec/containers/{container}/env/-",
                "value": {"name": name, "value": value},
            }
            for name, value in variables
        ]
    directory.mkdir(parents=True, exist_ok=True)
    overlay = os.path.relpath(OVERLAYS_DIR / mode, directory)
    kustomization = {
        "apiVersion": "kustomize.config.k8s.io/v1beta1",
        "kind": "Kustomization",
        "resources": [Path(overlay).as_posix()],
        "patches": [
            {
                "target": {"group": "serving.knative.dev", "kind": "Service"},
                "patch": json.dumps(operations),
            }
        ],
    }
    # JSON is valid YAML, so this needs no YAML library.
    (directory / "kustomization.yaml").write_text(
        json.dumps(kustomization, indent=2) + "\n", encoding="utf-8"
    )


def ready_revisions():
    """Return {service: revision} once both services serve their newest revision, otherwise None."""
    items = kubectl_json("get", "ksvc", *SERVICES, "-n", NAMESPACE)["items"]
    revisions = {}
    for item in items:
        status = item.get("status", {})
        ready = any(
            condition["type"] == "Ready" and condition["status"] == "True"
            for condition in status.get("conditions", [])
        )
        # Right after an apply, Ready still describes the previous revision.
        current = status.get("observedGeneration") == item["metadata"]["generation"]
        newest = status.get("latestCreatedRevisionName")
        if not (ready and current and newest == status.get("latestReadyRevisionName")):
            return None
        revisions[item["metadata"]["name"]] = newest
    return revisions


def function_pods():
    return kubectl_json("get", "pods", "-n", NAMESPACE, "-l", POD_SELECTOR)["items"]


def deploy(mode, directory, min_scale, max_scale=None, function_env=(), sidecar_env=()):
    """Deploy a mode and wait until only its pods are left. Return its revisions."""
    print(f"\n=== Deploying mode {mode} (min-scale {min_scale})", flush=True)
    # Always written, so that a min-scale patched in by hand can't survive.
    annotations = {
        "autoscaling.knative.dev/min-scale": str(min_scale),
        "autoscaling.knative.dev/max-scale": str(max_scale or 0),  # 0 means no limit.
    }
    write_overlay(mode, directory, annotations, function_env, sidecar_env)
    run(["kubectl", "apply", "-k", str(directory)])
    revisions = poll(f"{mode} is ready", ready_revisions, 300)

    def old_pods_gone():
        return all(
            pod["metadata"]["labels"].get(REVISION_LABEL) in revisions.values()
            for pod in function_pods()
        )

    # Pods of the previous mode take minutes to stop, and would count towards this one.
    print("Waiting for the previous revision's pods to stop...", flush=True)
    poll("the previous revision's pods stop", old_pods_gone, 600, interval=5)
    return revisions


def stop_pods(timeout):
    """Delete every function pod, which sends SIGTERM after the queue-proxy has drained (R1)."""
    names = {pod["metadata"]["name"] for pod in function_pods()}
    if not names:
        raise ExperimentError("No pod left to stop: it scaled down by itself already")
    run(["kubectl", "delete", "pods", "-n", NAMESPACE, "--wait=false", *sorted(names)])
    poll(
        "the deleted pods stop",
        lambda: not names & {pod["metadata"]["name"] for pod in function_pods()},
        timeout,
        interval=3,
    )
    return len(names)


def wait_for_scale_to_zero(timeout):
    print("Waiting for both functions to scale to zero...", flush=True)
    poll("both functions scale to zero", lambda: not function_pods(), timeout, interval=3)


# --- Logs and span counts -----------------------------------------------------------------------


class LogFollower:
    """Saves the containers' logs until they stop, for the span counts (CL5, SC6) and for errors."""

    def __init__(self, directory):
        self.directory = directory
        self.processes = {}
        self._pods_stop = False
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._loop, daemon=True)

    def _follow_new_containers(self):
        for pod in function_pods():
            for status in pod.get("status", {}).get("containerStatuses", []):
                name, container = pod["metadata"]["name"], status["name"]
                key = (name, container, status.get("restartCount", 0))
                started = "running" in status.get("state", {})
                if container == "queue-proxy" or not started or key in self.processes:
                    continue
                with (self.directory / "{}.{}.{}.log".format(*key)).open("wb") as file:
                    self.processes[key] = subprocess.Popen(
                        ["kubectl", "logs", "-f", "-n", NAMESPACE, name, "-c", container],
                        stdout=file,
                        stderr=subprocess.DEVNULL,
                    )

    def _loop(self):
        while not self._stop.wait(2):
            try:
                self._follow_new_containers()
            except ExperimentError as error:
                print(f"WARNING: couldn't follow the logs: {error}", flush=True)

    def before_stop(self):
        """Call this right before the pods stop. Kubernetes replaces deleted pods, and those
        replacements don't belong to the run, so no new container is followed from here on."""
        self._stop.set()
        self._thread.join()
        self._follow_new_containers()
        self._pods_stop = True

    def __enter__(self):
        self.directory.mkdir(parents=True, exist_ok=True)
        self._thread.start()
        return self

    def __exit__(self, *_):
        self._stop.set()
        self._thread.join()
        # The last lines hold the counts, so give kubectl a moment to write them.
        deadline = time.monotonic() + (10 if self._pods_stop else 0)
        for process in self.processes.values():
            try:
                process.wait(max(0, deadline - time.monotonic()))
            except subprocess.TimeoutExpired:
                process.terminate()


def span_counts(directory, orders):
    """Add up the counts that the client and the sidecar logged when they stopped (uds only).

    orders is how many orders these pods handled, or None if that isn't known. A container that
    logged no counts, for example because it was killed, is listed and never counted as 0.
    """
    totals = {"client": Counter(), "sidecar": Counter()}
    missing = []
    for path in sorted(directory.glob("*.log")):
        part = "sidecar" if path.name.split(".")[1] == "sidecar" else "client"
        lines = re.findall(
            rf"{part} span counts(.*)", path.read_text(encoding="utf-8", errors="replace")
        )
        if lines:
            totals[part].update(
                {name: int(value) for name, value in re.findall(r"(\w+)=(\d+)", lines[-1])}
            )
        else:
            missing.append(path.stem)
    expected = None if orders is None else orders * len(EXPECTED_SPANS)
    unexplained = None
    if expected is not None and not missing and totals["sidecar"]:
        unexplained = expected - totals["sidecar"]["received"] - totals["client"]["dropped"]
    return {
        "expected": expected,
        "client": dict(totals["client"]),
        "sidecar": dict(totals["sidecar"]),
        "unexplained": unexplained,
        "containers_without_counts": missing,
    }


def span_count_warnings(counts):
    warnings = []
    for part in ("client", "sidecar"):
        if dropped := counts[part].get("dropped", 0):
            warnings.append(f"the {part} dropped {dropped} spans")
    if (counts["unexplained"] or 0) > 0:
        warnings.append(f"{counts['unexplained']} spans never reached the sidecar, unexplained")
    return warnings


def save_span_counts(directory, name, logs_directory, orders):
    """Write the counts of one deployment in E1 or E3. They cover its warm-ups too."""
    counts = span_counts(logs_directory, orders)
    write_json(directory / f"{name}-{time.time_ns()}-spans.json", {"name": name, **counts})
    for warning in span_count_warnings(counts):
        print(f"WARNING: {name}: {warning}", flush=True)


# --- Jaeger, PostgreSQL and the gateway ---------------------------------------------------------


def restart_jaeger():
    """Start with an empty Jaeger.

    It keeps every trace in memory, so a long series of runs would fill its memory limit. It would
    then restart in the middle of a run and slow down or fail the exports of some modes only.
    """
    run(["kubectl", "rollout", "restart", "deployment/jaeger", "-n", "observability"])
    run(
        ["kubectl", "rollout", "status", "deployment/jaeger"]
        + ["-n", "observability", "--timeout=180s"]
    )


def jaeger_state():
    """Identify the running Jaeger containers. If this changes during a run, traces were lost.

    Returns a non-empty list, so that poll() can retry it.
    """
    pods = kubectl_json("get", "pods", "-n", "observability", "-l", "app=jaeger")["items"]
    return sorted(
        (pod["metadata"]["name"], status["restartCount"])
        for pod in pods
        if "deletionTimestamp" not in pod["metadata"]
        for status in pod.get("status", {}).get("containerStatuses", [])
    ) or [("no running Jaeger", 0)]


def psql(query):
    return output(
        ["kubectl", "exec", "-n", "data", "deploy/postgres", "--"]
        + ["psql", "-U", "orders", "-d", "orders", "-tA", "-c", query]
    ).split()


def stored_orders(tag):
    """Return the IDs of a run's orders in PostgreSQL. Every run uses its tag as the order's item,
    so the functions don't need to know about experiments."""
    return set(psql(f"SELECT order_id FROM orders WHERE item = '{tag}'"))


def count_stored_orders(tag):
    return int(psql(f"SELECT count(*) FROM orders WHERE item = '{tag}'")[0])


def wait_for_orders(tag, expected, timeout):
    """Wait until order-writer has stored every accepted order (R7). Return how many there are."""
    print(f"Waiting for {expected} orders to reach PostgreSQL...", flush=True)

    def stored():
        count = count_stored_orders(tag)
        return (count,) if count >= expected else None

    return poll(f"{expected} orders tagged {tag} reach PostgreSQL", stored, timeout)[0]


# --- Checking traces in Jaeger ------------------------------------------------------------------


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
    raise ExperimentError(f"Jaeger doesn't answer at {jaeger}: {problem}")


def completeness(orders, spans_by_trace):
    """Compare each order's spans with the expected ones, counting each span once (R7)."""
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


def check_traces(args, mode, tag):
    """Check a random sample of a run's traces in Jaeger, so that lost spans don't go unnoticed
    in E1 and E3. Return the result and a warning, or None and None in none mode."""
    if mode == "none":
        return None, None
    # The sidecar and otel-batch export every few seconds at most, so this is enough.
    time.sleep(args.trace_margin)
    limit = f" LIMIT {args.trace_sample}" if args.trace_sample else ""
    trace_ids = psql(f"SELECT trace_id FROM orders WHERE item = '{tag}' ORDER BY random(){limit}")
    orders = [{"trace_id": trace_id} for trace_id in trace_ids]
    result = completeness(
        orders, {trace: jaeger_span_names(args.jaeger, trace) for trace in trace_ids}
    )
    result["sampled_orders"] = len(orders)
    result["incomplete_orders"] = result["incomplete_orders"][:20]
    warning = None
    if result["received_spans"] < result["expected_spans"]:
        warning = (
            f"{result['expected_spans'] - result['received_spans']} of "
            f"{result['expected_spans']} spans of {len(orders)} sampled orders aren't in Jaeger"
        )
    return result, warning


def order_api_host():
    """Ask Knative for the host name, because the domain depends on how the cluster was set up."""
    url = kubectl_json("get", "ksvc", "order-api", "-n", NAMESPACE)["status"]["url"]
    return url.split("://", 1)[1]


def check_pipeline(gateway, host, mode):
    """Send one order, so that a wrong address or mode fails here and not after a long run."""
    tag = f"check-{time.time_ns()}"
    request = urllib.request.Request(
        f"{gateway}/orders",
        data=json.dumps({"item": tag, "quantity": 1}).encode(),
        headers={"Host": host, "Content-Type": "application/json"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(request, timeout=90) as response:
            body = json.load(response)
    except (OSError, ValueError) as error:
        raise ExperimentError(
            f"order-api didn't accept an order at {gateway} with Host {host}: {error}"
        ) from error
    if bool(body.get("trace_id")) != (mode != "none"):
        raise ExperimentError(f"Deployed {mode}, but order-api answered {body}")
    wait_for_orders(tag, 1, 180)


# --- k6 -----------------------------------------------------------------------------------------


def run_k6(script, env, summary_file=None, console_file=None):
    """Run a k6 script. Return its metrics, or None without a summary file."""
    command = ["k6", "run", "--quiet"]
    for name, value in env.items():
        command += ["-e", f"{name}={value}"]
    if summary_file:
        command += ["--summary-export", str(summary_file)]
    if console_file:
        # Without raw, k6 wraps every console line in its own log format.
        command += ["--log-format", "raw", "--console-output", str(console_file)]
    command.append(str(script))
    run(command, env={**os.environ, "K6_NO_USAGE_REPORT": "true"})
    if not summary_file:
        return None
    return json.loads(Path(summary_file).read_text(encoding="utf-8"))["metrics"]


def k6_count(metrics, name):
    """Return a k6 counter. k6 leaves out counters that were never increased."""
    return int(metrics.get(name, {}).get("count", 0))


def load_summary(metrics):
    """Return the load-related values that E1 and E3 report."""
    duration = metrics["http_req_duration"]
    return {
        "requests": k6_count(metrics, "http_reqs"),
        "accepted": k6_count(metrics, "accepted_requests"),
        "dropped_iterations": k6_count(metrics, "dropped_iterations"),
        "throughput_rps": metrics["http_reqs"]["rate"],
        "response_ms": {
            "mean": duration["avg"],
            "p50": duration["med"],
            "p90": duration["p(90)"],
            "p95": duration["p(95)"],
            "p99": duration["p(99)"],
            "max": duration["max"],
        },
    }


def load_warnings(load):
    """Say what makes a load run incomparable with the others."""
    warnings = []
    failed = load["requests"] - load["accepted"]
    if failed:
        warnings.append(f"{failed} of {load['requests']} requests weren't accepted")
    if load["dropped_iterations"]:
        warnings.append(f"k6 couldn't send {load['dropped_iterations']} requests on time")
    return warnings


# --- Results and metadata (PF8) -----------------------------------------------------------------


def quiet_output(command):
    try:
        return output(command, timeout=20).rstrip()
    except (OSError, ExperimentError, subprocess.TimeoutExpired):
        return None


def metadata():
    docker = quiet_output(
        ["docker", "info", "--format", "{{.MemTotal}}|{{.NCPU}}|{{.OperatingSystem}}"]
    )
    parts = docker.split("|") if docker else []
    memory, cpus, system = parts if len(parts) == 3 else (None, None, None)
    return {
        "date": datetime.now(UTC).isoformat(timespec="seconds"),
        "commit": quiet_output(["git", "rev-parse", "HEAD"]),
        "uncommitted_changes": (quiet_output(["git", "status", "--porcelain"]) or "").splitlines(),
        "machine": platform.node(),
        "platform": platform.platform(),
        "cpu_count": os.cpu_count(),
        "docker_memory_bytes": int(memory) if memory else None,
        "docker_cpus": int(cpus) if cpus else None,
        "docker_system": system,
        "k6": quiet_output(["k6", "version"]),
    }


def image_ids():
    """Identify the images that really ran, because the dev tag doesn't change with the code."""
    return sorted(
        {
            f"{status['name']}: {status['imageID']}"
            for pod in function_pods()
            for status in pod.get("status", {}).get("containerStatuses", [])
            if status["name"] != "queue-proxy" and status.get("imageID")
        }
    )


def new_experiment(name, configuration):
    """Create the result directory and write the metadata that every final run needs."""
    experiment_id = f"{name}-{datetime.now():%Y%m%d-%H%M%S}"
    directory = RESULTS_DIR / experiment_id
    directory.mkdir(parents=True)
    write_json(
        directory / "metadata.json",
        {"experiment": name, "id": experiment_id, "configuration": configuration, **metadata()},
    )
    return directory


class Series:
    """The runs of one experiment. A failed run doesn't end the others, and --resume repeats
    only the runs that have no result yet."""

    def __init__(self, name, args):
        self.args = args
        self.failed = []
        self._in_a_row = 0
        if args.resume:
            self.directory = args.resume.resolve()
            self._resume(name)
        else:
            self.directory = new_experiment(name, settings(args))

    def _resume(self, name):
        path = self.directory / "metadata.json"
        try:
            old = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError) as error:
            raise ExperimentError(f"Can't resume {self.directory}: {error}") from error
        now = metadata()
        if old["experiment"] != name:
            raise ExperimentError(f"{self.directory} holds results of {old['experiment']}")
        for key in ("commit", "uncommitted_changes", "machine", "docker_memory_bytes"):
            if old[key] != now[key]:
                raise ExperimentError(
                    f"Can't resume: {key} was {old[key]} and is now {now[key]}. "
                    "The runs wouldn't be comparable, so start a new series."
                )
        # The settings always come from the first start, so that they can't differ.
        for key, value in old["configuration"].items():
            setattr(self.args, key, value)
        print(f"Resuming with the settings from {path}: {old['configuration']}", flush=True)
        write_json(path, {**old, "resumed": [*old.get("resumed", []), now["date"]]})

    def done(self, name):
        return (self.directory / f"{name}.json").exists()

    @contextmanager
    def attempt(self, name):
        """Record a failure inside this block and go on, unless several runs fail in a row."""
        try:
            yield
        except (
            ExperimentError,
            subprocess.SubprocessError,
            OSError,
            KeyError,
            ValueError,
        ) as error:
            problem = f"{type(error).__name__}: {error}"
            print(f"FAILED: {name}: {problem}", flush=True)
            entry = {"run": name, "date": datetime.now(UTC).isoformat(), "error": problem}
            with (self.directory / "failures.jsonl").open("a", encoding="utf-8") as file:
                file.write(json.dumps(entry) + "\n")
            self.failed.append(name)
            self._in_a_row += 1
            if self._in_a_row >= MAX_FAILURES_IN_A_ROW:
                raise SeriesAborted(
                    f"{self._in_a_row} failures in a row, the last one: {problem}\n"
                    f"Fix the cause, then continue with --resume {self.directory}"
                ) from error
        else:
            if self.done(name):
                self._in_a_row = 0

    def finish(self):
        if self.failed:
            raise SeriesAborted(
                f"These runs failed: {', '.join(self.failed)}\n"
                f"Repeat them with --resume {self.directory}"
            )
        print(f"\nFinished. Next: make analyze RESULTS={os.path.relpath(self.directory, ROOT)}")


def settings(args):
    return {name: value for name, value in vars(args).items() if name != "resume"}


def run_tag(directory, name):
    """Return the item of a run's orders. It is new for every attempt, so that a repeated run
    doesn't count the orders of the failed one."""
    return f"{directory.name}-{name}-{datetime.now():%H%M%S}"


def write_json(path, data):
    path.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")


def mode_order(modes, repetition):
    """Rotate the modes, so that a machine that slowly heats up doesn't favour one of them (R5)."""
    start = (repetition - 1) % len(modes)
    return modes[start:] + modes[:start]


def parse_seconds(text):
    """Convert a k6 duration such as 90s, 2m or 1m30s."""
    units = {"s": 1, "m": 60, "h": 3600}
    parts = re.findall(r"(\d+)([smh])", text)
    if not parts or "".join(number + unit for number, unit in parts) != text:
        raise ValueError(f"Not a duration such as 90s, 2m or 1m30s: {text}")
    return sum(int(number) * units[unit] for number, unit in parts)


# --- Command line -------------------------------------------------------------------------------


def positive_int(text):
    value = int(text)
    if value <= 0:
        raise ValueError(text)
    return value


def int_list(text):
    return [positive_int(part) for part in text.split(",")]


def duration(text):
    parse_seconds(text)
    return text


def sidecar_setting(text):
    if not re.fullmatch(r"SLTRACE_[A-Z_]+=\S+", text):
        raise ValueError(text)
    return text


def sidecar_env(args, mode):
    """Return the --sidecar-env settings as pairs. Only uds has a sidecar."""
    return [tuple(text.split("=", 1)) for text in args.sidecar_env] if mode == "uds" else []


def add_common_arguments(parser, modes, runs):
    parser.add_argument("--modes", nargs="+", choices=modes, default=modes)
    parser.add_argument("--runs", type=positive_int, default=runs, help="repetitions per mode")
    parser.add_argument(
        "--resume",
        type=Path,
        metavar="DIRECTORY",
        help="continue an interrupted series with its own settings, and run only what is missing",
    )
    parser.add_argument(
        "--sidecar-env",
        type=sidecar_setting,
        action="append",
        default=[],
        metavar="NAME=VALUE",
        help="a sidecar setting to test, such as SLTRACE_BATCH_SIZE=512 (SC8)",
    )
    parser.add_argument(
        "--gateway", default="http://localhost:8080", help="address of the Knative gateway"
    )
    parser.add_argument("--jaeger", default="http://localhost:16686", help="Jaeger's query API")
    parser.add_argument(
        "--max-scale",
        type=positive_int,
        default=5,
        help="cap the pods per function, the same for every mode (R6, PF10)",
    )


def add_trace_check_arguments(parser):
    parser.add_argument(
        "--trace-sample",
        type=int,
        default=300,
        help="orders per run whose traces are checked in Jaeger, 0 for all",
    )
    parser.add_argument(
        "--trace-margin", type=int, default=15, help="seconds before checking the traces"
    )


def main(experiment, args):
    """Run an experiment and turn expected failures into a short message."""
    try:
        check_tools()
        check_context()
        experiment(args)
    except (ExperimentError, SeriesAborted, subprocess.SubprocessError) as error:
        raise SystemExit(f"\nERROR: {error}") from error
    except KeyboardInterrupt:
        raise SystemExit("\nStopped. Finished runs are saved. Continue with --resume.") from None
