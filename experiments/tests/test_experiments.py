"""Run with: client/.venv/bin/pytest experiments/tests"""

import argparse
import json
import sys
from pathlib import Path

import pytest

EXPERIMENTS = Path(__file__).resolve().parents[1]
sys.path[:0] = [
    str(EXPERIMENTS),
    str(EXPERIMENTS.parent / "scripts"),
    *(str(EXPERIMENTS / name) for name in ("exp1-latency", "exp2-scale-zero", "exp3-resources")),
    str(EXPERIMENTS / "analysis"),
]

import analyze  # noqa: E402
import common  # noqa: E402
import run_e1  # noqa: E402
import run_e2  # noqa: E402
import run_e3  # noqa: E402

ALL_SPANS = list(common.EXPECTED_SPANS)


@pytest.mark.parametrize(("text", "seconds"), [("90s", 90), ("2m", 120), ("1m30s", 90)])
def test_parse_seconds(text, seconds):
    assert common.parse_seconds(text) == seconds


@pytest.mark.parametrize("text", ["", "5", "1.5m", "2m x"])
def test_parse_seconds_rejects_other_text(text):
    with pytest.raises(ValueError):
        common.parse_seconds(text)


def test_every_mode_takes_every_position():
    orders = [common.mode_order(common.MODES, repetition) for repetition in range(1, 5)]
    for position in range(4):
        assert {order[position] for order in orders} == set(common.MODES)


def test_timer_means_cover_pods_that_start_or_stop_during_the_run():
    metrics = (
        "# HELP sltrace_execution_seconds x\n"
        'sltrace_execution_seconds_bucket{{function="order-api",le="0.001"}} 1.0\n'
        'sltrace_execution_seconds_count{{function="order-api"}} {count}\n'
        'sltrace_execution_seconds_sum{{function="order-api"}} {sum}\n'
    )
    before = {"old": run_e1.parse_timers(metrics.format(count=100.0, sum=5.0))}
    after = {
        "old": run_e1.parse_timers(metrics.format(count=110.0, sum=5.02)),
        "new": run_e1.parse_timers(metrics.format(count=10.0, sum=0.02)),
    }
    result = run_e1.timer_means(before, after)
    assert result["order-api"]["count"] == 20
    assert result["order-api"]["mean_ms"] == pytest.approx(2)
    assert result["order-writer"] == {"mean_ms": None, "count": 0}


def test_completeness_counts_each_expected_span_once():
    orders = [{"trace_id": name} for name in ("complete", "duplicate", "partial", "lost")]
    result = common.completeness(
        orders,
        {
            "complete": ALL_SPANS,
            # A redelivered order sends its spans again, which must not hide a missing one.
            "duplicate": [*ALL_SPANS[:3], ALL_SPANS[2]],
            "partial": ALL_SPANS[:2],
            "lost": [],
        },
    )
    assert result["expected_spans"] == 16
    assert result["received_spans"] == 4 + 3 + 2
    assert result["complete_traces"] == 1
    assert result["request_completeness"] == 0.25
    assert result["duplicate_or_unexpected_spans"] == 1
    assert result["missing_by_span"][ALL_SPANS[3]] == 3


def test_step_windows_leave_out_the_ramps():
    assert run_e3.step_windows(100, [10, 20], 10, 60) == [
        {"rate": 10, "start": 110, "end": 170},
        {"rate": 20, "start": 180, "end": 240},
    ]


def test_latency_kpis():
    def run(api, writer, p95):
        return {
            "execution": {"order-api": {"mean_ms": api}, "order-writer": {"mean_ms": writer}},
            "load": {"response_ms": {"p95": p95}},
        }

    modes = {"none": run(1, 2, 5), "otel-sync": run(11, 12, 20), "uds": run(1.5, 2.5, 6)}
    assert analyze.k1(modes) == pytest.approx(1)
    assert analyze.k3(modes, "otel-sync", "p95") == pytest.approx(70)
    assert analyze.k4(modes, "order-api") == pytest.approx(95)


