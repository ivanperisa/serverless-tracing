"""Turns the results of E1, E2 and E3 into the KPI tables and figures of the report.

    make analyze                         # the newest results of each experiment
    make analyze RESULTS=results-dir...  # these results

Writes summary.md and the figures. Without matplotlib, it writes only the summary.
"""

import argparse
import json
import sys
from collections import defaultdict
from pathlib import Path
from statistics import mean

RESULTS_DIR = Path(__file__).resolve().parents[1] / "results"
MODES = ["none", "otel-sync", "otel-batch", "uds"]
CASES = ["scale-to-zero", "pending", "crash"]
FUNCTIONS = ["order-api", "order-writer"]
MB = 1e6
GB = 1e9
# Knative averages concurrency over 60 s, so until then a step still shows the previous rate.
SETTLE_SECONDS = 60


# --- Loading ------------------------------------------------------------------------------------


def newest_results():
    newest = {}
    for directory in sorted(RESULTS_DIR.glob("e[123]-*")):
        if load_runs([directory]):
            newest[directory.name[:2]] = directory
    return list(newest.values())


def load_runs(directories):
    runs = []
    for directory in directories:
        for path in sorted(directory.glob("*-run*.json")):
            data = json.loads(path.read_text(encoding="utf-8"))
            if "experiment" in data:  # The other files are raw k6 summaries.
                # Repetitions from different directories must not be paired with each other.
                runs.append({**data, "name": path.stem, "repetition": (directory, data["run"])})
    return runs


def load_span_counts(directories, runs):
    """Return (name, counts) of every uds deployment in E1 and E3, and of every uds run in E2."""
    counts = [
        (f"{directory.name}/{entry['name']}", entry)
        for directory in directories
        for path in sorted(directory.glob("*-spans.json"))
        for entry in [json.loads(path.read_text(encoding="utf-8"))]
    ]
    return counts + [(run["name"], run["span_counts"]) for run in runs if run.get("span_counts")]


def group(runs, *keys):
    groups = defaultdict(list)
    for run in runs:
        groups[tuple(run[key] for key in keys)].append(run)
    return groups


# --- Formatting ---------------------------------------------------------------------------------


def spread(values, digits=2, unit=""):
    """Format the mean over the repetitions, with the lowest and highest one."""
    values = [value for value in values if value is not None]
    if not values:
        return "n/a"
    text = f"{mean(values):.{digits}f}{unit}"
    if len(values) > 1:
        text += f" ({min(values):.{digits}f}–{max(values):.{digits}f})"
    return text


def table(header, rows):
    lines = [header, ["---"] * len(header), *rows]
    return "\n".join("| " + " | ".join(map(str, line)) + " |" for line in lines) + "\n"


def verdict(values, target_met, repetitions=None):
    values = [value for value in values if value is not None]
    if not values:
        return "No data"
    if not target_met(mean(values)):
        return "**Not met**"
    if repetitions and len(values) < repetitions:
        return f"Met in the {len(values)} of {repetitions} repetitions with data"
    return "Met" if all(map(target_met, values)) else "Met on average, not in every repetition"


def kpi(values, repetitions, digits, unit, target_met):
    """Return the Result and Verdict cells of a KPI row, with how many repetitions it covers."""
    result = spread(values, digits, unit)
    if values and len(values) < repetitions:
        result += f", {len(values)} of {repetitions} repetitions"
    return [result, verdict(values, target_met, repetitions)]


# --- E1 -----------------------------------------------------------------------------------------


def paired(runs, calculate):
    """Calculate a value once per repetition, from that repetition's runs of every mode.

    Runs of one repetition are close in time, so the machine's state differs least (R5).
    """
    values = []
    for repetition in group(runs, "repetition").values():
        by_mode = {run["mode"]: run for run in repetition}
        try:
            values.append(calculate(by_mode))
        except (KeyError, TypeError, ZeroDivisionError):
            values.append(None)  # A mode or a timer is missing.
    return [value for value in values if value is not None]


def execution(run, function):
    return run["execution"][function]["mean_ms"]


def overhead(by_mode, mode, function):
    """A mode's execution duration minus that of none (K4)."""
    return execution(by_mode[mode], function) - execution(by_mode["none"], function)


