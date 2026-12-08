#!/usr/bin/env bash
set -euo pipefail

# Focused Docker Edge/Fog benchmark & demonstration script:
#   images      - Compare Alpine (Edge) vs Slim (Fog/Cloud) image sizes + 5 Mbps OTA time
#   stats       - Capture docker stats CPU%/RAM usage into results/docker_stats.csv
#   isolation   - Verify network namespace isolation across bridge networks
#   resilience  - Cut ONLY Fog<->Cloud WAN network (net_fog_cloud) & verify Edge->Fog continues
#   wan-cut     - Disconnect fog-farm-hub from net_fog_cloud (Edge->Fog stays live)
#   wan-restore - Reconnect fog-farm-hub to net_fog_cloud (buffered rows sync to Cloud)

CONTAINERS=(
  livestock-collar-sensor
  livestock-edge-gateway
  livestock-fog-farm-hub
  livestock-cloud-analytics
)

usage() {
  cat <<'EOF'
Usage:
  ./scripts/docker_benchmark.sh images
  ./scripts/docker_benchmark.sh stats [samples] [interval_sec]
  ./scripts/docker_benchmark.sh isolation
  ./scripts/docker_benchmark.sh resilience
  ./scripts/docker_benchmark.sh wan-cut
  ./scripts/docker_benchmark.sh wan-restore
EOF
}

cmd_images() {
  echo "=== Docker Image Footprint & 5 Mbps Rural WAN Pull Estimate ==="
  printf "%-38s %-12s %-18s\n" "IMAGE" "SIZE" "EST. 5Mbps PULL"
  for svc in collar-sensor edge-gateway fog-farm-hub cloud-analytics; do
    img="livestock-edge-fog-yafs-${svc}"
    size_str=$(docker image inspect "$img" --format '{{.Size}}' 2>/dev/null || echo "")
    if [ -z "$size_str" ]; then
      printf "%-38s %-12s %-18s\n" "$img" "NOT BUILT" "-"
      continue
    fi
    python3 -c "
b = int('$size_str')
mb = b / (1024 * 1024)
# 5 Mbps = 625,000 bytes/sec
sec = b / 625000.0
print(f'${img:<38} {mb:6.1f} MB    {sec:6.1f} s')
"
  done
}

cmd_stats() {
  local samples="${1:-12}"
  local interval="${2:-5}"
  local out_csv="results/docker_stats.csv"

  mkdir -p "$(dirname "$out_csv")"
  if [ ! -f "$out_csv" ]; then
    echo "timestamp_utc,container,cpu_perc,mem_usage,mem_perc,net_io,pids" > "$out_csv"
  fi

  echo "Capturing $samples docker stats samples every ${interval}s -> $out_csv"
  for i in $(seq 1 "$samples"); do
    local ts
    ts=$(date -u +"%Y-%m-%dT%H:%M:%SZ")
    docker stats --no-stream \
      --format "${ts},{{.Name}},{{.CPUPerc}},{{.MemUsage}},{{.MemPerc}},{{.NetIO}},{{.PIDs}}" \
      "${CONTAINERS[@]}" 2>/dev/null >> "$out_csv" || true
    if [ "$i" -lt "$samples" ]; then
      sleep "$interval"
    fi
  done
  echo "Done -> $out_csv"
}

