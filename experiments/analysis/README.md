# Analysis

`analyze.py` turns the results of the three experiments into the report's tables and figures.

```bash
python3 experiments/analysis/analyze.py                        # the newest results of each experiment
python3 experiments/analysis/analyze.py experiments/results/e1-20270104-090000
```

It writes `summary.md` with every KPI and its target to `experiments/results/analysis/`, or to `--out`. With matplotlib installed (`pip install matplotlib`), it also draws the figures.

- Every value is the mean over the repetitions, followed by the lowest and highest one.
- K1, K3 and K4 compare modes **within** each repetition first, because those runs are close in time (R5).
- A KPI is "Met" only if every repetition meets it.
