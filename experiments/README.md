# Experiments

Each experiment answers one research question from the [technical plan](../docs/plan.md#10-experiments-e). The plan defines the workload, metrics and KPIs, and these protocols say how to run them. The k6 scripts are starting points.

| Experiment | Question | Modes | KPIs |
|---|---|---|---|
| [E1: latency](exp1-latency/) | RQ1 | all four | K1 < 3 ms in-function overhead; K3 ≥ 10 % lower response latency than `otel-sync`; K4 ≥ 50 % of `otel-sync`'s overhead removed |
| [E2: scale-to-zero](exp2-scale-zero/) | RQ2 | `otel-sync`, `otel-batch`, `uds` | K2 ≥ 95 % of expected spans captured |
| [E3: resources](exp3-resources/) | RQ3 | all four | K5 < 40 MB sidecar RSS; K6 concurrency, replicas and cluster use compared; K7 GB·s per 100k invocations |

The exact KPI definitions are in [section 9 of the plan](../docs/plan.md#9-kpis-k). Read [docs/risks.md](../docs/risks.md) before running anything you plan to report, because R3, R5, R6 and R7 affect how results must be collected.

## Running one

```bash
make deploy MODE=uds
k6 run --summary-export experiments/results/exp1-uds-run1.json experiments/exp1-latency/load.js
```

Create `experiments/results/` first. It is ignored by git, so copy the results the report relies on to shared storage. Use this file name format so that the analysis can find them:

```text
<experiment>-<mode>-run<number>.json
```

Run all final experiments on the reference machine. Record the commit, machine, Docker memory limit and date with every final run (PF8).

## Still to decide

These are left open by the plan and belong to the Experiments workstream:

- The reference machine
- The expected spans per order, which depends on the spans the functions record (CL2)
- The warm-up length and number of repetitions in E1
- Whether E1 uses `min-scale` to avoid cold starts. If it does, every mode must use the same setting (R5).
- Knative scale-down settings for E2, so that runs don't take too long
- The fixed margin before Jaeger is queried in E2 (R7)
