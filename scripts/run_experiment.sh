#!/usr/bin/env bash
# One complete measured run for any point of the experiment matrix.
#
#   scripts/run_experiment.sh                         # 10 publishers, QoS 0, steady, seed 101, no TLS
#   N=50  PUBLISH_QOS=1 LOAD_MODE=bursty RUN_SEED=202 scripts/run_experiment.sh
#   N=100 PUBLISH_QOS=1 TLS=1 STUDY=tls               scripts/run_experiment.sh
#
# Settings (environment variables):
#   N            10 | 50 | 100 publishers                        (default 10)
#   PUBLISH_QOS  0 | 1                                           (default 0)
#   LOAD_MODE    steady | bursty                                 (default steady)
#   RUN_SEED     run seed S; publisher seed = S + device index   (default 101)
#   TLS          0 | 1  (1 = publishers and bridge use TLS, port 8883)   (default 0)
#   STUDY        label stored in the manifest: core | tls | ...  (default core)
#   SETTLE       seconds discarded before the measured window    (default 15)
#   DURATION     measured seconds                                (default 120)
#   NETEM        on | off  (off = no impairment, for debugging only)     (default on)
#   NETEM_DELAY / NETEM_JITTER / NETEM_LOSS   impairment (default 20ms / 5ms / 1%), see scripts/netem.sh
#   REPORT_MODE  always | deadband  (extension B, power meters only)  (default always)
#   DEADBAND_W   dead-band in watts for REPORT_MODE=deadband        (default 0)
#
# What is measured: only messages PUBLISHED inside the window [t_start, t_end)
# are analysed. The window starts SETTLE seconds after netem is active on all
# publishers; both limits are stored in the manifest in ns since the epoch.
# In bursty mode the window is placed so that it starts 10 s before a burst
# (bursts are tied to the wall-clock minute), so every bursty run contains the
# same two complete bursts, at 10-20 s and 70-80 s of the window.
set -Eeuo pipefail
cd "$(dirname "${BASH_SOURCE[0]}")/.."

# ---------- host Python for the analysis (same rule as before) ----------
if [[ -n "${PYTHON_BIN:-}" ]]; then
    :
elif [[ -n "${VIRTUAL_ENV:-}" || -n "${CONDA_PREFIX:-}" ]]; then
    PYTHON_BIN="$(command -v python || true)"
elif [[ -x .venv/bin/python ]]; then
    PYTHON_BIN="$PWD/.venv/bin/python"
else
    PYTHON_BIN="$(command -v python3 || command -v python || true)"
fi
if [[ -z "$PYTHON_BIN" ]]; then
    echo "ERROR: No Python executable found for analysis." >&2
    exit 1
fi
if ! "$PYTHON_BIN" -c 'import pandas, numpy, matplotlib' >/dev/null 2>&1; then
    echo "ERROR: Analysis dependencies missing for: $PYTHON_BIN" >&2
    echo "  \"$PYTHON_BIN\" -m pip install -r analysis/requirements.txt" >&2
    exit 1
fi

# ---------- settings ----------
N=${N:-10}
export RUN_SEED=${RUN_SEED:-101}
export PUBLISH_QOS=${PUBLISH_QOS:-0}
export LOAD_MODE=${LOAD_MODE:-steady}
TLS=${TLS:-0}
STUDY=${STUDY:-core}
SETTLE=${SETTLE:-15}
DURATION=${DURATION:-120}
NETEM=${NETEM:-on}
export NETEM_DELAY=${NETEM_DELAY:-20ms} NETEM_JITTER=${NETEM_JITTER:-5ms} NETEM_LOSS=${NETEM_LOSS:-1%}
export REPORT_MODE=${REPORT_MODE:-always} DEADBAND_W=${DEADBAND_W:-0}

