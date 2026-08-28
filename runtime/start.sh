#!/bin/sh
set -eu

PID_FILE="${APP_PID_FILE:-/var/run/gmagent.pid}"
LOG_FILE="${APP_LOG_FILE:-/var/log/gmagent/app.log}"
DECISION_LOG="${GM_AGENT_DECISION_LOG:-/var/log/gmagent/orchestration.jsonl}"
LLM_IO_LOG="${GM_AGENT_LLM_IO_LOG:-/var/log/gmagent/llm_io.jsonl}"
PORT="${GM_AGENT_PORT:-3030}"

mkdir -p "$(dirname "$PID_FILE")" "$(dirname "$LOG_FILE")" "$(dirname "$DECISION_LOG")" "$(dirname "$LLM_IO_LOG")"

# CCE may omit these; production defaults unless overridden.
export GM_AGENT_ENVIRONMENT="${GM_AGENT_ENVIRONMENT:-production}"
export GM_AGENT_MOCK_LLM="${GM_AGENT_MOCK_LLM:-0}"
export GM_AGENT_TASK_UPDATE_POLICY="${GM_AGENT_TASK_UPDATE_POLICY:-auto_authorized}"

if [ "$GM_AGENT_ENVIRONMENT" = "production" ] && [ -z "${GM_AGENT_ORCHESTRATION_TOKEN:-}" ]; then
  echo "[start] ERROR: GM_AGENT_ORCHESTRATION_TOKEN is required in production" >&2
  exit 1
fi

# PostgreSQL: ONLY SQL_SERVER + SQL_PASSWD. User/db are fixed (cellmem / gmagent).
if [ -z "${SQL_SERVER:-}" ] || [ -z "${SQL_PASSWD:-}" ]; then
  echo "[start] ERROR: SQL_SERVER and SQL_PASSWD are required" >&2
  exit 1
fi

export GM_AGENT_DECISION_LOG="$DECISION_LOG"
export GM_AGENT_LOG_PAYLOAD_MODE="${GM_AGENT_LOG_PAYLOAD_MODE:-metadata}"
export GM_AGENT_LLM_IO_LOG="$LLM_IO_LOG"
export GM_AGENT_LLM_IO_MODE="${GM_AGENT_LLM_IO_MODE:-metadata}"
export GM_AGENT_MODEL_FAILOVER_ENABLED="${GM_AGENT_MODEL_FAILOVER_ENABLED:-true}"
export GM_AGENT_INTENT_FALLBACK_MODELS="${GM_AGENT_INTENT_FALLBACK_MODELS:-}"
export GM_AGENT_MODEL_ATTEMPT_TIMEOUT_SECONDS="${GM_AGENT_MODEL_ATTEMPT_TIMEOUT_SECONDS:-30}"
export GM_AGENT_MODEL_TOTAL_TIMEOUT_SECONDS="${GM_AGENT_MODEL_TOTAL_TIMEOUT_SECONDS:-60}"
export GM_AGENT_MODEL_CIRCUIT_FAIL_THRESHOLD="${GM_AGENT_MODEL_CIRCUIT_FAIL_THRESHOLD:-3}"
export GM_AGENT_MODEL_CIRCUIT_COOLDOWN_SECONDS="${GM_AGENT_MODEL_CIRCUIT_COOLDOWN_SECONDS:-30}"
export GM_EXPLICIT_MENTION_MODEL_FAILURE_POLICY="${GM_EXPLICIT_MENTION_MODEL_FAILURE_POLICY:-execute_minimal}"

if [ -f "$PID_FILE" ] && kill -0 "$(cat "$PID_FILE")" 2>/dev/null; then
  echo "[start] already running pid=$(cat "$PID_FILE")"
  exit 0
fi

cd /app
echo "[start] PostgreSQL via SQL_SERVER (user=cellmem db=gmagent) host=${SQL_SERVER}"
if [ "${APP_FOREGROUND:-0}" = "1" ]; then
  echo $$ >"$PID_FILE"
  echo "[start] gmagent foreground pid=$$ port=$PORT app_log=$LOG_FILE decision_log=$DECISION_LOG llm_io_log=$LLM_IO_LOG payload_mode=$GM_AGENT_LOG_PAYLOAD_MODE llm_io_mode=$GM_AGENT_LLM_IO_MODE"
  exec python -m uvicorn server:app --host 0.0.0.0 --port "$PORT" >>"$LOG_FILE" 2>&1
fi

python -m uvicorn server:app --host 0.0.0.0 --port "$PORT" >>"$LOG_FILE" 2>&1 &
echo $! >"$PID_FILE"
echo "[start] gmagent pid=$(cat "$PID_FILE") port=$PORT app_log=$LOG_FILE decision_log=$DECISION_LOG llm_io_log=$LLM_IO_LOG payload_mode=$GM_AGENT_LOG_PAYLOAD_MODE llm_io_mode=$GM_AGENT_LLM_IO_MODE"
