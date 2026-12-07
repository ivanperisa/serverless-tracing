import argparse
import json
import re
import shutil
import subprocess
import time
import urllib.error
import urllib.request
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]

LOAD_SCRIPT = ROOT / "experiments" / "exp2-scale-zero" / "burst.js"
RESULTS_DIR = ROOT / "experiments" / "results"
OVERLAYS_DIR = ROOT / "deploy" / "functions" / "overlays"

ALL_MODES = ["otel-sync", "otel-batch", "uds"]
SERVICES = ["order-api", "order-writer"]

TARGET = "http://localhost:18080/orders"
JAEGER_URL = "http://localhost:16686"

TRACE_ID_PATTERN = re.compile(r"E2_TRACE_ID=([0-9a-f]{32})")


def run_command(command):
    print(f"\n$ {' '.join(map(str, command))}", flush=True)
    return subprocess.run(
        command,
        cwd=ROOT,
        check=True,
        text=True,
    )


def check_tools():
    missing = [
        tool for tool in ["kubectl", "k6"]
        if shutil.which(tool) is None
    ]
    if missing:
        raise RuntimeError(
            f"Missing required tools: {', '.join(missing)}"
        )


def deploy(mode):
    print(f"\n{'=' * 60}")
    print(f"Deploying mode: {mode}")
    print(f"{'=' * 60}")

    overlay = OVERLAYS_DIR / mode
    if not overlay.is_dir():
        raise FileNotFoundError(f"Overlay not found: {overlay}")

    run_command(["kubectl", "apply", "-k", str(overlay)])

    # Remove min-scale so Knative can scale the services to zero.
    annotation = "autoscaling.knative.dev/min-scale"

    for service in SERVICES:
        patch = {
            "spec": {
                "template": {
                    "metadata": {
                        "annotations": {
                            annotation: None
                        }
                    }
                }
            }
        }

        run_command([
            "kubectl", "patch", "ksvc", service,
            "-n", "functions",
            "--type=merge",
            "-p", json.dumps(patch),
        ])

    run_command([
        "kubectl", "wait", "ksvc",
        "--all",
        "-n", "functions",
        "--for=condition=Ready",
        "--timeout=180s",
    ])


def start_jaeger_port_forward():
    command = [
        "kubectl", "port-forward",
        "-n", "observability",
        "svc/jaeger",
        "16686:16686",
    ]

    print(f"\n$ {' '.join(command)}")

    process = subprocess.Popen(
        command,
        cwd=ROOT,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )

    deadline = time.time() + 30

    while time.time() < deadline:
        if process.poll() is not None:
            raise RuntimeError("Jaeger port-forward exited unexpectedly.")

        try:
            urllib.request.urlopen(
                f"{JAEGER_URL}/api/services",
                timeout=2,
            ).close()
            print("Jaeger is reachable at", JAEGER_URL)
            return process
        except (urllib.error.URLError, TimeoutError, OSError):
            time.sleep(1)

    process.terminate()
    raise TimeoutError("Jaeger port-forward did not become ready.")


def run_k6(requests, vus, run_id, summary_file, log_file):
    command = [
        "k6", "run",
        "-e", f"REQUESTS={requests}",
        "-e", f"VUS={vus}",
        "-e", f"TARGET={TARGET}",
        "-e", f"RUN_ID={run_id}",
        "--summary-export", str(summary_file),
        str(LOAD_SCRIPT),
    ]

    print(f"\n$ {' '.join(map(str, command))}")

    result = subprocess.run(
        command,
        cwd=ROOT,
        check=True,
        text=True,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
    )

    print(result.stdout)

    records = []

    for line in result.stdout.splitlines():
        if line.startswith("E2_RESULT="):
            records.append(
                json.loads(line[len("E2_RESULT="):])
            )

    log_file.write_text(result.stdout, encoding="utf-8")

    records_file = log_file.with_suffix(".jsonl")
    records_file.write_text(
        "".join(json.dumps(record) + "\n" for record in records),
        encoding="utf-8",
    )

    summary = json.loads(summary_file.read_text(encoding="utf-8"))

    accepted_requests = sum(
        record["accepted"] for record in records
    )

    trace_ids = sorted({
        record["trace_id"]
        for record in records
        if record["trace_id"]
    })

    return {
        "total_requests": len(records),
        "successful_requests": accepted_requests,
        "requests_without_trace_id": sum(
            record["accepted"] and not record["trace_id"]
            for record in records
        ),
        "trace_ids": trace_ids,
        "records_file": str(records_file.relative_to(ROOT)),
        "k6_summary": summary,
    }


def pods_exist(service):
    result = subprocess.run(
        [
            "kubectl", "get", "pods",
            "-n", "functions",
            "-l", f"serving.knative.dev/service={service}",
            "-o", "json",
        ],
        cwd=ROOT,
        check=True,
        text=True,
        capture_output=True,
    )

    pods = json.loads(result.stdout).get("items", [])
    return len(pods) > 0


def wait_for_scale_zero(timeout):
    print("\nWaiting for order-api and order-writer to scale to zero...")

    deadline = time.time() + timeout

    while time.time() < deadline:
        active = [
            service for service in SERVICES
            if pods_exist(service)
        ]

        if not active:
            print("Both services have scaled to zero.")
            return

        print(f"Still running: {', '.join(active)}")
        time.sleep(5)

    raise TimeoutError(
        f"Services did not scale to zero within {timeout}s."
    )