def k1(by_mode):
    return sum(overhead(by_mode, "uds", function) for function in FUNCTIONS)


def without_publish(run):
    return execution(run, "order-api") - execution(run, "kafka-publish")


def k1_without_publish(by_mode):
    """K1 with order-api's Kafka publish taken out, because its variation is larger than the
    overhead of uds."""
    api = without_publish(by_mode["uds"]) - without_publish(by_mode["none"])
    return api + overhead(by_mode, "uds", "order-writer")


def k3(by_mode, baseline, percentile):
    """Reduction of uds's response latency in percent."""
    uds = by_mode["uds"]["load"]["response_ms"][percentile]
    return 100 * (1 - uds / by_mode[baseline]["load"]["response_ms"][percentile])


def k4(by_mode, function):
    """Share of otel-sync's overhead that uds removes, in percent."""
    sync = overhead(by_mode, "otel-sync", function)
    if sync <= 0:
        return None
    return 100 * (1 - overhead(by_mode, "uds", function) / sync)


def report_e1(runs):
    lines = ["## E1: latency (RQ1)\n"]
    rows = []
    for (rate, mode), cell in sorted(
        group(runs, "rate", "mode").items(), key=lambda item: (item[0][0], MODES.index(item[0][1]))
    ):
        load = [run["load"] for run in cell]
        rows.append(
            [rate, mode, len(cell)]
            + [spread([entry["response_ms"][p] for entry in load]) for p in ("p50", "p90", "p95")]
            + [spread([execution(run, function) for run in cell]) for function in FUNCTIONS]
            + [
                spread([execution(run, "kafka-publish") for run in cell]),
                spread([entry["throughput_rps"] for entry in load], 1),
                spread([100 * (1 - e["accepted"] / e["requests"]) for e in load], 2, " %"),
            ]
        )
    lines.append(
        table(
            ["req/s", "Mode", "Runs", "HTTP p50 ms", "HTTP p90 ms", "HTTP p95 ms"]
            + ["order-api mean ms", "order-writer mean ms", "Kafka publish mean ms"]
            + ["Sent req/s", "Errors"],
            rows,
        )
    )
    rows = []
    for (rate,), cell in sorted(group(runs, "rate").items()):
        repetitions = len(group(cell, "repetition"))
        values = paired(cell, k1)
        rows.append(
            ["K1", rate, "uds overhead, both functions", "< 3 ms"]
            + kpi(values, repetitions, 3, " ms", lambda value: value < 3)
        )
        values = paired(cell, k1_without_publish)
        rows.append(
            ["K1", rate, "same, without order-api's Kafka publish", "< 3 ms"]
            + kpi(values, repetitions, 3, " ms", lambda value: value < 3)
        )
        baseline = [
            run["load"]["response_ms"]["p95"] for run in cell if run["mode"] == "none"
        ]  # K3 only counts where none responds in under 50 ms.
        valid = bool(baseline) and max(baseline) < 50
        for percentile in ("p50", "p90", "p95"):
            values = paired(cell, lambda modes, p=percentile: k3(modes, "otel-sync", p))
            cells = kpi(values, repetitions, 1, " %", lambda value: value >= 10)
            if not valid:
                cells[1] = "none isn't < 50 ms"
            rows.append(["K3", rate, f"{percentile} reduction against otel-sync", "≥ 10 %"] + cells)
        values = paired(cell, lambda modes: k3(modes, "otel-batch", "p95"))
        rows.append(
            ["K3", rate, "p95 reduction against otel-batch", "≥ −10 % (decision 0007)"]
            + kpi(values, repetitions, 1, " %", lambda value: value >= -10)
        )
        for function in FUNCTIONS:
            values = paired(cell, lambda modes, name=function: k4(modes, name))
            rows.append(
                ["K4", rate, f"{function}: otel-sync overhead removed", "≥ 50 %"]
                + kpi(values, repetitions, 1, " %", lambda value: value >= 50)
            )
    lines.append(table(["KPI", "req/s", "Measure", "Target", "Result", "Verdict"], rows))
    return lines


# --- E2 -----------------------------------------------------------------------------------------


