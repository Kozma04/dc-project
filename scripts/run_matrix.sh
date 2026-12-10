#!/usr/bin/env bash
# Runs the whole experiment matrix in randomized order and then builds all
# tables and plots.
#
#   scripts/run_matrix.sh core      60 runs: 10/50/100 publishers x QoS 0/1 x steady/bursty x 5 seeds
#   scripts/run_matrix.sh tls       20 runs: 50/100 publishers, QoS 1, steady, TLS off/on x 5 seeds
#   scripts/run_matrix.sh all       core, then tls            (default)
#   scripts/run_matrix.sh plan      only print the run order
#
# Environment:
#   SEEDS="101 202 303 404 505"   repetitions (one run per seed and condition)
#   ORDER_SEED=909        seed of the randomized run order
#   PAUSE=30              seconds between runs
#   FORCE=1               repeat runs that already have a complete manifest
#   SETTLE, DURATION, NETEM_*   passed to scripts/run_experiment.sh
#
# The script can be interrupted and started again: runs that already finished
# (a manifest with status "complete" for the same study, scale, QoS, load, seed
# and TLS state) are skipped. A failed run is retried once.
set -Eeuo pipefail
cd "$(dirname "${BASH_SOURCE[0]}")/.."

WHAT=${1:-all}
SEEDS=${SEEDS:-"101 202 303 404 505"}
ORDER_SEED=${ORDER_SEED:-909}
PAUSE=${PAUSE:-30}
export SETTLE=${SETTLE:-15} DURATION=${DURATION:-120}

if [[ -n "${PYTHON_BIN:-}" ]]; then
    :
elif [[ -n "${VIRTUAL_ENV:-}" || -n "${CONDA_PREFIX:-}" ]]; then
    PYTHON_BIN="$(command -v python || true)"
elif [[ -x .venv/bin/python ]]; then
    PYTHON_BIN="$PWD/.venv/bin/python"
else
    PYTHON_BIN="$(command -v python3 || command -v python || true)"
fi
export PYTHON_BIN
[[ -n "$PYTHON_BIN" ]] || { echo "ERROR: no Python found" >&2; exit 1; }

case "$WHAT" in
    core) STUDIES=(core) ;;
    tls) STUDIES=(tls) ;;
    all) STUDIES=(core tls) ;;
    plan) STUDIES=(core tls) ;;
    *) sed -n '2,20p' "$0"; exit 2 ;;
esac

mkdir -p logs
for study in "${STUDIES[@]}"; do
    # shellcheck disable=SC2086
    "$PYTHON_BIN" scripts/matrix_plan.py --study "$study" --seeds $SEEDS --order-seed "$ORDER_SEED" > "logs/matrix_plan_${study}.csv"
done
if [[ "$WHAT" == plan ]]; then
    for study in "${STUDIES[@]}"; do echo "# logs/matrix_plan_${study}.csv"; cat "logs/matrix_plan_${study}.csv"; done
    exit 0
fi

# tcpdump needs sudo: ask once, then keep the ticket alive for the whole matrix
sudo -v
( while true; do sudo -n true 2>/dev/null || exit; sleep 50; done ) &
KEEPALIVE=$!
trap 'kill $KEEPALIVE 2>/dev/null || true' EXIT

STARTED=$(date +%s)
done_runs=0; skipped=0; failed=0
for study in "${STUDIES[@]}"; do
    total=$(($(wc -l < "logs/matrix_plan_${study}.csv") - 1))
    while IFS=, read -r order _ n qos load seed tls; do
        [[ "$order" == order ]] && continue
        label="[$study $order/$total] n=$n qos=$qos load=$load seed=$seed tls=$tls"
        if [[ -z "${FORCE:-}" ]] && "$PYTHON_BIN" scripts/manifest.py find logs \
              study="$study" publishers="$n" qos="$qos" load="$load" run_seed="$seed" tls="$tls" \
              settle_s="$SETTLE" duration_s="$DURATION" >/dev/null; then
            echo "$label: already complete, skipped"
            skipped=$((skipped + 1))
            continue
        fi
        echo
        echo "################ $label ################"
        ok=0
        for attempt in 1 2; do
            if STUDY="$study" N="$n" PUBLISH_QOS="$qos" LOAD_MODE="$load" RUN_SEED="$seed" TLS="$tls" \
                 scripts/run_experiment.sh < /dev/null; then
                ok=1
                break
            fi
            echo "$label: attempt $attempt failed" >&2
            sleep 10
        done
        if [[ "$ok" == 1 ]]; then done_runs=$((done_runs + 1)); else failed=$((failed + 1)); fi
        sleep "$PAUSE"
    done < "logs/matrix_plan_${study}.csv"
done

echo
echo "matrix finished in $(( ($(date +%s) - STARTED) / 60 )) min: $done_runs run, $skipped skipped, $failed failed"
echo ">> summary tables and plots"
"$PYTHON_BIN" analysis/summarize.py logs
[[ "$failed" == 0 ]]
