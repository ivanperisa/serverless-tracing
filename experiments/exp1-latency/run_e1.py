
import argparse
import json
import shutil
import subprocess
from datetime import datetime
from pathlib import Path


ROOT = Path(__file__).resolve().parents[2]
LOAD_SCRIPT = ROOT / "experiments" / "exp1-latency" / "load.js"
RESULTS_DIR = ROOT / "experiments" / "results"
OVERLAYS_DIR = ROOT / "deploy" / "functions" / "overlays"

ALL_MODES = ["none", "otel-sync", "otel-batch", "uds"]
SERVICES = ["order-api", "order-writer"]


def run_command(command):
    print(f"\n$ {' '.join(map(str, command))}", flush=True)
    subprocess.run(command, cwd=ROOT, check=True)


def check_tools():
    missing = [
        tool for tool in ["kubectl", "k6"]
        if shutil.which(tool) is None
    ]
    if missing:
        raise RuntimeError(
            f"Missing required tools: {', '.join(missing)}"
        )


def set_min_scale(min_scale):
    annotation = "autoscaling.knative.dev/min-scale"

    for service in SERVICES:
        value = min_scale if min_scale == "1" else None

        patch = {
            "spec": {
                "template": {
                    "metadata": {
                        "annotations": {
                            annotation: value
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


def deploy(mode, min_scale):
    print(f"\n{'=' * 60}")
    print(f"Deploying mode: {mode}")
    print(f"{'=' * 60}")

    overlay = OVERLAYS_DIR / mode
    if not overlay.is_dir():
        raise FileNotFoundError(f"Overlay not found: {overlay}")

    run_command(["kubectl", "apply", "-k", str(overlay)])

    set_min_scale(min_scale)

    run_command([
        "kubectl", "wait", "ksvc",
        "--all",
        "-n", "functions",
        "--for=condition=Ready",
        "--timeout=180s",
    ])


def run_k6(rate, duration, target, summary_file=None):
    command = [
        "k6", "run",
        "-e", f"RATE={rate}",
        "-e", f"DURATION={duration}",
        "-e", f"TARGET={target}",
    ]

    if summary_file:
        command.extend(["--summary-export", str(summary_file)])

    command.append(str(LOAD_SCRIPT))
    run_command(command)


def run_experiment(args):
    RESULTS_DIR.mkdir(parents=True, exist_ok=True)

    # One identifier for all runs in this experiment.
    experiment_id = datetime.now().strftime("%Y%m%d-%H%M%S")

    for mode in args.modes:
        deploy(mode, args.min_scale)

        for run_number in range(1, args.runs + 1):
            print(f"\n--- {mode}: run {run_number}/{args.runs} ---")

            if args.warmup_duration != "0s":
                print(f"Warm-up: {args.warmup_duration}")
                run_k6(
                    args.rate,
                    args.warmup_duration,
                    args.target,
                )

            result_file = (
                RESULTS_DIR
                / f"exp1-{experiment_id}-{mode}-run{run_number}.json"
            )

            print(f"Measurement: {args.duration}")
            run_k6(
                args.rate,
                args.duration,
                args.target,
                result_file,
            )

            print(f"Saved: {result_file}")

    print("\nE1 experiment completed.")


def parse_args():
    parser = argparse.ArgumentParser(
        description="Run Experiment 1 across tracing modes."
    )

    parser.add_argument(
        "--modes",
        nargs="+",
        choices=ALL_MODES,
        default=ALL_MODES,
    )
    parser.add_argument("--rate", type=int, default=10)
    parser.add_argument("--duration", default="5m")
    parser.add_argument("--warmup-duration", default="30s")
    parser.add_argument("--runs", type=int, default=3)
    parser.add_argument(
        "--min-scale",
        choices=["0", "1"],
        default="1",
        help="Keep at least one replica warm (default: 1).",
    )
    parser.add_argument(
        "--target",
        default="http://localhost:18080/orders",
    )

    args = parser.parse_args()

    if args.rate <= 0 or args.runs <= 0:
        parser.error("--rate and --runs must be positive")

    return args


if __name__ == "__main__":
    args = parse_args()
    check_tools()
    run_experiment(args)