def percent(runs, key):
    return [100 * run[key] for run in runs if run[key] is not None]


def report_e2(runs):
    lines = ["## E2: trace completeness (RQ2)\n"]
    rows = []
    for (case, mode), cell in sorted(
        group(runs, "case", "mode").items(),
        key=lambda item: (CASES.index(item[0][0]), MODES.index(item[0][1])),
    ):
        missing = defaultdict(int)
        for run in cell:
            for name, count in run["missing_by_span"].items():
                missing[name] += count
        pending = [
            100 * (1 - run["received_before_stop"] / run["expected_spans"])
            for run in cell
            if run["received_before_stop"] is not None
        ]
        delivered = percent(cell, "span_delivery_rate")
        k2 = "–"
        if mode == "uds":
            tested = case == "scale-to-zero" or all(pending)
            k2 = verdict(delivered, lambda value: value >= 95) if tested else "Nothing was pending"
        rows.append(
            [case, mode, len(cell), sum(run["accepted"] for run in cell)]
            + [spread(pending, 1, " %"), spread(delivered, 2, " %")]
            + [spread(percent(cell, "request_completeness"), 2, " %")]
            + [", ".join(f"{name}: {count}" for name, count in sorted(missing.items())) or "none"]
            + [k2]
        )
    lines.append(
        table(
            ["Case", "Mode", "Runs", "Orders", "Spans not exported before the stop"]
            + ["Spans delivered", "Complete traces", "Missing spans", "K2 (≥ 95 %)"],
            rows,
        )
    )
    return lines


# --- E3 -----------------------------------------------------------------------------------------


def samples(series, start=None, end=None):
    """Sum several Prometheus series and return sorted (time, value) pairs."""
    total = defaultdict(float)
    for entry in series:
        for timestamp, value in entry["values"]:
            if (start is None or timestamp >= start) and (end is None or timestamp <= end):
                total[timestamp] += float(value)
    return sorted(total.items())


def average(series, start=None, end=None):
    values = [value for _, value in samples(series, start, end)]
    return mean(values) if values else None


def integrate(pairs):
    """Trapezoidal integral over time."""
    return sum(
        (after[0] - before[0]) * (after[1] + before[1]) / 2
        for before, after in zip(pairs, pairs[1:], strict=False)
    )


def containers(run, query, *names):
    return [entry for entry in run["prometheus"][query] if entry["metric"]["container"] in names]


def revision(run, query, function):
    name = run["revisions"][function]
    return [e for e in run["prometheus"][query] if e["metric"].get("kn_revision_name") == name]


def k7(run, *names):
    """Memory footprint in GB·s per 100,000 completed requests."""
    byte_seconds = integrate(samples(containers(run, "memory_bytes", *names)))
    return byte_seconds / GB / run["load"]["accepted"] * 100_000


def sidecar_rss_peak(run):
    """Highest RSS of any single sidecar, in MB."""
    return (
        max(
            float(value)
            for entry in run["prometheus"]["sidecar_rss_bytes"]
            for _, value in entry["values"]
        )
        / MB
    )


def jaeger_peak(run):
    """Jaeger's highest memory in MB. Its limit is 1074 MB, and it restarts when it gets there."""
    points = samples(run["prometheus"].get("jaeger_memory_bytes", []))
    return max(value for _, value in points) / MB if points else None


def report_e3_steps(runs):
    """Rows of the table per rate: K6 and the memory, as means over each constant-rate step."""
    by_mode = group(runs, "mode")
    rows = []
    for (mode,), cell in by_mode.items():
        # Matched by rate, so that runs with different --rates don't get mixed up.
        for rate in sorted({step["rate"] for run in cell for step in run["steps"]}):
            row = [rate, mode]
            for function in FUNCTIONS:
                for query in ("concurrency", "desired_replicas", "replicas"):
                    values = [
                        average(
                            revision(run, query, function),
                            step["start"] + SETTLE_SECONDS,
                            step["end"],
                        )
                        for run in cell
                        for step in run["steps"]
                        if step["rate"] == rate
                    ]
                    row.append(spread(values))
            memory = [
                average(
                    containers(run, "memory_bytes", "function", "sidecar"),
                    step["start"] + SETTLE_SECONDS,
                    step["end"],
                )
                for run in cell
                for step in run["steps"]
                if step["rate"] == rate
            ]
            row.append(spread([None if value is None else value / MB for value in memory], 0))
            rows.append(row)
    rows.sort(key=lambda row: (row[0], MODES.index(row[1])))
    return rows