def query_trace(trace_id):
    url = f"{JAEGER_URL}/api/v3/traces/{trace_id}"

    try:
        with urllib.request.urlopen(url, timeout=10) as response:
            result = json.loads(response.read().decode("utf-8"))
    except urllib.error.HTTPError as error:
        if error.code == 404:
            return 0
        raise

    total_spans = 0

    for resource in result.get("resourceSpans", []):
        for scope in resource.get("scopeSpans", []):
            total_spans += len(scope.get("spans", []))

    return total_spans


def analyse_traces(trace_ids, successful_requests, expected_spans):
    trace_results = []

    for trace_id in trace_ids:
        span_count = query_trace(trace_id)

        trace_results.append({
            "trace_id": trace_id,
            "spans_received": span_count,
            "complete": span_count >= expected_spans,
        })

    total_spans = sum(
        item["spans_received"] for item in trace_results
    )

    expected_total_spans = successful_requests * expected_spans

    complete_traces = sum(
        item["complete"] for item in trace_results
    )

    span_delivery_rate = (
        total_spans / expected_total_spans
        if expected_total_spans else 0
    )

    request_completeness = (
        complete_traces / successful_requests
        if successful_requests else 0
    )

    return {
        "expected_spans": expected_total_spans,
        "received_spans": total_spans,
        "complete_traces": complete_traces,
        "span_delivery_rate": span_delivery_rate,
        "request_completeness": request_completeness,
        "traces": trace_results,
    }


def run_experiment(args):
    RESULTS_DIR.mkdir(parents=True, exist_ok=True)

    experiment_id = datetime.now().strftime("%Y%m%d-%H%M%S")
    port_forward = start_jaeger_port_forward()

    try:
        for mode in args.modes:
            deploy(mode)

            for run_number in range(1, args.runs + 1):
                run_id = f"{experiment_id}-{mode}-{run_number}"

                print(f"\n--- {mode}: run {run_number}/{args.runs} ---")

                summary_file = (
                    RESULTS_DIR / f"exp2-{run_id}-k6.json"
                )
                log_file = (
                    RESULTS_DIR / f"exp2-{run_id}.log"
                )
                result_file = (
                    RESULTS_DIR / f"exp2-{run_id}.json"
                )

                load_result = run_k6(
                    args.requests,
                    args.vus,
                    run_id,
                    summary_file,
                    log_file,
                )

                print(
                    f"\nAccepted requests: "
                    f"{load_result['successful_requests']}"
                )
                print(
                    f"Trace IDs captured: "
                    f"{len(load_result['trace_ids'])}"
                )

                wait_for_scale_zero(args.scale_down_timeout)

                print(
                    f"\nWaiting {args.query_margin}s "
                    "before querying Jaeger..."
                )
                time.sleep(args.query_margin)

                trace_result = analyse_traces(
                    load_result["trace_ids"],
                    load_result["successful_requests"],
                    args.expected_spans_per_order,
                )

                result = {
                    "experiment": "E2",
                    "mode": mode,
                    "run": run_number,
                    "timestamp": datetime.now().isoformat(),
                    "configuration": {
                        "requests": args.requests,
                        "vus": args.vus,
                        "expected_spans_per_order":
                            args.expected_spans_per_order,
                        "scale_down_timeout": args.scale_down_timeout,
                        "query_margin": args.query_margin,
                    },
                    **load_result,
                    **trace_result,
                }

                result_file.write_text(
                    json.dumps(result, indent=2),
                    encoding="utf-8",
                )

                print(f"\nResults saved: {result_file}")
                print(
                    f"Span delivery rate: "
                    f"{trace_result['span_delivery_rate']:.2%}"
                )
                print(
                    f"Request completeness: "
                    f"{trace_result['request_completeness']:.2%}"
                )

    finally:
        port_forward.terminate()
        port_forward.wait(timeout=10)

    print("\nE2 experiment completed.")


def parse_args():
    parser = argparse.ArgumentParser(
        description="Run Experiment 2: trace completeness during scale-to-zero."
    )

    parser.add_argument(
        "--modes",
        nargs="+",
        choices=ALL_MODES,
        default=ALL_MODES,
    )
    parser.add_argument("--requests", type=int, default=200)
    parser.add_argument("--vus", type=int, default=20)
    parser.add_argument("--runs", type=int, default=3)
    parser.add_argument("--scale-down-timeout", type=int, default=180)
    parser.add_argument("--query-margin", type=int, default=30)
    parser.add_argument(
        "--expected-spans-per-order",
        type=int,
        default=2,
        help="Provisional: one span from each function.",
    )

    args = parser.parse_args()

    if min(
        args.requests,
        args.vus,
        args.runs,
        args.scale_down_timeout,
        args.expected_spans_per_order,
    ) <= 0 or args.query_margin < 0:
        parser.error("Counts and timeouts must be positive; query margin may be zero.")

    return args


if __name__ == "__main__":
    args = parse_args()
    check_tools()
    run_experiment(args)
