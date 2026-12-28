"""Run with: client/.venv/bin/pytest experiments/tests"""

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


def test_e3_warns_when_a_function_reaches_the_cap():
    def series(revision, values):
        return {"metric": {"kn_revision_name": revision}, "values": [[0, v] for v in values]}

    prometheus = {
        "desired_replicas": [series("api-1", ["1", "5"]), series("writer-1", ["1", "2"])],
        "replicas": [series("api-1", ["1", "4"]), series("old-revision", ["9"])],
    }
    revisions = {"order-api": "api-1", "order-writer": "writer-1"}
    warnings = run_e3.capped_functions(prometheus, revisions, 5)
    assert len(warnings) == 1 and warnings[0].startswith("order-api")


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
    calls = iter([{"a": 0, "b": 0}, {"a": 1}])  # Pod b scaled down after the kill.
    monkeypatch.setattr(run_e2, "function_restarts", lambda: next(calls))
    monkeypatch.setattr(
        common, "kubectl_json", lambda *_: {"items": [{"metadata": {"name": "node"}}]}
    )
    monkeypatch.setattr(common, "output", lambda *_, **__: "killed\nkilled\n")
    assert run_e2.crash_functions(timeout=5) == 2


def test_kpi_shows_missing_repetitions():
    result, verdict = analyze.kpi([60, 70], 3, 1, " %", lambda value: value >= 50)
    assert result.endswith("2 of 3 repetitions")
    assert verdict.startswith("Met in the 2 of 3")


def test_e3_steps_are_matched_by_rate():
    def run(rates, value):
        steps = [{"rate": rate, "start": 10 * i, "end": 10 * i + 9} for i, rate in enumerate(rates)]
        series = {
            "metric": {"kn_revision_name": "r"},
            "values": [[t, str(value)] for t in range(0, 40)],
        }
        prometheus = {query: [series] for query in ("concurrency", "desired_replicas", "replicas")}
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
