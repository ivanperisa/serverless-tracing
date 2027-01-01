# Experiments

Each experiment answers one research question. The [plan](../docs/plan.md#10-experiments-e) specifies them, and the README of each one describes its protocol.

| Experiment | Question | Modes | KPIs | Cluster |
|---|---|---|---|---|
| [E1: latency](exp1-latency/) | RQ1 | `none`, `otel-sync`, `otel-batch`, `uds` | K1, K3, K4 | `make up-kafka` |
| [E2: scale-to-zero](exp2-scale-zero/) | RQ2 | `otel-sync`, `otel-batch`, `uds` | K2 | `make up-kafka` |
| [E3: resources](exp3-resources/) | RQ3 | `none`, `otel-sync`, `otel-batch`, `uds` | K5, K6, K7 | `make up-full` |

## Running

E1 and E2 don't need Prometheus, so run them first, on the smaller cluster. The runners deploy the modes themselves, so `make deploy` is only needed for `make smoke`.

```bash
make up-kafka && make build && make deploy && make deploy-eventing && make smoke
```

Then run the experiments and the analysis. `make up-full` adds Prometheus to the same cluster for E3. `python3 <runner> --help` lists every setting.

```bash
python3 experiments/exp1-latency/run_e1.py
python3 experiments/exp2-scale-zero/run_e2.py
make up-full
python3 experiments/exp3-resources/run_e3.py
make analyze
```

Try a short version first. E3's table per rate needs steps longer than 1 minute:

```bash
python3 experiments/exp1-latency/run_e1.py --runs 1 --rates 10 --duration 30s --warmup 15s
python3 experiments/exp2-scale-zero/run_e2.py --runs 1 --requests 20 --cases scale-to-zero
python3 experiments/exp3-resources/run_e3.py --runs 1 --rates 5,10 --step-duration 1m --warmup 30s
```

With the default settings, the load alone takes about 4.8 hours in E1 and 4 hours in E3. Redeploying and waiting for pods to stop comes on top. E2 spends nearly all its time waiting for pods to stop, several minutes per run, with 27 runs.

If the Knative gateway isn't at `http://localhost:8080`, for example because you use a port-forward, pass `--gateway`. The runners ask Knative for the host name of `order-api`.

### Run everything unattended

`experiments/run_all.sh check` shows whether the machine and the cluster are ready. `make experiments` then runs E1, E2, E3 and the analysis with the final settings, which takes about 12.5 hours. It keeps the machine awake, repeats failed runs, and records the load every 30 s in `experiments/results/all-…/machine.log`, so that disturbed runs can be found afterwards. It needs the cluster from `make up-full`. Prometheus then also runs during E1 and E2, the same for every mode.

### When a run fails

A failed run is written to `failures.jsonl`, and the other runs go on. After 3 failures in a row, the experiment stops. Fix the cause, and then run only what is missing:

```bash
python3 experiments/exp1-latency/run_e1.py --resume experiments/results/<directory>
```

`--resume` always uses the settings of the first start. It refuses to continue on another commit or machine, because those runs wouldn't be comparable.

Close every other program before a series, and leave the machine alone until it ends. In a trial, another program made the p95 of `otel-sync` five times as high, and no warning pointed to it. Repeat a run that is far off the other repetitions.

Don't average in a run whose warning says that requests failed or that Jaeger restarted. Move its `.json` file out of the result directory, and repeat it with `--resume`. If that isn't possible, leave it out with `analyze.py --exclude <run>` and say so in the report.

### Testing sidecar settings

`--sidecar-env SLTRACE_BATCH_SIZE=512` sets a sidecar variable for one series, in `uds` mode only (SC8). Use it to choose the final values, not in the final runs.

The unit tests need no cluster. `make test` runs them too:

```bash
client/.venv/bin/pytest experiments/tests
```

## What the runners do

- **Same settings for every mode.** A runner writes a Kustomize layer on top of a mode's overlay, and keeps it in the result directory. It adds the same `min-scale` and `max-scale` to every mode (PF10, R5). E1 and E3 use `min-scale` 1, and E2 uses 0. `max-scale` is 5 everywhere.
- **No leftovers.** A run starts once the previous revision's pods are gone, and all its earlier orders are in PostgreSQL. E1 and E3 also restart Jaeger before each run, because it keeps every trace in memory and has a 1 GiB limit.
- **Rotating order.** Each repetition runs every mode once and starts with a different one, so a laptop that heats up doesn't favour a mode (R5). E1 and E3 have 4 repetitions, and E2 has 3, so that every mode takes every position once.
- **Checks.** A run that isn't comparable, for example because requests failed or Jaeger restarted, gets a warning in its result file. The analysis lists those runs first.
- **Lost spans in E1 and E3.** After each run in a traced mode, the runner takes 300 random orders of the run from PostgreSQL and checks their traces in Jaeger. If spans are missing, the run gets a warning. E2 checks every order.
- **Span counts of `uds`.** The client and the sidecar log their counts when they stop (CL5, SC6). The runners save the logs, and in E1 and E3 they stop the pods after a mode's last run to get them. The analysis compares the counts with the expected spans.
- **Right cluster.** The runners stop unless kubectl points to `kind-sltrace`.
- **Short failures.** A failed `kubectl` or `psql` call is tried again, so that a slow answer from the cluster doesn't end hours of measurements.

## Results

Every execution creates `experiments/results/<experiment>-<date>-<time>/`, which git ignores. The results used in the report are in [final-results/](final-results/README.md).

| File | Content |
|---|---|
| `metadata.json` | Settings, commit, uncommitted changes, machine, Docker memory and date (PF8) |
| `<mode>-…-run<number>.json` | The result of one run, read by the analysis |
| `…-spans.json`, `…-logs/` | Span counts and logs of a `uds` deployment in E1 and E3. E2 has the counts in each run's result |
| `send-path.json` | E1 only: the UDS send time, measured in the functions' image |
| `failures.jsonl` | Runs that failed, with the reason |
| `…-k6.json` | k6's own summary |
| `deploy-…/kustomization.yaml` | What was deployed |

Commit before a final run, and run `make build` after changing code. Each result also records the IDs of the images that ran.

## Choices

| Choice | Value | Why |
|---|---|---|
| Reference machine (R5) | Jonathan's laptop: Intel Core i7-1165G7 with 8 threads, 16 GB of memory, Ubuntu 24.04, native Docker | Ran every trial on 30 December, so the settings were chosen on it. The final runs are done by one person |
| Cap on pods (R6) | 5 per function, every mode and experiment | A burst of 20 requests from zero started 13 pods per function. 5 leaves room for E3's extra replicas |
| E2's pending and crash cases | 300 s export delay and batch size 4096, for `otel-batch` and the sidecar | Both hold every span of a burst until the pod stops |
| E2's crash case | Added, see [decision 0005](../docs/decisions/0005-e2-crash-case.md) | Without it, `otel-batch` and `uds` tie on K2 |
