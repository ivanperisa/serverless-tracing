# Analysis

`analyze.py` turns the results of the three experiments into the report's tables and figures.

```bash
make analyze                                                   # the newest results of each experiment
make analyze RESULTS=experiments/results/e1-20270104-090000
```

It writes `summary.md` with every KPI and its target to `experiments/results/analysis/`, or to `--out`. It also draws the figures with matplotlib, which `make analyze` installs in `client/.venv` from `experiments/requirements.txt`. For options such as `--out`, call `client/.venv/bin/python experiments/analysis/analyze.py` directly. Without matplotlib, the script writes only the summary.

- Every value is the mean over the repetitions, followed by the lowest and highest one.
- K1, K3 and K4 compare modes **within** each repetition first, because those runs are close in time (R5).
- A KPI is "Met" only if every repetition meets it. If a repetition has no usable value, the result says how many repetitions it covers.
- E3's table skips the first 60 s of each step, and says n/a if a step isn't longer than that.
- For `uds`, a table shows what the client and the sidecar counted, and how many expected spans neither explains.
- `--exclude <run>` leaves out a run, and the summary says so.
- E3's table matches steps by their rate, so runs with different `--rates` don't get mixed up.
