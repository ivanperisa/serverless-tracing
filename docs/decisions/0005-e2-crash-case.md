# 0005: E2 also kills the function while spans are pending

Status: Accepted by the Experiments workstream. The team was informed on 28 December 2026. Its agreement isn't recorded yet.

## Context

RQ2 asks whether the sidecar reduces trace loss compared with in-function export. The plan's two cases in E2 stop pods with SIGTERM. On 28 December, a trial of E2 on the cluster showed that `otel-batch` loses nothing in either case: with a 300 s export delay, Jaeger had 0 of 80 spans before the pods stopped and 80 of 80 after. The Python SDK exports its buffer when the process exits after SIGTERM ([R3](../risks.md#r3-baseline-exporters-lose-less-than-expected)). The sidecar did the same, so the plan's cases can only show a tie on K2.

A function process doesn't always get a clean SIGTERM. It can crash, or Kubernetes can kill it when it runs out of memory. Spans that `otel-batch` holds in the function's memory are then lost, while spans already written to the sidecar survive. This is the case in which the two designs really differ.

## Decision

E2 gets a third case, `crash`. Like the `pending` case, `otel-batch` and the sidecar both get an export delay of 300 s and a batch size larger than the burst. Once every order is in PostgreSQL, the runner kills every function process with SIGKILL, waits until Kubernetes has restarted them, and then deletes the pods as in the `pending` case.

The kill comes from the kind node, through `docker exec` and `crictl`, because a process can't SIGKILL the PID 1 of its own container. The sidecar and the queue-proxy keep running, as they would after a crash of the function alone.

The plan's two cases stay unchanged. The report presents the three cases separately.

## Consequences

- E2 can show the difference that RQ2 is about, not only a tie. In a trial on 30 December with 20 orders per mode, `otel-batch` delivered 0 of 80 spans after the crash, and `otel-sync` and `uds` delivered all 80.
- The crash case is our addition, so the report has to say that it isn't in the proposal and why we added it.
- E2 takes about a third longer.
- The runner needs `docker` on the machine that runs it, which every member already has for `make build`.
