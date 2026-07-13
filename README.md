# GM Agent Intent Recognition POC

This is a FastAPI-based first implementation for IM group-chat intent
recognition.

It includes:

- rule-based prefiltering for noisy group messages
- an explicit Intent Skill prompt and strict JSON schema
- OpenAI Responses API plus DeepSeek official, Alibaba Cloud Bailian, and Huawei
  Cloud ModelArts adapters, defaulting to official `deepseek-v4-pro`
- structured output normalization
- task-state merging with candidate/commit separation
- a static web dashboard for tasks, candidates, and GM Agent decisions

## Run

```powershell
.\.venv\Scripts\python.exe -m uvicorn server:app --host 127.0.0.1 --port 3030
```

Or:

```powershell
.\.venv\Scripts\python.exe run.py
```

If you need to rebuild the environment:

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
```

To use the real model:

```powershell
$env:DASHSCOPE_API_KEY="your_bailian_api_key"
$env:BAILIAN_BASE_URL="https://dashscope.aliyuncs.com/compatible-mode/v1"
$env:MODELARTS_API_KEY="your_modelarts_api_key"
$env:MODELARTS_BASE_URL="https://api.modelarts-maas.com/v2"
$env:MODELARTS_API_MODE="openai-completions"
$env:DEEPSEEK_API_KEY="your_deepseek_api_key"
$env:DEEPSEEK_BASE_URL="https://api.deepseek.com"
$env:DEEPSEEK_STRUCTURED_OUTPUT_RETRIES="1"
$env:GM_AGENT_MODEL="deepseek:deepseek-v4-pro"
# Optional when switching back to an OpenAI model in the Web UI:
$env:OPENAI_API_KEY="your_openai_api_key"
$env:GM_AGENT_AVAILABLE_MODELS="gpt-5.4-mini,gpt-5.4-mini-2026-03-17,gpt-5-nano,gpt-5-nano-2025-08-07,gpt-5.4,gpt-5.4-2026-03-05,gpt-5.4-nano,gpt-5.4-nano-2026-03-17,gpt-5.4-pro,gpt-5.4-pro-2026-03-05,gpt-5.5,gpt-5.5-2026-04-23,gpt-5.5-pro,gpt-5.5-pro-2026-04-23,gpt-5.6-luna,gpt-5.6-sol,gpt-5.6-terra,gpt-5.3-chat-latest,gpt-5.2,gpt-5.2-2025-12-11,gpt-5.2-chat-latest,gpt-5.2-pro,gpt-5.2-pro-2025-12-11,gpt-5.1,gpt-5.1-2025-11-13,gpt-5.1-chat-latest,gpt-5,gpt-5-2025-08-07,gpt-5-chat-latest,gpt-5-mini,gpt-5-mini-2025-08-07,gpt-5-pro,gpt-5-pro-2025-10-06,gpt-4.1,gpt-4.1-2025-04-14,gpt-4.1-mini,gpt-4.1-mini-2025-04-14,gpt-4.1-nano,gpt-4.1-nano-2025-04-14,gpt-4o,gpt-4o-2024-08-06,gpt-4o-2024-11-20,gpt-4o-mini,gpt-4o-mini-2024-07-18,o1,o1-2024-12-17,o1-pro,o1-pro-2025-03-19,o3,o3-2025-04-16,o3-mini,o3-mini-2025-01-31,o4-mini,o4-mini-2025-04-16"
$env:GM_AGENT_REASONING_EFFORT="low"
$env:GM_AGENT_TASK_FORMATION_POLICY="auto_authorized"
```

If the API key for the selected provider is not set, the service automatically
uses a local mock skill so the dashboard can still be tested.

Open:

```text
http://localhost:3030
```

## Web UI Testing

- The preset dropdown loads scenario files from `presets/*.json`.
- The `普通预设 / 测评集` switch selects either the existing demos or the 12 held-out
  golden cases in `golden_test/{easy,medium,hard,extreme}`.
- Loading a golden case clears runtime state and applies its group-member roles,
  including its decision-authority labels.
- `加载预设`: loads the selected multi-person conversation without sending it.
- `上一句` / `下一句`: moves through preset messages and fills the author/text
  inputs.
- `发送并识别`: sends the current input to `/api/messages`; if a preset queue is
  active, the next preset message is loaded automatically after the request
  succeeds.
- `模型`: switches the runtime model for subsequent real LLM calls without
  restarting the backend.
- `意图轨迹`: shows task-formation and execution-readiness scores. Mature tracks
  can be manually confirmed, while authorized explicit confirmations can be
  promoted automatically when the configured formation policy allows it.
- `LLM 调用统计`: shows each model call, latency, token usage, merge mode, and
  the structured intent result returned by the model.
- In golden mode, `测评对比` shows expected track assignment, checkpoint state,
  formal-task merge timing, GM action, and Agent action beside the actual result.
  The outcome-first scoreboard weights final task correctness at 50%, applies
  hard trajectory constraints, accepts semantically equivalent actions inside
  collaboration windows, and keeps per-message labels as 10% diagnostics.

The checked OpenAI account returned 123 model IDs from `GET /v1/models`. The UI
dropdown intentionally filters this to text/reasoning models suitable for this
Responses API + strict JSON Schema workflow.

The configured Bailian account returned 60 base deployable models. The UI shows
10 recent text-generation candidates from that catalog, but only enables models that
passed a real inference probe for the current key (`glm-5.1` and `glm-5.2`). GLM calls
use the OpenAI-compatible Chat Completions endpoint with thinking disabled so strict
structured output remains active.

The configured ModelArts key returned 15 model IDs from `GET /v2/models`; 12
passed a real inference probe. The UI shows 10 recent, verified models and uses
provider-qualified selection IDs internally because several IDs also exist in
Bailian. ModelArts calls use `POST /v2/chat/completions`; DeepSeek/GLM thinking
is disabled for this low-latency structured extraction workflow.

The configured official DeepSeek key currently returns 2 model IDs from
`GET /models`: `deepseek-v4-pro` and `deepseek-v4-flash`. Both are shown under
the `DeepSeek 官方` provider group. Intent extraction uses the official Beta
strict function-calling endpoint in non-thinking mode and reuses the common
Chat Completions parser and token accounting. Malformed structured output is
retried once by default; usage from every provider attempt is retained.

## API

`POST /api/messages`

```json
{
  "author": "Alice",
  "text": "@Bob 本周五前把发布方案初稿整理出来，我来 review",
  "groupId": "demo"
}
```

Send JSON as UTF-8, especially for Chinese group-chat messages. For PowerShell
tests, prefer `application/json; charset=utf-8` and UTF-8 encoded request bytes.

`GET /api/state`

Returns messages, tasks, unresolved candidates, and GM Agent decisions.

`GET /api/presets?source=regular|golden`

Lists normal demo presets or golden evaluation cases. Golden entries include
their difficulty and expected intent-track count.

`GET /api/preset-messages?presetId=<id>&source=golden`

Returns the conversation plus its read-only evaluation contract: message labels,
checkpoints, expected tasks, Agent actions, and group-member roles.

`GET /api/models`

Returns the current runtime model/provider, provider-grouped model options, and
the OpenAI/Bailian/ModelArts API-key and catalog status.

`GET /api/evaluation?presetId=<golden_case_id>`

Scores the current in-memory run against the selected golden case. It returns a
provisional or final 0-100 score, four weighted sections, opportunity-window
status, hard violations, turn diagnostics, and separate latency/token metrics.

`POST /api/evaluation/batch`

Starts a durable, sequential golden-set evaluation job with an isolated engine
for every case. The runner automatically applies scripted golden human actions,
persists progress under `evaluation_runs/<job_id>/`, and aggregates score,
difficulty, capability, latency, token, retry, failure, and Mock-fallback metrics.

```json
{
  "model": "gpt-5.4-mini",
  "difficulties": ["easy", "medium", "hard", "extreme"],
  "repeats": 1
}
```

`GET /api/evaluation/batch` lists current and historical jobs.
`GET /api/evaluation/batch/<job_id>` returns live progress and the complete
summary. `POST /api/evaluation/batch/<job_id>/cancel` requests cancellation
after the current model call completes. The Web UI exposes the same workflow in
the `批量黄金测评` panel.

`POST /api/models`

```json
{
  "model": "modelarts:deepseek-v4-pro"
}
```

Updates the runtime model used for future LLM calls. It does not rewrite `.env`
or change historical call records.

`POST /api/candidates/{candidate_id}/confirm`

Confirms a pending intent track and merges it into formal task state.

`POST /api/candidates/{candidate_id}/reject`

Rejects a pending intent track and marks it as ignored.

`POST /api/demo`

Loads a short group-chat demo. By default this uses the same runtime mode as the
server. Pass `{ "forceMock": true }` to avoid model calls.

## Implementation Notes

The LLM does not directly write final task state. Schema V2 emits independently
actionable task events and collaboration intents. Every task event owns its
`operation`, `affected_fields`, `link_type/link_id`, structured
`task_description`, evidence, and `reason_codes`. The merger decides per event
whether it is committed, held as a candidate, or ignored; mixed events in one
message no longer share a global commit policy.

The v2 intent prompt treats prefilter signals as hints rather than evidence,
allows an empty event list when the current message has no reliable state delta,
requires exact `link_id` values for existing-track updates, and applies member
decision authority before allowing sensitive commits. New and candidate events
remain non-committing model outputs, while the deterministic formation policy can
promote a uniquely linked, conflict-free track after an authorized explicit
confirmation. The
dynamic user payload does not repeat the JSON Schema; strict Structured Outputs
still enforce the contract at the Responses API boundary.

Task formation and Agent execution are separate gates. `formation_score` decides
whether an intent is mature enough to become a formal task; `readiness_score`
decides whether the resulting task is runnable. `GM_AGENT_TASK_FORMATION_POLICY`
supports `manual`, `assisted`, and `auto_authorized`. Agent dispatch remains
independent and still requires an explicit dispatch instruction or human approval.

`task_description` separates `objective`, `deliverable`, `scope`, `inputs`,
`execution_steps`, `acceptance_criteria`, `constraints`, `dependencies`, and
`risks`. A server-derived compatibility `state_delta` remains available inside
Python, but it is excluded from the model-authored JSON and never drives merging.
Pending candidates are sent to the model once in a compact projection: empty
description fields, duplicate flattened fields, mutation audit metadata, and the
old `task_state_summary.pending_candidates` copy are omitted. Agent task cards
are generated from the accumulated linked candidate rather than only the final
incremental message.

For list-like task fields (`constraints`, `dependencies`, and `risks`), every
event also carries fact mutations. Each fact has a stable semantic key and an
independent lifecycle (`active`, `pending`, `superseded`, or `withdrawn`). The
task description is rebuilt only from active facts, while superseded and
withdrawn values remain in `field_items` for audit and appear under the Web UI's
`历史口径` section. Explicit `supersede` and `remove` mutations therefore resolve
the current task without erasing the earlier discussion or its evidence.

If multiple active facts still compete for the same semantic key, the task is
marked with `has_unresolved_conflicts`, cannot become runnable, and exposes the
conflicting values for GM clarification.

Default thresholds:

- `confidence >= 0.8`: eligible for commit only when `link_type=task` and the
  event operation is `commit_update`
- `0.5 <= confidence < 0.8`: candidate pool
- sensitive fields such as owner, deadline, scope, cancellation, and approval
  require confirmation unless the model provides strong explicit evidence