def test_k1_without_the_kafka_publish():
    def run(api, publish, writer):
        return {
            "execution": {
                "order-api": {"mean_ms": api},
                "kafka-publish": {"mean_ms": publish},
                "order-writer": {"mean_ms": writer},
            }
        }

    # uds published 0.4 ms faster, which hides its overhead in K1.
    modes = {"none": run(1.6, 1.5, 2.0), "uds": run(1.4, 1.1, 2.1)}
    assert analyze.k1(modes) == pytest.approx(-0.1)
    assert analyze.k1_without_publish(modes) == pytest.approx(0.3)


def test_pending_and_crash_buffer_the_same_way():
    batch, _ = run_e2.pending_env("otel-batch", 300)
    _, sidecar = run_e2.pending_env("uds", 300)
    assert dict(batch)["OTEL_BSP_SCHEDULE_DELAY"] == "300000"
    assert dict(sidecar)["SLTRACE_FLUSH_INTERVAL"] == "300s"
    assert dict(batch)["OTEL_BSP_MAX_EXPORT_BATCH_SIZE"] == dict(sidecar)["SLTRACE_BATCH_SIZE"]
    assert run_e2.pending_env("otel-sync", 300) == ([], [])


def test_k7_integrates_function_and_sidecar_memory():
    def series(container, gigabytes):
        values = [[second, str(gigabytes * 1e9)] for second in (0, 5, 10)]
        return {"metric": {"container": container}, "values": values}

    run = {
        "prometheus": {
            "memory_bytes": [series("function", 2), series("sidecar", 1), series("queue-proxy", 9)]
        },
        "load": {"accepted": 1000},
    }
    assert analyze.k7(run, "function", "sidecar") == pytest.approx(3000)


@pytest.mark.parametrize(("wanted", "warned"), [("5", False), ("9", True)])
def test_e3_warns_only_when_knative_wanted_more_pods_than_the_cap(wanted, warned):
    def series(revision, values):
        return {"metric": {"kn_revision_name": revision}, "values": [[0, v] for v in values]}

    prometheus = {
        "desired_replicas": [
            series("api-1", ["1", wanted]),
            series("writer-1", ["1", "2"]),
            series("old-revision", ["9"]),
        ],
        "replicas": [series("api-1", ["1", "5"])],
    }
    revisions = {"order-api": "api-1", "order-writer": "writer-1"}
    warnings = run_e3.capped_functions(prometheus, revisions, 5)
    assert bool(warnings) == warned
    assert all("order-api" in warning for warning in warnings)


def test_poll_retries_after_a_failed_call(monkeypatch):
    monkeypatch.setattr(common.time, "sleep", lambda _: None)
    answers = iter([common.ExperimentError("API server timeout"), None, "ready"])

    def check():
        answer = next(answers)
        if isinstance(answer, Exception):
            raise answer
        return answer

    assert common.poll("something", check, timeout=60) == "ready"


def test_crash_counts_a_removed_pod_as_restarted(monkeypatch):
    # Pod b scaled down after the kill.
    calls = iter([{"a": (0, True), "b": (0, True)}, {"a": (1, True)}])
    monkeypatch.setattr(run_e2, "function_containers", lambda: next(calls))
    monkeypatch.setattr(
        common, "kubectl_json", lambda *_: {"items": [{"metadata": {"name": "node"}}]}
    )
    monkeypatch.setattr(common, "output", lambda *_, **__: "killed\nkilled\n")
    assert run_e2.crash_functions(timeout=5) == 2


def function_pod(name, state, restarts):
    status = {"name": "function", "restartCount": restarts, "state": {state: {}}}
    return {"metadata": {"name": name}, "status": {"containerStatuses": [status]}}


def test_crash_waits_until_the_function_runs_again(monkeypatch):
    states = [("running", 0), ("running", 0), ("terminated", 0), ("waiting", 1), ("running", 1)]
    pods = iter([[function_pod("a", *state)] for state in states])
    monkeypatch.setattr(common, "function_pods", lambda: next(pods))
    monkeypatch.setattr(
        common, "kubectl_json", lambda *_: {"items": [{"metadata": {"name": "node"}}]}
    )
    monkeypatch.setattr(common, "output", lambda *_, **__: "killed\n")
    monkeypatch.setattr(common.time, "sleep", lambda _: None)
    assert run_e2.crash_functions(timeout=60) == 1
    assert next(pods, None) is None  # It looked until the last state.


