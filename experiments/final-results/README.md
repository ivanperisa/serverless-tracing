# Results of the final runs

E1, E2 and E3 ran from 31 December 2026, 13:27, to 1 January 2027, 01:52, on the reference machine (R5), with the settings from [decision 0007](../../docs/decisions/0007-experiment-settings.md). The code was commit `a37d881`, tagged `results-2026-12-31`.

- [summary.md](summary.md) has every KPI with its target, and the `.png` files are the figures.
- `e3-replicas.png` and `e3-footprint.png` were redrawn on 1 January 2027 from the same raw data, to show `order-writer`'s replicas and the memory per rate (decision 0007). The measurements and `summary.md` are unchanged.
- `raw-data.tar.xz` holds all result files, k6 summaries and logs. This recreates the summary and the figures:

  ```bash
  mkdir -p experiments/results && tar -xJf experiments/final-results/raw-data.tar.xz -C experiments/results
  make analyze RESULTS="experiments/results/e1-20261231-132711 experiments/results/e2-20261231-190003 experiments/results/e3-20261231-210124"
  ```

## Validity

- **Complete:** all 91 runs finished, 48 in E1, 27 in E2 and 16 in E3. None failed.
- **One repeated run:** in `otel-batch-run4` of E3, 1 of 52,599 requests wasn't accepted. The logs don't show why. Following the [protocol](../README.md#when-a-run-fails), it was repeated at 02:32 with the same commit and settings, without a failed request. The replaced run is in the archive under `disturbed-e3-20261231-210124`. Using it instead wouldn't change any verdict.
- **Quiet machine:** the `machine.log` files show no program outside the experiment that used much CPU for more than a moment, and the laptop didn't suspend. The load average stayed below 5.3.

## What the results show, and what they don't

- **RQ1, latency:** every target is met. `uds` adds 0.36–0.47 ms per order, and its p95 is 44–46 % below that of `otel-sync`. Against `otel-batch` it is 2–4 % lower, so those two are comparable.
- **RQ2, completeness:** if the function shuts down normally, no mode loses spans. The difference appears when it is killed while spans are pending: `uds` then delivers all of them, and `otel-batch` none. That case sets a 300 s export delay, so it shows the worst case, not a typical loss.
- **RQ3, memory:** up to 100 req/s, `uds` needs about as much memory as `otel-sync` (103–105 and 105–106 MB) and 4–6 % less than `otel-batch`. Every traced mode needs more than `none` (87–88 MB).
- **RQ3, replicas:** `uds` uses less memory than `otel-sync` over a whole run mainly because of the extra pods at 150 req/s. There, `order-api` got more than 1 pod only with `otel-sync`, and only in 2 of 4 runs. `order-writer` got a second pod in 4 of 4 runs with `none` and `otel-sync`, 2 of 4 with `otel-batch` and 1 of 4 with `uds`. Its concurrency is close to the threshold in every mode, so this doesn't show that `uds` scales better than `none`.
- **`order-writer` at 150 req/s:** it fell behind in every mode, and needed 25–55 s after the load to catch up, longest with `otel-sync`.
- **Span loss of `uds`:** the client and the sidecars counted about 1.4 million spans and dropped none. In E1 and E3, Jaeger was checked for 300 random orders per run, and in E2 for every order.
