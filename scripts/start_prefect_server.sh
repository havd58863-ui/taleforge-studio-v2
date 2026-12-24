#!/usr/bin/env bash
# Start the local Prefect UI/API against TaleForge's persistent home.
# Usage: bash scripts/start_prefect_server.sh [start|status|stop]
set -euo pipefail
MODE="${1:-start}"
ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
PERSIST="${TALEFORGE_HOME:-/content/drive/MyDrive/TaleForge_Books}"
VENV="${TALEFORGE_VENV:-/content/taleforge-venv}"
PREFECT_HOME="${PREFECT_HOME:-$PERSIST/prefect}"
PREFECT_HOST="${PREFECT_HOST:-127.0.0.1}"
PREFECT_PORT="${PREFECT_PORT:-4200}"
PID_FILE="$PREFECT_HOME/server.pid"
LOG_FILE="$PREFECT_HOME/server.log"
PREFECT_BIN="$VENV/bin/prefect"

mkdir -p "$PREFECT_HOME"
export PREFECT_HOME
export PREFECT_API_URL="${PREFECT_API_URL:-http://${PREFECT_HOST}:${PREFECT_PORT}/api}"

is_running() {
  [ -f "$PID_FILE" ] && kill -0 "$(cat "$PID_FILE")" 2>/dev/null
}

case "$MODE" in
  status)
    if is_running; then
      echo "Prefect server process is running (pid $(cat "$PID_FILE"))."
    else
      echo "Prefect server process is not running."
    fi
    if command -v curl >/dev/null 2>&1; then
      curl -fsS "http://${PREFECT_HOST}:${PREFECT_PORT}/api/health" >/dev/null \
        && echo "Prefect API health: OK" || echo "Prefect API health: not ready"
    fi
    ;;
  stop)
    if is_running; then
      kill "$(cat "$PID_FILE")" || true
      rm -f "$PID_FILE"
      echo "Stop signal sent to Prefect server."
    else
      rm -f "$PID_FILE"
      echo "Prefect server is not running."
    fi
    ;;
  start)
    if [ ! -x "$PREFECT_BIN" ]; then
      echo "Prefect CLI missing at $PREFECT_BIN. Run colab_bootstrap.sh setup first." >&2
      exit 2
    fi
    if is_running && curl -fsS "http://${PREFECT_HOST}:${PREFECT_PORT}/api/health" >/dev/null 2>&1; then
      echo "Prefect server already running: http://${PREFECT_HOST}:${PREFECT_PORT}"
      exit 0
    fi
    rm -f "$PID_FILE"
    nohup "$PREFECT_BIN" server start --host "$PREFECT_HOST" --port "$PREFECT_PORT" \
      >"$LOG_FILE" 2>&1 &
    echo "$!" > "$PID_FILE"
    for attempt in $(seq 1 40); do
      if curl -fsS "http://${PREFECT_HOST}:${PREFECT_PORT}/api/health" >/dev/null 2>&1; then
        echo "Prefect server ready: http://${PREFECT_HOST}:${PREFECT_PORT}"
        echo "API: $PREFECT_API_URL"
        echo "Persistent data: $PREFECT_HOME"
        exit 0
      fi
      sleep 1
    done
    echo "Prefect server did not become healthy. Inspect $LOG_FILE" >&2
    tail -n 60 "$LOG_FILE" >&2 || true
    exit 1
    ;;
  *)
    echo "usage: $0 [start|status|stop]" >&2
    exit 2
    ;;
esac
