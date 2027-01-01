#!/usr/bin/env bash
# Runs E1, E2 and E3 one after the other without supervision, then the analysis.
#
#   experiments/run_all.sh check   check that everything is ready, and build the images if needed
#   experiments/run_all.sh         check, then run everything with the default settings
#
# E1_ARGS, E2_ARGS and E3_ARGS add options for a short trial, e.g. E1_ARGS="--runs 1 --rates 10".
# Failed runs are repeated up to twice at the end of their experiment. An experiment that still
# fails doesn't stop the next one. Your kubectl context doesn't change. FORCE=1 starts in spite of
# problems, for trials only.
set -uo pipefail

root="$(cd "$(dirname "$0")/.." && pwd)"
cd "$root" || exit 1
results=experiments/results
retries=2

problems=0
problem() { echo "PROBLEM: $1"; problems=$((problems + 1)); }
note() { echo "NOTE:    $1"; }

kubeconfig="$(mktemp)"
monitor=
cleanup() {
  [ -n "$monitor" ] && kill "$monitor" 2>/dev/null
  rm -f "$kubeconfig"
}
trap cleanup EXIT
trap 'exit 130' INT TERM

check() {
  if kind get kubeconfig --name sltrace >"$kubeconfig" 2>/dev/null; then
    export KUBECONFIG="$kubeconfig"
  else
    problem "the sltrace cluster doesn't run. Start it with: make up-full"
    return
  fi
  [ -z "$(git status --porcelain)" ] || problem "there are uncommitted changes, so the commit in the results would be wrong"
  if grep -qs 0 /sys/class/power_supply/A*/online; then problem "the charger isn't plugged in"; fi
  [ "$(df --output=avail -k . | tail -1)" -gt 10000000 ] || problem "less than 10 GB of disk space are free"

  [ "$(kubectl get deployment jaeger -n observability -o jsonpath='{.spec.template.spec.containers[0].resources.limits.memory}')" = 1Gi ] \
    || problem "Jaeger doesn't have its 1 GiB limit. Run: make up-full"
  kubectl get statefulset -n monitoring -o name 2>/dev/null | grep -q prometheus \
    || problem "Prometheus is missing, which E3 needs. Run: make up-full"

  if command -v free >/dev/null && [ "$(free -m | awk 'NR==2 {print $7}')" -lt 6000 ]; then
    note "less than 6 GB of memory are available. Close other programs"
  fi
  others="$(docker ps --format '{{.Names}}' | grep -vx sltrace-control-plane | paste -sd' ')"
  [ -z "$others" ] || note "other containers use the CPU too: $others"
  if command -v systemctl >/dev/null; then
    for timer in apt-daily.timer apt-daily-upgrade.timer; do
      systemctl is-active --quiet "$timer" && note "$timer can install updates during the run"
    done
  fi
}

# Every 30 s: load, available memory and the busiest programs, to find disturbed runs later (R5).
watch_machine() {
  while sleep 30; do
    printf '%s load %s available_mb %s | %s\n' "$(date +%FT%T)" "$(cut -d' ' -f1 /proc/loadavg)" \
      "$(free -m | awk 'NR==2 {print $7}')" \
      "$(top -b -n2 -d1 -w 200 | awk '/^top/ {n++} n==2 && $1 ~ /^[0-9]+$/ && c<6 {printf "%s %s%%, ", $12, $9; c++}')"
  done
}

# run_experiment NAME RUNNER [OPTION...]
run_experiment() {
  local name="$1" runner="$2" directory attempt marker="$out/.$1-start"
  shift 2
  touch "$marker"
  echo "$(date +%T) $name starts"
  python3 -u "$runner" "$@" >"$out/$name.log" 2>&1 && ok=1 || ok=0
  directory="$(find "$results" -maxdepth 1 -type d -name "$name-*" -newer "$marker" | sort | tail -1)"
  for ((attempt = 1; ok == 0 && attempt <= retries; attempt++)); do
    [ -n "$directory" ] || break
    echo "$(date +%T) $name has failed runs, repeating them ($attempt of $retries)"
    sleep 60
    python3 -u "$runner" --resume "$directory" >>"$out/$name.log" 2>&1 && ok=1
  done
  if [ "$ok" = 1 ]; then
    echo "$(date +%T) $name finished: $directory"
  else
    echo "$(date +%T) $name FAILED, see $out/$name.log"
    failed=1
  fi
  [ -z "$directory" ] || directories+=("$directory")
}

# Building needs the internet, so it happens in the check, and only when the code has changed.
# The images then also stay the same for the whole series.
build() {
  local source built="$results/.built"
  source="$(git rev-parse HEAD:functions HEAD:client HEAD:contract HEAD:sidecar | paste -sd' ')"
  source+=" $(docker exec sltrace-control-plane cat /proc/sys/kernel/hostname /etc/machine-id | paste -sd' ')"
  if [ "$(cat "$built" 2>/dev/null)" != "$source" ]; then
    echo "Building the images"
    mkdir -p "$results"
    if ! make build >"$results/build.log" 2>&1; then
      problem "the images can't be built, see $results/build.log. Is the internet available?"
      return
    fi
    echo "$source" >"$built"
  fi
}

check
[ "$problems" -gt 0 ] && [ -z "${FORCE:-}" ] || build
if [ "$problems" -gt 0 ] && { [ -z "${FORCE:-}" ] || [ -z "${KUBECONFIG:-}" ]; }; then
  [ "${1:-}" = check ] || echo "Nothing was started."
  exit 1
fi
if [ "${1:-}" = check ]; then
  echo "Ready."
  exit 0
fi

# Closing the lid or idling must not suspend the machine.
if [ -z "${SLTRACE_AWAKE:-}" ] && command -v systemd-inhibit >/dev/null; then
  export SLTRACE_AWAKE=1
  rm -f "$kubeconfig"
  exec systemd-inhibit --what=idle:sleep:handle-lid-switch --who="serverless-tracing" \
    --why="Experiments are running" "$root/experiments/run_all.sh"
fi

out="$results/all-$(date +%Y%m%d-%H%M%S)"
mkdir -p "$out"
directories=()
failed=0
echo "Commit $(git rev-parse --short HEAD), logs in $out"
watch_machine >"$out/machine.log" 2>/dev/null &
monitor=$!

echo "$(date +%T) Testing the pipeline"
if ! { make deploy MODE=uds && make deploy-eventing && make smoke; } >"$out/setup.log" 2>&1; then
  echo "The setup failed, see $out/setup.log"
  exit 1
fi

read -ra e1_args <<<"${E1_ARGS:-}"
read -ra e2_args <<<"${E2_ARGS:-}"
read -ra e3_args <<<"${E3_ARGS:-}"
run_experiment e1 experiments/exp1-latency/run_e1.py "${e1_args[@]}"
run_experiment e2 experiments/exp2-scale-zero/run_e2.py "${e2_args[@]}"
run_experiment e3 experiments/exp3-resources/run_e3.py "${e3_args[@]}"

echo "$(date +%T) Analysing the results"
client/.venv/bin/python experiments/analysis/analyze.py "${directories[@]}" --out "$out/analysis" \
  >"$out/analysis.log" 2>&1 || { echo "The analysis failed, see $out/analysis.log"; failed=1; }
make deploy MODE=uds >>"$out/setup.log" 2>&1
echo "$(date +%T) Done. Results: $out/analysis/summary.md"
exit "$failed"
