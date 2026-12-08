#!/usr/bin/env bash
set -euo pipefail

# Optional tc netem controller for net_edge_fog (LAN) and net_fog_cloud (WAN).
# Requires containers started with:
#   docker compose -f docker-compose.yml -f docker-compose.netem.yml up --build -d

EDGE_CTR="livestock-edge-gateway"
FOG_CTR="livestock-fog-farm-hub"
CLOUD_CTR="livestock-cloud-analytics"

LAN_DELAY="10ms"
LAN_JITTER="2ms"
LAN_LOSS="0%"

WAN_DELAY="80ms"
WAN_JITTER="15ms"
WAN_LOSS="0%"
WAN_RATE="5mbit"

usage() {
  cat <<'EOF'
Usage:
  ./scripts/netem_control.sh apply [options]
  ./scripts/netem_control.sh preset <rural|degraded>
  ./scripts/netem_control.sh status
  ./scripts/netem_control.sh clear

Options for `apply`:
  --lan-delay  <val>   (default: 10ms)
  --lan-jitter <val>   (default: 2ms)
  --lan-loss   <val>   (default: 0%)
  --wan-delay  <val>   (default: 80ms)
  --wan-jitter <val>   (default: 15ms)
  --wan-loss   <val>   (default: 0%)
  --wan-rate   <val>   (default: 5mbit)
EOF
}