def report_e3(runs):
    lines = ["## E3: resources and autoscaling (RQ3)\n"]
    by_mode = {
        mode: cell for mode in MODES if (cell := [run for run in runs if run["mode"] == mode])
    }
    rows = [
        [mode, len(cell)]
        + [spread([k7(run, "function", "sidecar") for run in cell], 0)]
        + [spread([k7(run, "queue-proxy") for run in cell], 0)]
        + [spread([average(r["prometheus"]["cluster_memory_bytes"]) / GB for r in cell])]
        + [spread([average(r["prometheus"]["cluster_cpu_cores"]) for r in cell])]
        + [spread([run["load"]["response_ms"]["p95"] for run in cell])]
        + [spread([run.get("drain_seconds") for run in cell], 0)]
        + [spread([jaeger_peak(run) for run in cell], 0)]
        for mode, cell in by_mode.items()
    ]
    lines.append("K6 and K7, over the whole run. K7 counts the function and the sidecar.\n")
    lines.append(
        table(
            ["Mode", "Runs", "K7, GB·s per 100k requests", "queue-proxy's GB·s, not in K7"]
            + ["Cluster memory GB", "Cluster CPU cores", "HTTP p95 ms"]
            + ["order-writer catches up after s", "Jaeger peak memory MB"],
            rows,
        )
    )

    rows = report_e3_steps(runs)
    lines.append(
        "K6 and the memory of the functions and sidecars, mean over each constant-rate step "
        f"without its first {SETTLE_SECONDS} s, because Knative averages concurrency over that "
        "time.\n"
    )
    lines.append(
        table(
            ["req/s", "Mode"]
            + [
                f"{function} {name}"
                for function in FUNCTIONS
                for name in ("concurrency", "desired replicas", "replicas")
            ]
            + ["Memory MB, functions and sidecars"],
            rows,
        )
    )

    if uds := by_mode.get("uds"):
        peak = [sidecar_rss_peak(run) for run in uds]
        share = [
            100
            * average(containers(run, "memory_bytes", "sidecar"))
            / average(containers(run, "memory_bytes", "function", "sidecar"))
            for run in uds
        ]
        cpu = [1000 * average(run["prometheus"]["sidecar_cpu_cores"]) for run in uds]
        lines.append(
            table(
                ["KPI", "Measure", "Target", "Result", "Verdict"],
                [
                    ["K5", "Highest RSS of a sidecar", "< 40 MB", spread(peak, 1, " MB")]
                    + [verdict(peak, lambda value: value < 40)],
                    ["K5", "CPU of all sidecars", "–", spread(cpu, 1, " millicores"), "–"],
                    ["R2", "Sidecars' share of K7's memory", "–", spread(share, 1, " %"), "–"],
                ],
            )
        )
    return lines


# --- Span counts --------------------------------------------------------------------------------


def report_span_counts(counts):
    """What the client and the sidecar counted themselves in uds mode (CL5, SC6)."""
    if not counts:
        return []
    rows = []
    for name, entry in counts:
        missing = entry["containers_without_counts"]

        def cell(part, key, missing=missing, entry=entry):
            if key not in entry[part]:
                return "unknown"
            # Without the counts of every container, the sum is only a lower bound.
            of_part = [name for name in missing if (".sidecar." in name) == (part == "sidecar")]
            return f"≥ {entry[part][key]}" if of_part else entry[part][key]

        rows.append(
            [name, "unknown" if entry["expected"] is None else entry["expected"]]
            + [cell("client", key) for key in ("unavailable", "full", "resent")]
            + [cell("sidecar", key) for key in ("received", "exported", "dropped")]
            + ["unknown" if entry["unexplained"] is None else entry["unexplained"], len(missing)]
        )
    return [
        "## Span counts of uds\n",
        "Counted by the client and the sidecar. In E1 and E3 they cover a whole deployment, "
        "warm-ups included. A killed function can't log its counts, so in E2's crash case the "
        "client's counts are only a lower bound (≥).\n",
        table(
            ["Run", "Expected", "Client: no sidecar", "Client: full", "Client: resent"]
            + ["Sidecar: received", "Sidecar: exported", "Sidecar: dropped"]
            + ["Unexplained", "Containers without counts"],
            rows,
        ),
    ]


