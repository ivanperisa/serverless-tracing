# Experiments

Each experiment answers one research question. The [plan](../docs/plan.md#10-experiments-e) specifies them, and the README of each one describes its protocol.

| Experiment | Question | Modes | KPIs | Cluster |
|---|---|---|---|---|
| [E1: latency](exp1-latency/) | RQ1 | `none`, `otel-sync`, `otel-batch`, `uds` | K1, K3, K4 | `make up-kafka` |
| [E2: scale-to-zero](exp2-scale-zero/) | RQ2 | `otel-sync`, `otel-batch`, `uds` | K2 | `make up-kafka` |
| [E3: resources](exp3-resources/) | RQ3 | `none`, `otel-sync`, `otel-batch`, `uds` | K5, K6, K7 | `make up-full` |

## Running

Set up the cluster once. The runners deploy the modes themselves, so `make deploy` is only needed for `make smoke`.

```bash
make up-full && make build && make deploy && make deploy-eventing && make smoke
```

Then run an experiment and the analysis. `python3 <runner> --help` lists every setting.

```bash
python3 experiments/exp1-latency/run_e1.py
python3 experiments/exp2-scale-zero/run_e2.py
python3 experiments/exp3-resources/run_e3.py
python3 experiments/analysis/analyze.py
```

Try a short version first:

```bash
python3 experiments/exp1-latency/run_e1.py --runs 1 --rates 10 --duration 30s --warmup 15s
python3 experiments/exp2-scale-zero/run_e2.py --runs 1 --requests 20 --cases scale-to-zero
python3 experiments/exp3-resources/run_e3.py --runs 1 --rates 5,10 --step-duration 1m --warmup 30s
```

With the default settings, the load alone takes about 3.6 hours in E1 and 2.6 hours in E3. Redeploying and waiting for pods to stop comes on top. E2 spends nearly all its time waiting for pods to stop, several minutes per run, with 27 runs.

If the Knative gateway isn't at `http://localhost:8080`, for example because you use a port-forward, pass `--gateway`. The runners ask Knative for the host name of `order-api`.

The unit tests need no cluster:

```bash
client/.venv/bin/pytest experiments/tests
```

## What the runners do

- **Same settings for every mode.** A runner writes a Kustomize layer on top of a mode's overlay, and keeps it in the result directory. It adds the same `min-scale` and `max-scale` to every mode (PF10, R5). E1 and E3 use `min-scale` 1, and E2 uses 0. `max-scale` is 5 everywhere.
- **No leftovers.** A run starts once the previous revision's pods are gone, and all its earlier orders are in PostgreSQL. E1 and E3 also restart Jaeger before each run, because it keeps every trace in memory and has a 512 MiB limit.
- **Rotating order.** Each repetition runs every mode once and starts with a different one, so a laptop that heats up doesn't favour a mode (R5).
- **Checks.** A run that isn't comparable, for example because requests failed or Jaeger restarted, gets a warning in its result file. The analysis lists those runs first.
- **Lost spans in E1 and E3.** After each run in a traced mode, the runner takes 300 random orders of the run from PostgreSQL and checks their traces in Jaeger. If spans are missing, the run gets a warning. E2 checks every order.
- **Short failures.** A failed `kubectl` or `psql` call is tried again, so that a slow answer from the cluster doesn't end hours of measurements.

## Results

Every execution creates `experiments/results/<experiment>-<date>-<time>/`, which git ignores. Copy the results used in the report to shared storage.

| File | Content |
|---|---|
| `metadata.json` | Settings, commit, uncommitted changes, machine, Docker memory and date (PF8) |
| `<mode>-…-run<number>.json` | The result of one run, read by the analysis |
| `…-k6.json` | k6's own summary |
| `deploy-…/kustomization.yaml` | What was deployed |

Commit before a final run, and run `make build` after changing code. Each result also records the IDs of the images that ran.

## Choices

| Choice | Value | Why |
|---|---|---|
| Reference machine (R5) | Ioana's laptop, Windows 11 with WSL2, 15 GB for Docker | Runs all three experiments, and the final runs are done by one person |
| Cap on pods (R6) | 5 per function, every mode and experiment | A burst of 20 requests from zero started 13 pods per function. 5 leaves room for E3's extra replicas |
| E2's pending and crash cases | 300 s export delay and batch size 4096, for `otel-batch` and the sidecar | Both hold every span of a burst until the pod stops |
| E2's crash case | Added, see [decision 0005](../docs/decisions/0005-e2-crash-case.md) | Without it, `otel-batch` and `uds` tie on K2 |