def write_logs(directory, **logs):
    for name, text in logs.items():
        pod, container = name.split("_")
        (directory / f"{pod}.{container}.0.log").write_text(text)


CLIENT = 'msg="client span counts" service=order-api dropped={} unavailable={} full=0 resent=7\n'
SIDECAR = "2026/12/30 INFO sidecar span counts received={} exported={} dropped=0\n"


def test_span_counts_add_up_over_pods(tmp_path):
    write_logs(
        tmp_path,
        a_function="INFO: started\n" + CLIENT.format(3, 3),
        a_sidecar=SIDECAR.format(17, 17),
        b_function=CLIENT.format(0, 0),
        b_sidecar=SIDECAR.format(18, 18),
    )
    counts = common.span_counts(tmp_path, orders=10)
    assert counts["expected"] == 40
    assert counts["client"] == {"dropped": 3, "unavailable": 3, "full": 0, "resent": 14}
    assert counts["sidecar"]["received"] == 35
    assert counts["unexplained"] == 2
    assert len(common.span_count_warnings(counts)) == 2


def test_a_killed_container_has_unknown_counts(tmp_path):
    write_logs(tmp_path, a_function="INFO: started\n", a_sidecar=SIDECAR.format(40, 40))
    counts = common.span_counts(tmp_path, orders=10)
    assert counts["containers_without_counts"] == ["a.function.0"]
    assert counts["client"] == {} and counts["unexplained"] is None


def test_incomplete_counts_are_shown_as_a_lower_bound(tmp_path):
    # In E2's crash case, the restarted function logs counts, but the killed one can't.
    write_logs(tmp_path, a_sidecar=SIDECAR.format(40, 40), a_function="INFO: killed\n")
    (tmp_path / "a.function.1.log").write_text(CLIENT.format(0, 0))
    counts = common.span_counts(tmp_path, orders=10)
    row = analyze.report_span_counts([("crash", counts)])[-1].splitlines()[2]
    assert row == "| crash | 40 | ≥ 0 | ≥ 0 | ≥ 7 | 40 | 40 | 0 | unknown | 1 |"


@pytest.fixture
def series(tmp_path, monkeypatch):
    monkeypatch.setattr(common, "RESULTS_DIR", tmp_path)
    facts = {"commit": "abc", "uncommitted_changes": [], "machine": "m", "docker_memory_bytes": 1}
    monkeypatch.setattr(common, "metadata", lambda: {"date": "today", **facts})

    def start(resume=None, **settings):
        return common.Series("e1", argparse.Namespace(resume=resume, **settings))

    return start, facts


def test_a_failed_run_does_not_end_the_series(series):
    first = series[0](rates=[10, 30])
    with first.attempt("a"):
        raise common.ExperimentError("one slow pod")
    with first.attempt("b"):
        common.write_json(first.directory / "b.json", {})
    assert first.failed == ["a"] and first.done("b") and not first.done("a")
    [failure] = (first.directory / "failures.jsonl").read_text().splitlines()
    assert json.loads(failure)["run"] == "a"
    with pytest.raises(common.SeriesAborted, match="--resume"):
        first.finish()


def test_repeated_failures_abort_even_inside_another_attempt(series):
    first = series[0]()
    with pytest.raises(common.SeriesAborted):
        for _ in range(3):
            with first.attempt("mode"):  # E1 has one attempt per mode around those per rate.
                with first.attempt("rate"):
                    raise common.ExperimentError("no cluster")


def test_resume_uses_the_first_settings_and_the_same_commit(series):
    start, facts = series
    first = start(rates=[10, 30])
    second = start(resume=first.directory, rates=[99])
    assert second.args.rates == [10, 30] and second.directory == first.directory
    facts["commit"] = "def"
    with pytest.raises(common.ExperimentError, match="commit"):
        start(resume=first.directory, rates=[10, 30])


def test_wrong_cluster_is_refused(monkeypatch):
    monkeypatch.setattr(common, "output", lambda *_, **__: "k3d-other\n")
    with pytest.raises(common.ExperimentError, match="kind-sltrace"):
        common.check_context()


