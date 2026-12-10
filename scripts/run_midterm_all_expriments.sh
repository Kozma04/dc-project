#!/bin/bash

N=3

for ((i=1; i<=N; i++)); do
    echo "Running iteration $i/$N with RUN_SEED=$((i * 101))"
    RUN_SEED=$((i * 101)) sudo scripts/run_midterm.sh
done