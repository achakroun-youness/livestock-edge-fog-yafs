#!/usr/bin/env bash
set -euo pipefail

mosquitto -c /etc/mosquitto/mosquitto.conf &
MOSQUITTO_PID=$!

python -u fog.py &
FOG_PID=$!

cleanup() {
  kill -TERM "$FOG_PID" "$MOSQUITTO_PID" 2>/dev/null || true
  wait "$FOG_PID" "$MOSQUITTO_PID" 2>/dev/null || true
}

trap cleanup SIGTERM SIGINT

wait "$FOG_PID"
EXIT_CODE=$?
kill -TERM "$MOSQUITTO_PID" 2>/dev/null || true
wait "$MOSQUITTO_PID" 2>/dev/null || true
exit "$EXIT_CODE"