def report_send_path(directories):
    lines = []
    for directory in directories:
        path = directory / "send-path.json"
        if path.exists():
            result = json.loads(path.read_text(encoding="utf-8"))
            lines.append(
                f"UDS send time in `{directory.name}`: {result['per_order_mean_ms']:.3f} ms per "
                f"order on average, {result['per_order_p99_ms']:.3f} ms if all "
                f"{result['spans_per_order']} spans take their p99 (K1: < 3 ms).\n"
            )
    return lines


# --- Figures ------------------------------------------------------------------------------------

# Fixed per mode in every figure. Checked for colour blindness in this order.
COLORS = {"none": "#257de0", "otel-sync": "#f47230", "otel-batch": "#00b894", "uds": "#f2a600"}
INK = "#191919"
MUTED = "#666666"


def style(axis, ylabel):
    axis.spines[["top", "right", "left"]].set_visible(False)
    axis.spines["bottom"].set_color("#d0d0d0")
    axis.grid(axis="y", color="#e6e6e6", linewidth=1)
    axis.set_axisbelow(True)
    axis.tick_params(length=0, colors=MUTED, labelsize=9)
    axis.set_ylabel(ylabel, color=MUTED, fontsize=9)


def grouped_bars(axis, groups, cells, ylabel, digits=1, target=None):
    """Draw one bar per mode in every group. cells maps (group, mode) to its repetitions.

    The whisker runs from the lowest to the highest repetition.
    """
    modes = [mode for mode in MODES if any((name, mode) in cells for name in groups)]
    width = 0.8 / len(modes)
    for position, mode in enumerate(modes):
        for index, name in enumerate(groups):
            values = cells.get((name, mode))
            if not values:
                continue
            x = index + (position - (len(modes) - 1) / 2) * width
            height = mean(values)
            axis.bar(x, height, width * 0.9, color=COLORS[mode], label=mode if index == 0 else None)
            if len(values) > 1:
                axis.plot([x, x], [min(values), max(values)], color=INK, linewidth=1)
            axis.annotate(
                f"{height:.{digits}f}",
                (x, max(*values, 0)),
                xytext=(0, 3),
                textcoords="offset points",
                ha="center",
                fontsize=8,
                color=INK,
            )
    if target is not None:
        axis.axhline(target[0], color=MUTED, linewidth=1.5, linestyle=(0, (6, 4)), zorder=0.9)
        axis.annotate(
            target[1],
            (1, target[0]),
            xycoords=("axes fraction", "data"),
            xytext=(4, 0),
            textcoords="offset points",
            va="center",
            fontsize=8,
            color=MUTED,
        )
    axis.set_xticks(range(len(groups)), [str(name) for name in groups])
    style(axis, ylabel)


def finish(figure, axes, title, path):
    handles, labels = {}, []
    for axis in axes:
        for handle, label in zip(*axis.get_legend_handles_labels(), strict=True):
            handles.setdefault(label, handle)
    labels = [mode for mode in MODES if mode in handles]
    if labels:
        figure.legend(
            [handles[label] for label in labels],
            labels,
            loc="outside lower center",
            ncols=len(labels),
            frameon=False,
            fontsize=9,
        )
    figure.suptitle(title, x=0.01, ha="left", fontsize=11, color=INK)
    figure.savefig(path, dpi=200)
    print(f"Wrote {path}")


