# Experiments

Each experiment answers one research question from the proposal. The k6 scripts here are starting points, and each protocol lists what is left to decide.

| Experiment | Question | Measures | KPI |
|---|---|---|---|
| [1: latency](exp1-latency/) | RQ1 | Function duration; end-to-end p50, p90, p95 | < 3 ms in-function; ≥ 10% faster end to end |
| [2: scale-to-zero](exp2-scale-zero/) | RQ2 | Complete traces vs successful requests | ≥ 95% of spans captured |
| [3: resources](exp3-resources/) | RQ3 | Sidecar RSS and CPU, replica count, GB·s | < 40 MB RSS; cost within 5% of baseline |

Read [open question 5](../docs/open-questions.md#5-the-experiments-need-tighter-definitions) before running anything you plan to report.

## Running one

```bash
make deploy MODE=uds
k6 run --summary-export experiments/results/exp1-uds-run1.json experiments/exp1-latency/load.js
```

Create `experiments/results/` first. It is ignored by git, so copy the results the report relies on to shared storage. Use this file name format so that the analysis can find them:

```text
<experiment>-<mode>-run<number>.json
```

Record the commit, machine, Docker memory limit and date with every final run.