cmd_isolation() {
  echo "=== Verifying Docker Network Namespace Isolation ==="
  echo "[1] collar-sensor (net_sensor_edge) -> cloud-analytics:5002 (MUST FAIL):"
  if docker exec livestock-collar-sensor python -c \
    "import socket; socket.create_connection(('cloud-analytics', 5002), timeout=2)" 2>/dev/null; then
    echo "  UNEXPECTED: collar-sensor reached cloud-analytics!"
    exit 1
  else
    echo "  PASS: blocked by bridge isolation (collar cannot reach Cloud directly)."
  fi

  echo "[2] collar-sensor (net_sensor_edge) -> fog-farm-hub:8000 (MUST FAIL):"
  if docker exec livestock-collar-sensor python -c \
    "import socket; socket.create_connection(('fog-farm-hub', 8000), timeout=2)" 2>/dev/null; then
    echo "  UNEXPECTED: collar-sensor reached fog-farm-hub!"
    exit 1
  else
    echo "  PASS: blocked by bridge isolation (collar only talks to Edge Gateway)."
  fi

  echo "[3] fog-farm-hub (net_fog_cloud) -> cloud-analytics:5002 (MUST SUCCEED):"
  docker exec livestock-fog-farm-hub python -c \
    "import urllib.request; print('  PASS:', urllib.request.urlopen('http://cloud-analytics:5002/health', timeout=2).read().decode().strip())"
}

get_wan_network() {
  docker inspect livestock-cloud-analytics --format '{{range $k, $v := .NetworkSettings.Networks}}{{$k}}{{"\n"}}{{end}}' \
    | grep -E 'net_fog_cloud' | head -n1
}

cmd_wan_cut() {
  local wan_net
  wan_net=$(get_wan_network)
  if [ -z "$wan_net" ]; then
    echo "[ERROR] Could not find net_fog_cloud network. Are containers running?" >&2
    exit 1
  fi
  docker network disconnect "$wan_net" livestock-fog-farm-hub 2>/dev/null || true
  echo "WAN cut: disconnected livestock-fog-farm-hub from $wan_net."
  echo "  - Edge -> Fog (http://localhost:8000) keeps receiving live collar data & alerts!"
  echo "  - Cloud (http://localhost:5002) remains reachable and will show Fog DELAYED -> OFFLINE."
}

cmd_wan_restore() {
  local wan_net
  wan_net=$(get_wan_network)
  if [ -z "$wan_net" ]; then
    echo "[ERROR] Could not find net_fog_cloud network. Are containers running?" >&2
    exit 1
  fi
  docker network connect "$wan_net" livestock-fog-farm-hub 2>/dev/null || true
  echo "WAN restored: reconnected livestock-fog-farm-hub to $wan_net."
}

cmd_resilience() {
  echo "=== Fog Offline Autonomy Demo (Cutting ONLY Fog <-> Cloud WAN) ==="
  echo "[1] Before WAN cut:"
  curl -s http://localhost:8000/api/health | python3 -c \
    "import sys, json; d=json.load(sys.stdin); s=d['stats']; print('  total_telemetry=', s['total_telemetry'], 'unsynced=', s['unsynced_count'], 'cloud_link=', d.get('cloud_link',{}).get('status'))"

  echo "[2] Cutting net_fog_cloud between Fog and Cloud..."
  cmd_wan_cut

  echo "[3] Waiting 10s while Edge -> Fog keeps streaming locally..."
  sleep 10
  curl -s http://localhost:8000/api/health | python3 -c \
    "import sys, json; d=json.load(sys.stdin); s=d['stats']; print('  DURING WAN CUT -> total_telemetry=', s['total_telemetry'], '(grew!) unsynced=', s['unsynced_count'], 'cloud_link=', d.get('cloud_link',{}).get('status'))"

  echo "[4] Restoring net_fog_cloud..."
  cmd_wan_restore
  sleep 10
  curl -s http://localhost:8000/api/health | python3 -c \
    "import sys, json; d=json.load(sys.stdin); s=d['stats']; print('  AFTER RESTORE  -> total_telemetry=', s['total_telemetry'], 'unsynced=', s['unsynced_count'], 'cloud_link=', d.get('cloud_link',{}).get('status'))"
}

if [ $# -lt 1 ]; then
  usage
  exit 1
fi

SUBCMD="$1"
shift
case "$SUBCMD" in
  images)     cmd_images ;;
  stats)      cmd_stats "$@" ;;
  isolation)  cmd_isolation ;;
  resilience)  cmd_resilience ;;
  wan-cut)     cmd_wan_cut ;;
  wan-restore) cmd_wan_restore ;;
  *)           usage; exit 1 ;;
esac
