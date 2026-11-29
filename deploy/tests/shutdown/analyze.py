"""Summarises one shutdown probe run for risk R1.

Usage: analyze.py <run directory>

The directory holds the logs and files that run.sh collects: function.log,
sidecar.log, pod.json, request.txt and t0 (when termination was triggered, in
nanoseconds since the epoch).
"""

import json
import sys
from pathlib import Path


def load(path: Path) -> list[dict]:
    events = []
    if not path.exists():
        return events
    for line in path.read_text().splitlines():
        if line.startswith("{"):
            try:
                events.append(json.loads(line))
            except json.JSONDecodeError:
                pass
    return events


def first(events: list[dict], name: str) -> dict | None:
    return next((e for e in events if e["event"] == name), None)


def at(event: dict | None, t0: int) -> str:
    """Time of an event relative to the termination trigger."""
    if event is None:
        return "not seen"
    return f"{(event['t'] - t0) / 1e9:+.2f} s"


def pre_stop(pod_file: Path) -> list[str]:
    if not pod_file.exists():
        return ["pod.json missing"]
    pod = json.loads(pod_file.read_text())
    lines = [f"terminationGracePeriodSeconds: {pod['spec'].get('terminationGracePeriodSeconds')}"]
    for container in pod["spec"]["containers"]:
        hook = container.get("lifecycle", {}).get("preStop")
        lines.append(f"preStop on {container['name']}: {json.dumps(hook) if hook else 'none'}")
    return lines


def main() -> int:
    run = Path(sys.argv[1])
    t0 = int((run / "t0").read_text())
    function = load(run / "function.log")
    receiver = load(run / "sidecar.log")
    request = (run / "request.txt").read_text().strip() if (run / "request.txt").exists() else ""

    sends = [e for e in function if e["event"] == "send"]
    sent = {e["seq"] for e in sends if e["ok"]}
    sent_after = {e["seq"] for e in sends if e["ok"] and e["phase"] == "after_sigterm"}
    failed = [e for e in sends if not e["ok"]]
    received = {e["seq"] for e in receiver if e["event"] == "recv"}
    request_end = first(function, "request_end")

    lines = [
        f"Run: {run.name}",
        "",
        "Pod",
        *(f"  {line}" for line in pre_stop(run / "pod.json")),
        "",
        "Timeline, relative to the termination trigger",
        f"  function SIGTERM:  {at(first(function, 'sigterm'), t0)}",
        f"  sidecar SIGTERM:   {at(first(receiver, 'sigterm'), t0)}",
        f"  request finished:  {at(request_end, t0)}"
        + (f" (after function SIGTERM: {request_end['after_sigterm']})" if request_end else ""),
        f"  function exit:     {at(first(function, 'exit'), t0)}",
        f"  sidecar exit:      {at(first(receiver, 'exit'), t0)}",
        "",
        "Spans",
        f"  sent:                    {len(sent)}",
        f"  sent after SIGTERM:      {len(sent_after)}",
        f"  received:                {len(sent & received)} of {len(sent)}",
        f"  received after SIGTERM:  {len(sent_after & received)} of {len(sent_after)}",
        f"  send failures:           {len(failed)}"
        + (f" (first: {at(failed[0], t0)}, {failed[0]['error']})" if failed else ""),
        "",
        f"Request (HTTP status, duration): {request or 'not recorded'}",
    ]
    print("\n".join(lines))
    return 0


if __name__ == "__main__":
    sys.exit(main())
