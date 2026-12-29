#!/usr/bin/env bash
set -euo pipefail

DISPLAY_NUM="${SHARED_BROWSER_DISPLAY:-:99}"
VNC_PORT="${SHARED_BROWSER_VNC_PORT:-5900}"
NOVNC_PORT="${SHARED_BROWSER_NOVNC_PORT:-6080}"
CDP_PORT="${SHARED_BROWSER_CDP_PORT:-9222}"
PROFILE_DIR="${SHARED_BROWSER_PROFILE:-/opt/cairn-ciscn/browser-profile}"
START_URL="${SHARED_BROWSER_START_URL:-about:blank}"

mkdir -p "$PROFILE_DIR"
rm -f "/tmp/.X${DISPLAY_NUM#:}-lock" "/tmp/.X11-unix/X${DISPLAY_NUM#:}" 2>/dev/null || true

cleanup() {
  jobs -p | xargs -r kill 2>/dev/null || true
}
trap cleanup EXIT INT TERM

Xvfb "$DISPLAY_NUM" -screen 0 1366x860x24 -ac +extension GLX +render -noreset &
XVFB_PID=$!
sleep 1

export DISPLAY="$DISPLAY_NUM"

if command -v openbox >/dev/null 2>&1; then
  openbox >/dev/null 2>&1 &
  sleep 0.5
fi

CHROME_BIN="$(command -v chromium || command -v chromium-browser || command -v google-chrome)"
"$CHROME_BIN" \
  --no-sandbox \
  --disable-dev-shm-usage \
  --disable-gpu \
  --no-first-run \
  --no-default-browser-check \
  --window-position=0,0 \
  --window-size=1366,860 \
  --remote-debugging-port="$CDP_PORT" \
  --remote-debugging-address=127.0.0.1 \
  --user-data-dir="$PROFILE_DIR" \
  "$START_URL" >/opt/cairn-ciscn/logs/shared_browser_chrome.log 2>&1 &
CHROME_PID=$!
sleep 1

x11vnc \
  -display "$DISPLAY_NUM" \
  -rfbport "$VNC_PORT" \
  -localhost \
  -nopw \
  -forever \
  -shared \
  -xkb \
  -noxdamage >/opt/cairn-ciscn/logs/shared_browser_vnc.log 2>&1 &
VNC_PID=$!
sleep 0.5

NOVNC_WEB="/usr/share/novnc"
websockify --web="$NOVNC_WEB" "0.0.0.0:${NOVNC_PORT}" "127.0.0.1:${VNC_PORT}" >/opt/cairn-ciscn/logs/shared_browser_novnc.log 2>&1 &
WS_PID=$!

echo "[shared-browser] Ready: noVNC=0.0.0.0:${NOVNC_PORT} CDP=127.0.0.1:${CDP_PORT} Display=${DISPLAY_NUM}"
wait -n "$XVFB_PID" "$CHROME_PID" "$VNC_PID" "$WS_PID"