case "$N" in 10|50|100) ;; *) echo "ERROR: N must be 10, 50 or 100" >&2; exit 2 ;; esac
case "$PUBLISH_QOS" in 0|1) ;; *) echo "ERROR: PUBLISH_QOS must be 0 or 1" >&2; exit 2 ;; esac
case "$LOAD_MODE" in steady|bursty) ;; *) echo "ERROR: LOAD_MODE must be steady or bursty" >&2; exit 2 ;; esac
case "$TLS" in 0|1) ;; *) echo "ERROR: TLS must be 0 or 1" >&2; exit 2 ;; esac
case "$NETEM" in on|off) ;; *) echo "ERROR: NETEM must be on or off" >&2; exit 2 ;; esac
case "$REPORT_MODE" in always|deadband) ;; *) echo "ERROR: REPORT_MODE must be always or deadband" >&2; exit 2 ;; esac
[[ "$DEADBAND_W" =~ ^[0-9]+([.][0-9]+)?$ ]] || { echo "ERROR: DEADBAND_W must be a number of watts" >&2; exit 2; }
grep -q '^INFLUXDB_TOKEN=.' .env 2>/dev/null || { echo "ERROR: .env with INFLUXDB_TOKEN is missing (README section 4)." >&2; exit 1; }

if [[ "$N" == 10 ]]; then
    WORKLOAD_FILE=compose.workload.yml
else
    WORKLOAD_FILE="compose.workload.n$N.yml"
fi
[[ -f "$WORKLOAD_FILE" ]] || "$PYTHON_BIN" publishers/generate_compose.py --devices "$N" --output "$WORKLOAD_FILE"

COMPOSE=(docker compose -f docker-compose.yml -f "$WORKLOAD_FILE" -f compose.run.yml)
if [[ "$TLS" == 1 ]]; then
    scripts/gen_certs.sh
    COMPOSE+=(-f compose.tls.yml)
    export MQTT_TLS=1 MQTT_PORT=8883
else
    export MQTT_TLS=0 MQTT_PORT=1883
fi
export MQTT_TLS_VERSION=${MQTT_TLS_VERSION:-1.3}
export BURST_ALIGN=wallclock

# the impairment and the reporting mode appear in the run name when they differ from the defaults
NAME_EXTRA=""
if [[ "$NETEM_DELAY/$NETEM_JITTER/$NETEM_LOSS" != "20ms/5ms/1%" ]]; then
    NAME_EXTRA="${NAME_EXTRA}_d${NETEM_DELAY%ms}j${NETEM_JITTER%ms}l${NETEM_LOSS%\%}"
fi
if [[ "$REPORT_MODE" == deadband ]]; then
    NAME_EXTRA="${NAME_EXTRA}_db${DEADBAND_W}"
fi
RUN_ID="${STUDY}_n${N}_q${PUBLISH_QOS}_${LOAD_MODE}_s${RUN_SEED}_tls${TLS}${NAME_EXTRA}_$(date +%m%d%H%M%S)"
export RUN_ID
OUT="logs/$RUN_ID"                         # manifest, pcap, cpu, sent logs of this run
CSV="logs/messages_${RUN_ID}.csv"          # written by the bridge container
MANIFEST="$OUT/manifest.json"
mkdir -p "$OUT/sent"

WORKLOADS=$("${COMPOSE[@]}" config --services | grep '^workload_')
N_SERVICES=$(echo "$WORKLOADS" | wc -l)
[[ "$N_SERVICES" == "$N" ]] || { echo "ERROR: $WORKLOAD_FILE has $N_SERVICES publishers, expected $N" >&2; exit 1; }

NETEM_RULE="none (NETEM=off)"
[[ "$NETEM" == on ]] && NETEM_RULE="delay ${NETEM_DELAY} ${NETEM_JITTER} loss random ${NETEM_LOSS}, publisher egress (scripts/netem.sh)"

