#!/bin/sh
set -eu
BIN_DIR=$(CDPATH= cd -- "$(dirname "$0")" && pwd)
export APP_PID_FILE="${APP_PID_FILE:-/var/run/gmagent.pid}"
RESTART_DELAY="${APP_RESTART_DELAY_SECONDS:-5}"
child=""

term_handler() {
  if [ -n "$child" ]; then
    kill -TERM "$child" 2>/dev/null || true
    wait "$child" 2>/dev/null || true
  fi
  rm -f "$APP_PID_FILE"
  exit 0
}
trap term_handler TERM INT HUP

while true; do
  rm -f "$APP_PID_FILE"
  APP_FOREGROUND=1 "$BIN_DIR/start.sh" &
  child=$!
  status=0
  wait "$child" || status=$?
  child=""
  rm -f "$APP_PID_FILE"
  echo "[run] gmagent exited status=$status; retrying in ${RESTART_DELAY}s" >&2
  sleep "$RESTART_DELAY" &
  wait $! || true
done
