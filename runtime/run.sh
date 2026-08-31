#!/bin/sh
set -eu
BIN_DIR=$(CDPATH= cd -- "$(dirname "$0")" && pwd)
APP_DIR="${GM_AGENT_APP_DIR:-/opt/ai/gmagent/app}"
export APP_PID_FILE="${APP_PID_FILE:-/var/run/gmagent.pid}"
RESTART_DELAY="${APP_RESTART_DELAY_SECONDS:-5}"
child=""
scenario_child=""
dispatcher_child=""
relay_child=""

term_handler() {
  if [ -n "$child" ]; then
    kill -TERM "$child" 2>/dev/null || true
    wait "$child" 2>/dev/null || true
  fi
  [ -z "$scenario_child" ] || kill -TERM "$scenario_child" 2>/dev/null || true
  [ -z "$dispatcher_child" ] || kill -TERM "$dispatcher_child" 2>/dev/null || true
  [ -z "$relay_child" ] || kill -TERM "$relay_child" 2>/dev/null || true
  rm -f "$APP_PID_FILE"
  exit 0
}
trap term_handler TERM INT HUP

while true; do
  rm -f "$APP_PID_FILE"
  if [ "${GM_SPECIAL_SCENARIO_SERVICES_ENABLED:-true}" = "true" ]; then
    python "$APP_DIR/scripts/run_scenario_service.py" --host 0.0.0.0 --port "${GM_SCENARIO_PORT:-3050}" &
    scenario_child=$!
    python "$APP_DIR/scripts/run_task_dispatcher.py" --host 0.0.0.0 --port "${GM_TASK_DISPATCHER_PORT:-3051}" &
    dispatcher_child=$!
    if [ -n "${GM_IM_RELAY_WEBHOOK_URL:-}" ]; then
      python "$APP_DIR/scripts/run_outbox_relay.py" &
      relay_child=$!
    fi
  fi
  APP_FOREGROUND=1 "$BIN_DIR/start.sh" &
  child=$!
  status=0
  wait "$child" || status=$?
  [ -z "$scenario_child" ] || kill -TERM "$scenario_child" 2>/dev/null || true
  [ -z "$dispatcher_child" ] || kill -TERM "$dispatcher_child" 2>/dev/null || true
  [ -z "$relay_child" ] || kill -TERM "$relay_child" 2>/dev/null || true
  scenario_child=""
  dispatcher_child=""
  relay_child=""
  child=""
  rm -f "$APP_PID_FILE"
  echo "[run] gmagent exited status=$status; retrying in ${RESTART_DELAY}s" >&2
  sleep "$RESTART_DELAY" &
  wait $! || true
done