"$PYTHON_BIN" scripts/manifest.py set "$MANIFEST" \
    run_id="$RUN_ID" status=started study="$STUDY" \
    publishers="$N" qos="$PUBLISH_QOS" load="$LOAD_MODE" run_seed="$RUN_SEED" tls="$TLS" \
    settle_s="$SETTLE" duration_s="$DURATION" \
    netem="$NETEM_RULE" workload_file="$WORKLOAD_FILE" \
    netem_delay="$NETEM_DELAY" netem_jitter="$NETEM_JITTER" netem_loss="$NETEM_LOSS" \
    report_mode="$REPORT_MODE" deadband_w="$DEADBAND_W" \
    date="$(date -Is)" docker="$(docker --version)" kernel="$(uname -r)" \
    git="$(git rev-parse --short HEAD 2>/dev/null || echo n/a)"

CPU_PID=""
CAPTURING=0
cleanup() {
    local code=$?
    trap - EXIT INT TERM
    [[ -n "$CPU_PID" ]] && kill "$CPU_PID" 2>/dev/null || true
    [[ "$CAPTURING" == 1 ]] && scripts/capture.sh stop "$OUT" >/dev/null 2>&1 || true
    remove_workloads
    if [[ $code -ne 0 ]]; then
        "$PYTHON_BIN" scripts/manifest.py set "$MANIFEST" status=failed || true
        echo "!! run $RUN_ID did not finish (exit $code); manifest marked as failed" >&2
    fi
    exit $code
}

# Removes every workload publisher container of this Compose project, also
# those left over from a run at another scale.
remove_workloads() {
    local ids
    ids=$(docker ps -a --format '{{.ID}} {{.Label "com.docker.compose.service"}}' | awk '$2 ~ /^workload_/ {print $1}')
    if [[ -n "$ids" ]]; then
        # shellcheck disable=SC2086
        docker rm -f $ids >/dev/null 2>&1 || true
    fi
}
trap cleanup EXIT INT TERM

echo "== $RUN_ID =="
echo ">> clean start: remove old publishers (demo publishers use the same client ids)"
remove_workloads
"${COMPOSE[@]}" rm -sf publisher_power publisher_thermostat publisher_ambient >/dev/null 2>&1 || true

echo ">> infrastructure (broker and bridge are recreated for every run)"
"${COMPOSE[@]}" build bridge "$(echo "$WORKLOADS" | head -1)"
"${COMPOSE[@]}" up -d --no-build influxdb grafana
"${COMPOSE[@]}" up -d --no-build --force-recreate --no-deps mosquitto bridge

for _ in $(seq 60); do
    curl -fsS -o /dev/null http://127.0.0.1:8086/health 2>/dev/null && break
    sleep 1
done
curl -fsS -o /dev/null http://127.0.0.1:8086/health || { echo "ERROR: InfluxDB is not healthy" >&2; exit 1; }
for _ in $(seq 60); do
    docker logs dc_bridge 2>&1 | grep -q "Bridge subscribed" && break
    sleep 1
done
docker logs dc_bridge 2>&1 | grep -q "Bridge subscribed" || { docker logs --tail 20 dc_bridge >&2; echo "ERROR: bridge did not subscribe" >&2; exit 1; }
[[ -f "$CSV" ]] || { echo "ERROR: bridge did not create $CSV" >&2; exit 1; }

echo ">> CPU sampler and packet capture"
"$PYTHON_BIN" scripts/cpu_sample.py --out "$OUT/cpu.csv" --interval 1 dc_mosquitto dc_bridge dc_influxdb &
CPU_PID=$!
scripts/capture.sh start "$OUT"
CAPTURING=1

echo ">> $N publishers"
# shellcheck disable=SC2086
"${COMPOSE[@]}" up -d --no-build --no-deps $WORKLOADS
# every publisher creates its sent log with its first publish, i.e. after it connected
for _ in $(seq 180); do
    connected=$(find "$OUT/sent" -name '*.csv' | wc -l)
    [[ "$connected" -ge "$N" ]] && break
    sleep 1
