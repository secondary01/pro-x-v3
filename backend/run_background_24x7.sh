#!/usr/bin/env sh
# PRO X 24/7 Background Daemon Launcher (Termux / Linux / VPS)
# Keeps the server, Firebase poller, Dual-SIM Auto-Ping & Telegram Bot running even after closing the browser or locking the phone.
set -eu

SCRIPT_DIR=$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)
cd "$SCRIPT_DIR"

if command -v termux-wake-lock >/dev/null 2>&1; then
  termux-wake-lock || true
  echo "[PRO X] Termux wake-lock acquired (CPU stays awake when screen is off)."
fi

if command -v python3 >/dev/null 2>&1; then
  PY="python3"
else
  PY="python"
fi

PORT="${PORT:-8000}"
HOST="${HOST:-0.0.0.0}"

nohup sh -c "while true; do "$PY" -m uvicorn app:app --host "$HOST" --port "$PORT" --workers 1; sleep 3; done" > prox_daemon.log 2>&1 &
DAEMON_PID=$!
echo "$DAEMON_PID" > prox_daemon.pid
echo "[PRO X] 24/7 Background Server started (PID: $DAEMON_PID) on http://127.0.0.1:$PORT"
echo "[PRO X] Logs: $SCRIPT_DIR/prox_daemon.log | Stop with: kill \$(cat prox_daemon.pid)"
