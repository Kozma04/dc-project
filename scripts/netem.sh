#!/usr/bin/env bash
# Device-side network impairment (tc netem) on the egress of every running
# workload publisher container.
#
#   scripts/netem.sh apply | status | disable
#
# The script works on the RUNNING containers whose Compose service name starts
# with SERVICE_PREFIX (default workload_), so it is independent of the scale
# (10, 50 or 100 publishers) and of the Compose files used to start them.
# Containers are handled in parallel (NETEM_JOBS at a time).
set -Eeuo pipefail

SERVICE_PREFIX="${SERVICE_PREFIX:-workload_}"
NETEM_IFACE="${NETEM_IFACE:-eth0}"
NETEM_DELAY="${NETEM_DELAY:-20ms}"
NETEM_JITTER="${NETEM_JITTER:-5ms}"
NETEM_LOSS="${NETEM_LOSS:-1%}"
# Optional: NETEM_SEED=S seeds the netem random generator of each container
# with S + DEVICE_INDEX (needs iproute2 >= 6.6 and Linux >= 6.6). If the tc or
# kernel in use does not know "seed", the rule is applied without it and the
# output says so.
NETEM_SEED="${NETEM_SEED:-}"
NETEM_JOBS="${NETEM_JOBS:-8}"

usage() {
  cat <<USAGE
Usage: $(basename "$0") {apply|disable|status}

  apply    Apply delay/jitter/loss to every running ${SERVICE_PREFIX}* container.
  disable  Remove this script's root netem qdisc from every running ${SERVICE_PREFIX}* container.
  status   Show the qdisc (with counters) on every running ${SERVICE_PREFIX}* container.

Environment overrides:
  SERVICE_PREFIX  Default: workload_
  NETEM_IFACE     Default: eth0
  NETEM_DELAY     Default: 20ms
  NETEM_JITTER    Default: 5ms
  NETEM_LOSS      Default: 1%
  NETEM_SEED      Default: empty (kernel picks a random seed per qdisc)
  NETEM_JOBS      Default: 8 containers in parallel
USAGE
}

MODE="${1:-}"
case "$MODE" in
  apply|disable|status) ;;
  *) usage; exit 2 ;;
esac

command -v docker >/dev/null 2>&1 || { echo "ERROR: docker was not found in PATH." >&2; exit 1; }

# "<container id> <compose service>" for every running workload container, sorted by service.
mapfile -t TARGETS < <(
  docker ps --format '{{.ID}} {{.Label "com.docker.compose.service"}}' \
    | awk -v p="$SERVICE_PREFIX" 'index($2, p) == 1' | sort -k2
)
if ((${#TARGETS[@]} == 0)); then
  echo "ERROR: no running containers with a Compose service name starting with '$SERVICE_PREFIX'." >&2
  exit 1
fi

TMP="$(mktemp -d)"
trap 'rm -rf "$TMP"' EXIT

# Runs inside the container (sh). $1 = mode, then iface delay jitter loss seed.
read -r -d '' IN_CONTAINER <<'SH' || true
mode="$1"; iface="$2"; delay="$3"; jitter="$4"; loss="$5"; seed="$6"
command -v tc >/dev/null 2>&1 || { echo "ERROR: tc is missing; rebuild the publisher image." >&2; exit 127; }
ip link show dev "$iface" >/dev/null 2>&1 || { echo "ERROR: interface $iface not found." >&2; exit 2; }
case "$mode" in
  apply)
    if [ -n "$seed" ]; then
      s=$((seed + ${DEVICE_INDEX:-0}))
      if tc qdisc replace dev "$iface" root netem delay "$delay" "$jitter" loss random "$loss" seed "$s" 2>/dev/null; then
        echo "CMD tc qdisc replace dev $iface root netem delay $delay $jitter loss random $loss seed $s"
        exit 0
      fi
      echo "NOTE netem seed not supported here; applying without seed"
    fi
    tc qdisc replace dev "$iface" root netem delay "$delay" "$jitter" loss random "$loss" || exit 1
    echo "CMD tc qdisc replace dev $iface root netem delay $delay $jitter loss random $loss"
    ;;
  disable)
    case "$(tc qdisc show dev "$iface")" in
      *netem*) tc qdisc del dev "$iface" root || exit 1; echo "Removed root netem qdisc from $iface" ;;
      *) echo "No netem qdisc found on $iface; leaving existing qdisc unchanged" ;;
    esac
    ;;
  status)
    tc -s qdisc show dev "$iface"
    ;;
esac
SH

run_one() {
  local id="$1" service="$2"
  if docker exec -u 0 "$id" sh -c "$IN_CONTAINER" sh \
       "$MODE" "$NETEM_IFACE" "$NETEM_DELAY" "$NETEM_JITTER" "$NETEM_LOSS" "$NETEM_SEED" \
       > "$TMP/$service.out" 2>&1; then
    echo ok > "$TMP/$service.rc"
  else
    echo failed > "$TMP/$service.rc"
  fi
}

for target in "${TARGETS[@]}"; do
  read -r id service <<<"$target"
  run_one "$id" "$service" &
  # limit the number of parallel docker exec calls
  while (($(jobs -rp | wc -l) >= NETEM_JOBS)); do wait -n || true; done
done
wait

processed=0
failed=0
for target in "${TARGETS[@]}"; do
  read -r id service <<<"$target"
  echo "---- $service ----"
  cat "$TMP/$service.out" 2>/dev/null || true
  if [[ "$(cat "$TMP/$service.rc" 2>/dev/null)" == ok ]]; then
    ((processed+=1))
  else
    echo "FAILED $service" >&2
    ((failed+=1))
  fi
done

echo
echo "Summary: mode=$MODE processed=$processed failed=$failed"
((failed == 0))