done
[[ "$connected" -ge "$N" ]] || { echo "ERROR: only $connected of $N publishers are publishing" >&2; exit 1; }

if [[ "$NETEM" == on ]]; then
    NETEM_SEED="$RUN_SEED" scripts/netem.sh apply > "$OUT/netem_apply.txt" 2>&1 \
        || { tail -20 "$OUT/netem_apply.txt" >&2; echo "ERROR: netem could not be applied" >&2; exit 1; }
    tail -1 "$OUT/netem_apply.txt"
    NETEM_CMD=$(grep -m1 '^CMD ' "$OUT/netem_apply.txt" | cut -c5-)
else
    echo "NETEM=off: no impairment" | tee "$OUT/netem_apply.txt"
    NETEM_CMD="none"
fi
ONE=$(docker ps --format '{{.ID}} {{.Label "com.docker.compose.service"}}' | awk '$2 ~ /^workload_/ {print $1; exit}')
TC_VERSION=$(docker exec "$ONE" tc -V 2>/dev/null || echo unknown)

# ---------- measured window ----------
NOW=$(date +%s)
EXTRA=0
if [[ "$LOAD_MODE" == bursty ]]; then
    # start the window at second 50 of a wall-clock minute = 10 s before a burst
    EXTRA=$(( ( (50 - (NOW + SETTLE)) % 60 + 60 ) % 60 ))
fi
T_START=$((NOW + SETTLE + EXTRA))
T_END=$((T_START + DURATION))
"$PYTHON_BIN" scripts/manifest.py set "$MANIFEST" \
    t_start_ns="${T_START}000000000" t_end_ns="${T_END}000000000" \
    netem_command="$NETEM_CMD" netem_seed_base="$RUN_SEED" tc_version="$TC_VERSION"
echo ">> measuring: window starts in $((SETTLE + EXTRA)) s and lasts ${DURATION} s"
sleep $((T_END - $(date +%s) + 3))

# ---------- stop and collect evidence ----------
scripts/netem.sh status > "$OUT/netem_status.txt" 2>&1 || true   # qdisc counters = proof netem was active
# shellcheck disable=SC2086
"${COMPOSE[@]}" stop -t 5 $WORKLOADS >/dev/null 2>&1
sleep 3                                                          # let the bridge finish its queue
scripts/capture.sh stop "$OUT"
CAPTURING=0
kill "$CPU_PID" 2>/dev/null || true
CPU_PID=""
# shellcheck disable=SC2086
"${COMPOSE[@]}" logs --no-color --no-log-prefix $WORKLOADS > "$OUT/publishers.log" 2>&1 || true
docker logs dc_bridge > "$OUT/bridge.log" 2>&1 || true
docker logs dc_mosquitto > "$OUT/mosquitto.log" 2>&1 || true
remove_workloads                                                 # removes containers => netem state disappears too

TLS_NEGOTIATED="none"
[[ "$TLS" == 1 ]] && TLS_NEGOTIATED=$(grep -m1 -o '\[TLS[^]]*\]' "$OUT/bridge.log" | tr -d '[]' || echo unknown)
"$PYTHON_BIN" scripts/manifest.py set "$MANIFEST" status=complete \
    tls_negotiated="${TLS_NEGOTIATED:-unknown}" \
    mosquitto_version="$( (docker exec dc_mosquitto mosquitto -h 2>/dev/null || true) | head -1)" \
    publish_failures="$(grep -c 'Publish failed' "$OUT/publishers.log" || true)" \
    influx_write_failures="$(grep -c 'Influx write failed' "$OUT/bridge.log" || true)"

echo ">> analysis"
"$PYTHON_BIN" analysis/kpi.py --manifest "$MANIFEST"
"$PYTHON_BIN" analysis/plot.py --manifest "$MANIFEST"
echo ">> results: $CSV, logs/messages_${RUN_ID}_kpi.csv, logs/${RUN_ID}_latency_p50_p95.png, $OUT/"
