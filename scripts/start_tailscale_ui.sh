#!/usr/bin/env bash
# Start the private TaleForge Studio UI behind Tailscale.
#
# Local / VPS:
#   ./scripts/start_tailscale_ui.sh
#
# Google Colab free tier (no TUN device):
#   TAILSCALE_USERSPACE=1 TAILSCALE_AUTH_KEY=tskey-... ./scripts/start_tailscale_ui.sh
#
# The Flask server binds to 127.0.0.1 by default. Tailscale Serve exposes it only
# to devices in your tailnet; do not use Funnel for this private dashboard.
set -euo pipefail

PORT="${PORT:-5000}"
HOST="${HOST:-127.0.0.1}"
APP_ENV="${APP_ENV:-development}"
export APP_ENV
# TAILSCALE_DIRECT=1 binds port 5000 on the tailnet interface too, so
# http://100.x.y.z:5000 works without the Serve proxy. Tailscale already
# encrypts that traffic.
if [ "${TAILSCALE_DIRECT:-0}" = "1" ] && [ "$HOST" = "127.0.0.1" ]; then
  HOST="0.0.0.0"
fi
ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT"
mkdir -p output

PIN_VALUE="${TALEFORGE_ACCESS_PIN:-}"
SECRET_KEY_VALUE="${SECRET_KEY:-}"
if [ "$APP_ENV" = "production" ] || [ "$APP_ENV" = "prod" ]; then
  if [ "${#PIN_VALUE}" -lt 8 ]; then
    echo "Production requires TALEFORGE_ACCESS_PIN with at least 8 characters." >&2
    exit 1
  fi
  if [ "${#SECRET_KEY_VALUE}" -lt 32 ] || [ "$SECRET_KEY_VALUE" = "dev-secret-key" ]; then
    echo "Production requires a non-default SECRET_KEY with at least 32 characters." >&2
    exit 1
  fi
elif [ -z "$PIN_VALUE" ]; then
  echo "WARNING: TALEFORGE_ACCESS_PIN is empty. Set it before exposing the dashboard." >&2
fi

if ! command -v tailscale >/dev/null 2>&1; then
  echo "Tailscale is not installed. Install it from https://tailscale.com/download" >&2
  echo "On Colab: curl -fsSL https://tailscale.com/install.sh | sh" >&2
  exit 1
fi

SUDO=""
if [ "$(id -u)" -ne 0 ]; then
  SUDO="sudo"
fi

# Colab has no /dev/net/tun. Tailscale userspace networking is the supported path.
USERSPACE="${TAILSCALE_USERSPACE:-0}"
if [ -n "${COLAB_GPU:-}" ] || [ -n "${COLAB_RELEASE_TAG:-}" ]; then
  USERSPACE=1
fi

if [ "$USERSPACE" = "1" ]; then
  if ! pgrep -x tailscaled >/dev/null 2>&1; then
    echo "Starting tailscaled in userspace mode (no TUN required)…"
    $SUDO tailscaled \
      --tun=userspace-networking \
      --socks5-server=localhost:1055 \
      --outbound-http-proxy-listen=localhost:1055 \
      > output/tailscaled.log 2>&1 &
    sleep 3
  fi
  if [ -n "${TAILSCALE_AUTH_KEY:-}" ]; then
    $SUDO tailscale up --authkey "$TAILSCALE_AUTH_KEY" --hostname "${TAILSCALE_HOSTNAME:-taleforge-studio}" --accept-dns=false
  else
    $SUDO tailscale up --hostname "${TAILSCALE_HOSTNAME:-taleforge-studio}" --accept-dns=false
  fi
else
  if [ -n "${TAILSCALE_AUTH_KEY:-}" ]; then
    $SUDO tailscale up --authkey "$TAILSCALE_AUTH_KEY" --hostname "${TAILSCALE_HOSTNAME:-taleforge-studio}"
  else
    $SUDO tailscale up --hostname "${TAILSCALE_HOSTNAME:-taleforge-studio}"
  fi
fi

echo "Starting TaleForge on ${HOST}:${PORT} (APP_ENV=${APP_ENV})…"
if [ "$APP_ENV" = "production" ] || [ "$APP_ENV" = "prod" ]; then
  if ! command -v gunicorn >/dev/null 2>&1; then
    echo "Gunicorn is required for production. Install requirements-lite.txt first." >&2
    exit 1
  fi
  APP_ENV=production HOST="$HOST" PORT="$PORT" \
    gunicorn --bind "$HOST:$PORT" --workers 1 --threads 8 --timeout 0 \
      --access-logfile - --error-logfile - wsgi:app > output/tailscale_ui.log 2>&1 &
else
  HOST="$HOST" PORT="$PORT" python run_server.py > output/tailscale_ui.log 2>&1 &
fi
echo $! > output/tailscale_ui.pid
sleep 2

if command -v curl >/dev/null 2>&1; then
  if curl -fsS "http://127.0.0.1:${PORT}/api/health" >/dev/null; then
    echo "Flask health: ok"
  else
    echo "WARNING: Flask health is not ready yet; the watchdog will retry." >&2
  fi
fi

echo "Publishing via Tailscale Serve (private tailnet only)…"
if ! $SUDO tailscale serve --bg "$PORT"; then
  echo "WARNING: tailscale serve failed; the watchdog will retry." >&2
fi

if [ "${WATCHDOG:-1}" = "1" ]; then
  if [ -f output/tailscale_watchdog.pid ]; then
    old_watchdog="$(cat output/tailscale_watchdog.pid 2>/dev/null || true)"
    if [ -n "$old_watchdog" ] && kill -0 "$old_watchdog" 2>/dev/null; then
      kill "$old_watchdog" 2>/dev/null || true
    fi
  fi
  nohup env \
    HOST="$HOST" PORT="$PORT" APP_ENV="$APP_ENV" \
    TAILSCALE_USERSPACE="$USERSPACE" \
    TAILSCALE_AUTH_KEY="${TAILSCALE_AUTH_KEY:-}" \
    TAILSCALE_HOSTNAME="${TAILSCALE_HOSTNAME:-taleforge-studio}" \
    WATCHDOG_INTERVAL="${WATCHDOG_INTERVAL:-15}" \
    bash "$ROOT/scripts/tailscale_watchdog.sh" \
    > output/tailscale_watchdog.log 2>&1 &
  echo $! > output/tailscale_watchdog.pid
  echo "Watchdog:     running (pid $(cat output/tailscale_watchdog.pid))"
fi

echo
echo "Open the Tailscale hostname shown by: tailscale status"
echo "Local health: http://127.0.0.1:${PORT}/api/health"
echo "Dashboard:    https://<your-tailnet-host>/dashboard"
if [ "${TAILSCALE_DIRECT:-0}" = "1" ]; then
  echo "Direct tailnet: http://<your-tailnet-ip>:${PORT}/dashboard"
fi
