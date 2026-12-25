"""Shared by the three experiment runners: deploying a mode, k6, pods, PostgreSQL and run metadata.

Standard library only, so the runners work on a plain Python 3 in WSL, Linux, macOS or Windows.
"""

import json
import os
import platform
import re
import shutil
import subprocess
import time
import urllib.error
import urllib.request
from datetime import UTC, datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
RESULTS_DIR = ROOT / "experiments" / "results"
OVERLAYS_DIR = ROOT / "deploy" / "functions" / "overlays"

MODES = ["none", "otel-sync", "otel-batch", "uds"]
SERVICES = ["order-api", "order-writer"]
NAMESPACE = "functions"
POD_SELECTOR = "serving.knative.dev/service in (order-api,order-writer)"
REVISION_LABEL = "serving.knative.dev/revision"


class ExperimentError(RuntimeError):
    """The run can't give a valid result, so the experiment stops."""


# --- Commands -----------------------------------------------------------------------------------


def run(command, **kwargs):
    """Run a command and show it, with its output going to the terminal."""
    print(f"$ {' '.join(map(str, command))}", flush=True)
    subprocess.run(command, cwd=ROOT, check=True, **kwargs)


def output(command, timeout=60):
    """Run a command quietly and return what it prints."""
    result = subprocess.run(
        command, cwd=ROOT, capture_output=True, text=True, encoding="utf-8", timeout=timeout
    )
    if result.returncode != 0:
        raise ExperimentError(f"{' '.join(map(str, command))} failed: {result.stderr.strip()}")
    return result.stdout


def kubectl_json(*args):
    return json.loads(output(["kubectl", *args, "-o", "json"]))


def poll(description, check, timeout, interval=2):
    """Call check until it returns something truthy. Raise if it takes longer than timeout."""
    deadline = time.monotonic() + timeout
    while True:
        result = check()
        if result:
            return result
        if time.monotonic() > deadline:
            raise ExperimentError(f"Timed out after {timeout}s: {description}")
        time.sleep(interval)


def check_tools():
    missing = [tool for tool in ("kubectl", "k6") if shutil.which(tool) is None]
    if missing:
        raise ExperimentError(f"Missing required tools: {', '.join(missing)}")


# --- Deploying a mode ---------------------------------------------------------------------------


def env_pair(text):
    """argparse type for NAME=VALUE."""
    name, separator, value = text.partition("=")
    if not (name and separator):
        raise ValueError(text)
    return name, value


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


def wait_for_scale_to_zero(timeout):
    print("Waiting for both functions to scale to zero...", flush=True)
    poll("both functions scale to zero", lambda: not function_pods(), timeout, interval=3)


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
    """Identify the running Jaeger containers. If this changes during a run, traces were lost."""
    pods = kubectl_json("get", "pods", "-n", "observability", "-l", "app=jaeger")["items"]
    return sorted(
        (pod["metadata"]["name"], status["restartCount"])
        for pod in pods
        if "deletionTimestamp" not in pod["metadata"]
        for status in pod.get("status", {}).get("containerStatuses", [])
    )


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
    poll(
        f"{expected} orders tagged {tag} reach PostgreSQL",
        lambda: count_stored_orders(tag) >= expected,
        timeout,
    )
    return count_stored_orders(tag)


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
    memory, cpus, system = docker.split("|") if docker else (None, None, None)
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


def add_common_arguments(parser, modes):
    parser.add_argument("--modes", nargs="+", choices=modes, default=modes)
    parser.add_argument("--runs", type=positive_int, default=3, help="repetitions per mode")
    parser.add_argument(
        "--gateway", default="http://localhost:8080", help="address of the Knative gateway"
    )
    parser.add_argument(
        "--max-scale", type=positive_int, help="cap the pods per function, for every mode (R6)"
    )


def main(experiment, args):
    """Run an experiment and turn expected failures into a short message."""
    try:
        check_tools()
        experiment(args)
    except (ExperimentError, subprocess.SubprocessError) as error:
        raise SystemExit(f"\nERROR: {error}") from error
    except KeyboardInterrupt:
        raise SystemExit("\nStopped. Finished runs are saved.") from None
