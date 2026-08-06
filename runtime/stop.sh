#!/bin/sh
set -eu
PID_FILE="${APP_PID_FILE:-/var/run/gmagent.pid}"
if [ ! -f "$PID_FILE" ]; then
  exit 0
fi
pid=$(cat "$PID_FILE")
kill -TERM "$pid" 2>/dev/null || true
for _ in 1 2 3 4 5 6 7 8 9 10; do
  kill -0 "$pid" 2>/dev/null || break
  sleep 1
done
kill -KILL "$pid" 2>/dev/null || true
rm -f "$PID_FILE"