def draw_e1(plt, runs, out):
    rates = sorted({run["rate"] for run in runs})
    cells = group(runs, "rate", "mode")
    figure, axes = plt.subplots(1, 2, figsize=(10, 3.8), layout="constrained")
    for axis, percentile in zip(axes, ("p50", "p95"), strict=True):
        values = {
            key: [run["load"]["response_ms"][percentile] for run in cell]
            for key, cell in cells.items()
        }
        grouped_bars(axis, rates, values, f"HTTP response {percentile}, ms")
        axis.set_xlabel("Requests per second", color=MUTED, fontsize=9)
    finish(figure, axes, "E1: order-api response latency", out / "e1-response-latency.png")

    figure, axes = plt.subplots(1, 2, figsize=(10, 3.8), layout="constrained")
    for axis, function in zip(axes, FUNCTIONS, strict=True):
        values = {}
        for rate in rates:
            cell = [run for run in runs if run["rate"] == rate]
            for mode in MODES[1:]:
                measured = paired(cell, lambda modes, m=mode, f=function: overhead(modes, m, f))
                if measured:
                    values[rate, mode] = measured
        if values:
            grouped_bars(axis, rates, values, "Execution time added to none, ms", 2)
        axis.set_title(function, loc="left", fontsize=10, color=INK)
        axis.set_xlabel("Requests per second", color=MUTED, fontsize=9)
    finish(figure, axes, "E1: in-function tracing overhead", out / "e1-overhead.png")


def draw_e2(plt, runs, out):
    cases = [c for c in CASES if any(run["case"] == c for run in runs)]
    figure, axes = plt.subplots(1, 2, figsize=(10, 3.8), layout="constrained")
    for axis, (key, label) in zip(
        axes,
        (
            ("span_delivery_rate", "Spans delivered, %"),
            ("request_completeness", "Complete traces, %"),
        ),
        strict=True,
    ):
        values = {k: percent(cell, key) for k, cell in group(runs, "case", "mode").items()}
        target = (95, "K2: 95 %") if key == "span_delivery_rate" else None
        grouped_bars(axis, cases, values, label, target=target)
        axis.set_ylim(0, 108)
    finish(
        figure, axes, "E2: trace completeness after the pods stopped", out / "e2-completeness.png"
    )


def step_average(run, series, rate):
    """Mean of summed series over a run's step at this rate, without the first SETTLE_SECONDS."""
    step = next((step for step in run.get("steps", []) if step["rate"] == rate), None)
    if step is None:
        return None
    return average(series, step["start"] + SETTLE_SECONDS, step["end"])


def draw_e3(plt, runs, out):
    modes = [mode for mode in MODES if any(run["mode"] == mode for run in runs)]
    # Replicas of both functions: most extra pods at the highest rate were order-writer's.
    figure, axes = plt.subplots(
        2,
        len(modes),
        figsize=(10, 5.2),
        layout="constrained",
        sharex=True,
        sharey=True,
        squeeze=False,
    )
    for row, function in enumerate(FUNCTIONS):
        for axis, mode in zip(axes[row], modes, strict=True):
            cell = [run for run in runs if run["mode"] == mode]
            for run in cell:
                points = samples(revision(run, "replicas", function))
                if points:
                    times = [(timestamp - run["start"]) / 60 for timestamp, _ in points]
                    values = [value for _, value in points]
                    axis.step(times, values, where="post", color=COLORS[mode], lw=1.5, alpha=0.8)
            # Where each rate starts, from the first run (every run uses the same steps).
            if cell:
                for step in cell[0].get("steps", []):
                    start = (step["start"] - cell[0]["start"]) / 60
                    axis.axvline(start, color="#e6e6e6", lw=1, zorder=0)
                    if row == 0:
                        axis.annotate(
                            str(step["rate"]),
                            (start, 1),
                            xycoords=("data", "axes fraction"),
                            xytext=(2, -2),
                            textcoords="offset points",
                            va="top",
                            fontsize=7,
                            color=MUTED,
                        )
            style(axis, f"{function} replicas" if mode == modes[0] else "")
            if row == 0:
                axis.set_title(mode, loc="left", fontsize=10, color=INK)
            else:
                axis.set_xlabel("Minutes", color=MUTED, fontsize=9)
    axes[0][0].set_ylim(0, None)  # After drawing, because the panels share this axis.
    finish(
        figure,
        [],
        "E3: replicas under stepped load, one line per run (numbers: req/s of each step)",
        out / "e3-replicas.png",
    )

    # Memory: the whole run (K7) and the mean per rate, which decision 0007 asks for.
    figure, (left, right) = plt.subplots(
        1, 2, figsize=(10, 3.8), layout="constrained", gridspec_kw={"width_ratios": [1, 1.3]}
    )
    values = {
        ("Function + sidecar (K7)", mode): [
            k7(run, "function", "sidecar") for run in runs if run["mode"] == mode
        ]
        for mode in modes
    }
    values |= {
        ("queue-proxy", mode): [k7(run, "queue-proxy") for run in runs if run["mode"] == mode]
        for mode in modes
    }
    grouped_bars(
        left, ["Function + sidecar (K7)", "queue-proxy"], values, "GB·s per 100k requests", 0
    )
    left.set_title("Whole run", loc="left", fontsize=10, color=INK)

    rates = sorted({step["rate"] for run in runs for step in run.get("steps", [])})
    for mode in modes:
        means, lows, highs, xs = [], [], [], []
        for rate in rates:
            per_run = [
                step_average(run, containers(run, "memory_bytes", "function", "sidecar"), rate)
                for run in runs
                if run["mode"] == mode
            ]
            per_run = [value / MB for value in per_run if value is not None]
            if per_run:
                xs.append(rate)
                means.append(mean(per_run))
                lows.append(mean(per_run) - min(per_run))
                highs.append(max(per_run) - mean(per_run))
        right.errorbar(
            xs,
            means,
            yerr=[lows, highs],
            color=COLORS[mode],
            marker="o",
            markersize=5,
            lw=2,
            capsize=3,
            label=mode,
        )
    right.set_xticks(rates, [str(rate) for rate in rates])
    right.set_xlabel("Requests per second", color=MUTED, fontsize=9)
    style(right, "MB, functions and sidecars")
    right.set_ylim(bottom=0)
    right.set_title(
        "Mean per rate, whiskers: lowest and highest run", loc="left", fontsize=10, color=INK
    )
    finish(
        figure, [left, right], "E3: memory of the functions and sidecars", out / "e3-footprint.png"
    )