resolve_iface_to_peer() {
  local container="$1"
  local peer_host="$2"
  docker exec "$container" sh -c "
    ip_addr=\$(getent hosts '$peer_host' | awk 'NR==1 {print \$1}')
    if [ -z \"\$ip_addr\" ]; then
      echo ''
      exit 1
    fi
    ip route get \"\$ip_addr\" | awk '{for (i=1; i<=NF; i++) if (\$i==\"dev\") {print \$(i+1); exit}}'
  "
}

apply_tc_rule() {
  local container="$1"
  local iface="$2"
  local delay="$3"
  local jitter="$4"
  local loss="$5"
  local rate="${6:-}"

  local args="delay $delay $jitter"
  if [ "$loss" != "0%" ] && [ "$loss" != "0" ]; then
    args="$args loss $loss"
  fi
  if [ -n "$rate" ]; then
    args="$args rate $rate"
  fi

  local out
  if ! out=$(docker exec "$container" tc qdisc replace dev "$iface" root netem $args 2>&1); then
    if echo "$out" | grep -qiE "Operation not permitted|RTNETLINK answers: Operation not permitted"; then
      echo "[ERROR] Permission denied running tc on $container ($iface)." >&2
      echo "Start the stack with the netem overlay first:" >&2
      echo "  docker compose -f docker-compose.yml -f docker-compose.netem.yml up -d" >&2
      exit 1
    fi
    echo "[ERROR] Failed tc on $container ($iface): $out" >&2
    exit 1
  fi
}

clear_tc_rule() {
  local container="$1"
  local iface="$2"
  docker exec "$container" tc qdisc del dev "$iface" root 2>/dev/null || true
}

discover_interfaces() {
  EDGE_LAN_IF=$(resolve_iface_to_peer "$EDGE_CTR" "fog-farm-hub")
  FOG_LAN_IF=$(resolve_iface_to_peer "$FOG_CTR" "edge-gateway")
  FOG_WAN_IF=$(resolve_iface_to_peer "$FOG_CTR" "cloud-analytics")
  CLOUD_WAN_IF=$(resolve_iface_to_peer "$CLOUD_CTR" "fog-farm-hub")

  if [ -z "$EDGE_LAN_IF" ] || [ -z "$FOG_LAN_IF" ] || [ -z "$FOG_WAN_IF" ] || [ -z "$CLOUD_WAN_IF" ]; then
    echo "[ERROR] Could not resolve container interfaces. Are the Docker containers running?" >&2
    exit 1
  fi
}

cmd_apply() {
  discover_interfaces
  echo "Applying tc netem:"
  echo "  net_edge_fog  (LAN): delay=$LAN_DELAY jitter=$LAN_JITTER loss=$LAN_LOSS ($EDGE_CTR:$EDGE_LAN_IF <-> $FOG_CTR:$FOG_LAN_IF)"
  echo "  net_fog_cloud (WAN): delay=$WAN_DELAY jitter=$WAN_JITTER loss=$WAN_LOSS rate=$WAN_RATE ($FOG_CTR:$FOG_WAN_IF <-> $CLOUD_CTR:$CLOUD_WAN_IF)"

  apply_tc_rule "$EDGE_CTR"  "$EDGE_LAN_IF"  "$LAN_DELAY" "$LAN_JITTER" "$LAN_LOSS"
  apply_tc_rule "$FOG_CTR"   "$FOG_LAN_IF"   "$LAN_DELAY" "$LAN_JITTER" "$LAN_LOSS"
  apply_tc_rule "$FOG_CTR"   "$FOG_WAN_IF"   "$WAN_DELAY" "$WAN_JITTER" "$WAN_LOSS" "$WAN_RATE"
  apply_tc_rule "$CLOUD_CTR" "$CLOUD_WAN_IF" "$WAN_DELAY" "$WAN_JITTER" "$WAN_LOSS" "$WAN_RATE"
  echo "Done."
}

cmd_clear() {
  discover_interfaces
  clear_tc_rule "$EDGE_CTR"  "$EDGE_LAN_IF"
  clear_tc_rule "$FOG_CTR"   "$FOG_LAN_IF"
  clear_tc_rule "$FOG_CTR"   "$FOG_WAN_IF"
  clear_tc_rule "$CLOUD_CTR" "$CLOUD_WAN_IF"
  echo "Cleared tc netem qdiscs on net_edge_fog and net_fog_cloud."
}

cmd_status() {
  discover_interfaces
  echo "=== $EDGE_CTR ($EDGE_LAN_IF -> net_edge_fog) ==="
  docker exec "$EDGE_CTR" tc qdisc show dev "$EDGE_LAN_IF"
  echo "=== $FOG_CTR ($FOG_LAN_IF -> net_edge_fog) ==="
  docker exec "$FOG_CTR" tc qdisc show dev "$FOG_LAN_IF"
  echo "=== $FOG_CTR ($FOG_WAN_IF -> net_fog_cloud) ==="
  docker exec "$FOG_CTR" tc qdisc show dev "$FOG_WAN_IF"
  echo "=== $CLOUD_CTR ($CLOUD_WAN_IF -> net_fog_cloud) ==="
  docker exec "$CLOUD_CTR" tc qdisc show dev "$CLOUD_WAN_IF"
}

if [ $# -lt 1 ]; then
  usage
  exit 1
fi

SUBCMD="$1"
shift

case "$SUBCMD" in
  apply)
    while [ $# -gt 0 ]; do
      case "$1" in
        --lan-delay)  LAN_DELAY="$2"; shift 2 ;;
        --lan-jitter) LAN_JITTER="$2"; shift 2 ;;
        --lan-loss)   LAN_LOSS="$2"; shift 2 ;;
        --wan-delay)  WAN_DELAY="$2"; shift 2 ;;
        --wan-jitter) WAN_JITTER="$2"; shift 2 ;;
        --wan-loss)   WAN_LOSS="$2"; shift 2 ;;
        --wan-rate)   WAN_RATE="$2"; shift 2 ;;
        *) echo "Unknown option: $1" >&2; usage; exit 1 ;;
      esac
    done
    cmd_apply
    ;;
  preset)
    PRESET="${1:-}"
    case "$PRESET" in
      rural)
        LAN_DELAY="10ms"; LAN_JITTER="2ms"; LAN_LOSS="0%"
        WAN_DELAY="80ms"; WAN_JITTER="15ms"; WAN_LOSS="0.5%"; WAN_RATE="5mbit"
        cmd_apply
        ;;
      degraded)
        LAN_DELAY="15ms"; LAN_JITTER="5ms"; LAN_LOSS="0.2%"
        WAN_DELAY="120ms"; WAN_JITTER="30ms"; WAN_LOSS="2%"; WAN_RATE="1mbit"
        cmd_apply
        ;;
      *)
        echo "Unknown preset: '$PRESET' (expected 'rural' or 'degraded')" >&2
        exit 1
        ;;
    esac
    ;;
  status)
    cmd_status
    ;;
  clear)
    cmd_clear
    ;;
  *)
    usage
    exit 1
    ;;
esac
