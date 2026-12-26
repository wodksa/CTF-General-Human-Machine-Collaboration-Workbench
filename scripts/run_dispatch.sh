#!/usr/bin/env bash
set -euo pipefail
MODE="${1:-fast}"
case "$MODE" in
  fast|heavy)
    CFG="/opt/cairn-ciscn/configs/dispatch.${MODE}.yaml"
    ;;
  *)
    CFG="$MODE"
    ;;
esac
mkdir -p /opt/cairn-ciscn/logs /opt/cairn-ciscn/uploads
export CAIRN_UPLOADS_DIR=/opt/cairn-ciscn/uploads
export CAIRN_CISCN_ROOT=/opt/cairn-ciscn
LOG="/opt/cairn-ciscn/logs/dispatcher.log"
echo "[*] Starting Cairn dispatcher (${CFG}), logging to ${LOG}"
exec /opt/cairn-ciscn/Cairn/cairn/.venv/bin/cairn dispatch --config "$CFG" 2>&1 | tee -a "$LOG"