# --- Main ---------------------------------------------------------------------------------------

REPORTS = {"e1": (report_e1, draw_e1), "e2": (report_e2, draw_e2), "e3": (report_e3, draw_e3)}


def warnings_section(runs):
    warnings = [f"- `{run['name']}`: {text}" for run in runs for text in run["warnings"]]
    if not warnings:
        return []
    return ["## Check these runs before using them\n", "\n".join(warnings) + "\n"]


def main():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("directories", nargs="*", type=Path)
    parser.add_argument("--out", type=Path, default=RESULTS_DIR / "analysis")
    parser.add_argument(
        "--exclude", nargs="+", default=[], metavar="RUN", help="runs to leave out, by file name"
    )
    args = parser.parse_args()

    directories = args.directories or newest_results()
    runs = load_runs(directories)
    if unknown := set(args.exclude) - {run["name"] for run in runs}:
        sys.exit(f"No such runs: {', '.join(sorted(unknown))}")
    runs = [run for run in runs if run["name"] not in args.exclude]
    if not runs:
        sys.exit("No results found. Run an experiment first.")
    args.out.mkdir(parents=True, exist_ok=True)

    lines = [
        "# Results\n",
        "Sources: " + ", ".join(f"`{directory.name}`" for directory in directories) + ".",
        "Values are the mean over the repetitions, with the lowest and highest in brackets.\n",
        *([f"Left out by hand: {', '.join(args.exclude)}.\n"] if args.exclude else []),
        *warnings_section(runs),
    ]
    by_experiment = group(runs, "experiment")
    for name, (report, _) in REPORTS.items():
        if cell := by_experiment.get((name,)):
            lines += report(cell)
            if name == "e1":
                lines += report_send_path(directories)
    lines += report_span_counts(load_span_counts(directories, runs))
    summary = args.out / "summary.md"
    summary.write_text("\n".join(lines), encoding="utf-8")
    print(f"Wrote {summary}")

    try:
        import matplotlib
    except ImportError:
        print("No figures, because matplotlib is missing. Run: make analyze")
        return
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt

    for name, (_, draw) in REPORTS.items():
        if cell := by_experiment.get((name,)):
            draw(plt, cell, args.out)


if __name__ == "__main__":
    main()
