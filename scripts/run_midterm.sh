#!/usr/bin/env bash
# Midterm run: 10 publishers, QoS 0, steady load, seed 101, netem 20 ms / 5 ms / 1 %,
# 10 s settling + 120 s measured. Kept for the midterm demo; it now calls the
# general runner, which also handles 50/100 publishers, bursty load and TLS.
# Other runs:  PUBLISH_QOS=1 LOAD_MODE=bursty RUN_SEED=202 scripts/run_midterm.sh
set -Eeuo pipefail
cd "$(dirname "${BASH_SOURCE[0]}")/.."
N=10 STUDY=${STUDY:-midterm} SETTLE=${SETTLE:-10} DURATION=${DURATION:-120} exec scripts/run_experiment.sh
