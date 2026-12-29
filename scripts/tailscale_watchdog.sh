#!/usr/bin/env bash
# Keep tailscaled, tailscale serve and the threaded Flask server alive.
#
# Started automatically by scripts/start_tailscale_ui.sh (WATCHDOG=1 by default).
# Stop it with: kill "$(cat output/tailscale_watchdog.pid)"
set -u

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT"
mkdir -p output

PORT="${PORT:-5000}"
HOST="${HOST:-127.0.0.1}"
APP_ENV="${APP_ENV:-development}"
INTERVAL="${WATCHDOG_INTERVAL:-15}"
USERSPACE="${TAILSCALE_USERSPACE:-0}"
if [ -n "${COLAB_GPU:-}" ] || [ -n "${COLAB_RELEASE_TAG:-}" ]; then
  USERSPACE=1
fi
SUDO=""
if [ "$(id -u)" -ne 0 ]; then
  SUDO="sudo"
fi

log() { printf '[%s] %s\n' "$(date -u +%H:%M:%S)" "$*"; }

start_tailscaled() {
  if pgrep -x tailscaled >/dev/null 2>&1; then
    return 0
  fi
  log "tailscaled is down; restarting"
  if [ "$USERSPACE" = "1" ]; then
    $SUDO tailscaled \
      --tun=userspace-networking \
      --socks5-server=localhost:1055 \
      --outbound-http-proxy-listen=localhost:1055 \
      >> output/tailscaled.log 2>&1 &
  else
    $SUDO tailscaled >> output/tailscaled.log 2>&1 &
  fi
  sleep 3
}

start_tailscale() {
  if tailscale status >/dev/null 2>&1; then
    return 0
  fi
  log "tailscale is not connected; re-authenticating"
  if [ -n "${TAILSCALE_AUTH_KEY:-}" ]; then
    $SUDO tailscale up --authkey "$TAILSCALE_AUTH_KEY" \
      --hostname "${TAILSCALE_HOSTNAME:-taleforge-studio}" --accept-dns=false
  else
    $SUDO tailscale up --hostname "${TAILSCALE_HOSTNAME:-taleforge-studio}" --accept-dns=false
  fi
}

start_flask() {
  if curl -fsS "http://127.0.0.1:${PORT}/api/health" >/dev/null 2>&1; then
    return 0
  fi
  log "Studio health failed; restarting (APP_ENV=$APP_ENV)"
  if [ -f output/tailscale_ui.pid ]; then
    old_pid="$(cat output/tailscale_ui.pid 2>/dev/null || true)"
    if [ -n "$old_pid" ] && kill -0 "$old_pid" 2>/dev/null; then
      kill "$old_pid" 2>/dev/null || true
      sleep 1
    fi
  fi
  if [ "$APP_ENV" = "production" ] || [ "$APP_ENV" = "prod" ]; then
    if ! command -v gunicorn >/dev/null 2>&1; then
      log "Gunicorn missing; cannot restart production Studio"
      return 1
    fi
    APP_ENV=production HOST="$HOST" PORT="$PORT" nohup \
      gunicorn --bind "$HOST:$PORT" --workers 1 --threads 8 --timeout 0 \
        --access-logfile - --error-logfile - wsgi:app \
        >> output/tailscale_ui.log 2>&1 &
  else
    HOST="$HOST" PORT="$PORT" nohup python run_server.py >> output/tailscale_ui.log 2>&1 &
  fi
  echo $! > output/tailscale_ui.pid
  sleep 2
}

start_serve() {
  $SUDO tailscale serve --bg "$PORT" >/dev/null 2>&1 || true
}

log "watchdog started (host=$HOST port=$PORT interval=${INTERVAL}s)"
while true; do
  start_tailscaled
  start_tailscale
  start_flask
  start_serve
  sleep "$INTERVAL"
done
