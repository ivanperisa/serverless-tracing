# Analysis

`analyze.py` turns the results of the three experiments into the report's tables and figures.

```bash
python3 experiments/analysis/analyze.py                        # the newest results of each experiment
python3 experiments/analysis/analyze.py experiments/results/e1-20270104-090000
```

It writes `summary.md` with every KPI and its target to `experiments/results/analysis/`, or to `--out`. With matplotlib installed (`pip install matplotlib`), it also draws the figures.

- Every value is the mean over the repetitions, followed by the lowest and highest one.
- K1, K3 and K4 compare modes **within** each repetition first, because those runs are close in time (R5).
- A KPI is "Met" only if every repetition meets it. If a repetition has no usable value, the result says how many repetitions it covers.
- E3's table matches steps by their rate, so runs with different `--rates` don't get mixed up.