def test_sidecar_settings_only_reach_uds():
    parser = argparse.ArgumentParser()
    common.add_common_arguments(parser, common.MODES, runs=4)
    args = parser.parse_args(["--sidecar-env", "SLTRACE_BATCH_SIZE=512"])
    assert args.runs == 4
    assert common.sidecar_env(args, "uds") == [("SLTRACE_BATCH_SIZE", "512")]
    assert common.sidecar_env(args, "otel-batch") == []


def test_kpi_shows_missing_repetitions():
    result, verdict = analyze.kpi([60, 70], 3, 1, " %", lambda value: value >= 50)
    assert result.endswith("2 of 3 repetitions")
    assert verdict.startswith("Met in the 2 of 3")


def test_e3_steps_are_matched_by_rate():
    def run(rates, value):
        steps = [
            {"rate": rate, "start": 120 * i, "end": 120 * i + 119} for i, rate in enumerate(rates)
        ]
        # The first 60 s of a step still show the previous rate, so they must not count.
        series = {
            "metric": {"kn_revision_name": "r"},
            "values": [[t, str(value if t % 120 >= 60 else 100)] for t in range(0, 240)],
        }
        prometheus = {query: [series] for query in ("concurrency", "desired_replicas", "replicas")}
        megabytes = [[t, str(float(v) * 1e6)] for t, v in series["values"]]
        prometheus["memory_bytes"] = [
            {"metric": {"container": container}, "values": megabytes}
            for container in ("function", "sidecar", "queue-proxy")
        ]
        return {
            "steps": steps,
            "revisions": {"order-api": "r", "order-writer": "r"},
            "prometheus": prometheus,
            "mode": "none",
        }

    # The second run has no step at 10 req/s, so only the first one counts there.
    rows = [line for line in analyze.report_e3_steps([run([10, 20], 1), run([20], 3)])]
    assert rows[0][:3] == [10, "none", "1.00"]
    assert rows[1][2].startswith("2.00")
    # The memory counts the function and the sidecar, but not the queue-proxy (K7).
    assert rows[0][-1] == "2"
    assert rows[1][-1] == "4 (2–6)"


def test_every_figure_is_drawn(tmp_path, monkeypatch):
    """Needs matplotlib, so this fails if experiments/requirements.txt isn't installed."""
    monkeypatch.setattr(analyze, "overhead", lambda *_: 1.0)

    def write(name, run):
        directory = tmp_path / f"{run['experiment']}-test"
        directory.mkdir(exist_ok=True)
        (directory / f"{name}.json").write_text(json.dumps({"warnings": [], **run}))

    def points(value, **labels):
        return [{"metric": labels, "values": [[t, str(value)] for t in range(0, 130, 10)]}]

    load = {"accepted": 1000, "response_ms": {"p50": 5.0, "p95": 7.0}}
    for mode in common.MODES:
        name = f"{mode}-run1"
        common_fields = {"mode": mode, "run": 1, "load": load}
        write(name, {"experiment": "e1", "rate": 10, **common_fields})
        if mode != "none":
            shares = {"span_delivery_rate": 1.0, "request_completeness": 1.0}
            write(name, {"experiment": "e2", "case": "crash", **shares, **common_fields})
        prometheus = {"replicas": points(1, kn_revision_name="api-1")}
        prometheus["memory_bytes"] = [
            series
            for container in ("function", "sidecar", "queue-proxy")
            for series in points(1e6, container=container)
        ]
        revisions = {"order-api": "api-1", "order-writer": "writer-1"}
        steps = [{"rate": 10, "start": 0, "end": 60}, {"rate": 20, "start": 60, "end": 130}]
        e3 = {"start": 0, "steps": steps, "prometheus": prometheus, "revisions": revisions}
        write(name, {"experiment": "e3", **e3, **common_fields})

    monkeypatch.setattr(
        analyze,
        "REPORTS",
        {name: (lambda _: [], draw) for name, (_, draw) in analyze.REPORTS.items()},
    )
    out = tmp_path / "out"
    directories = [str(path) for path in sorted(tmp_path.glob("e*-test"))]
    monkeypatch.setattr(sys, "argv", ["analyze.py", *directories, "--out", str(out)])
    analyze.main()
    assert {path.name for path in out.glob("*.png")} == {
        "e1-response-latency.png",
        "e1-overhead.png",
        "e2-completeness.png",
        "e3-replicas.png",
        "e3-footprint.png",
    }
