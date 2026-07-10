# GM Agent Intent Recognition POC

This is a FastAPI-based first implementation for IM group-chat intent
recognition.

It includes:

- rule-based prefiltering for noisy group messages
- an explicit Intent Skill prompt and strict JSON schema
- OpenAI Responses API integration, defaulting to `gpt-5.4-mini`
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
$env:OPENAI_API_KEY="your_api_key"
$env:GM_AGENT_MODEL="gpt-5.4-mini"
$env:GM_AGENT_AVAILABLE_MODELS="gpt-5.4-mini,gpt-5.4-mini-2026-03-17,gpt-5-nano,gpt-5-nano-2025-08-07,gpt-5.4,gpt-5.4-2026-03-05,gpt-5.4-nano,gpt-5.4-nano-2026-03-17,gpt-5.4-pro,gpt-5.4-pro-2026-03-05,gpt-5.5,gpt-5.5-2026-04-23,gpt-5.5-pro,gpt-5.5-pro-2026-04-23,gpt-5.6-luna,gpt-5.6-sol,gpt-5.6-terra,gpt-5.3-chat-latest,gpt-5.2,gpt-5.2-2025-12-11,gpt-5.2-chat-latest,gpt-5.2-pro,gpt-5.2-pro-2025-12-11,gpt-5.1,gpt-5.1-2025-11-13,gpt-5.1-chat-latest,gpt-5,gpt-5-2025-08-07,gpt-5-chat-latest,gpt-5-mini,gpt-5-mini-2025-08-07,gpt-5-pro,gpt-5-pro-2025-10-06,gpt-4.1,gpt-4.1-2025-04-14,gpt-4.1-mini,gpt-4.1-mini-2025-04-14,gpt-4.1-nano,gpt-4.1-nano-2025-04-14,gpt-4o,gpt-4o-2024-08-06,gpt-4o-2024-11-20,gpt-4o-mini,gpt-4o-mini-2024-07-18,o1,o1-2024-12-17,o1-pro,o1-pro-2025-03-19,o3,o3-2025-04-16,o3-mini,o3-mini-2025-01-31,o4-mini,o4-mini-2025-04-16"
$env:GM_AGENT_REASONING_EFFORT="low"
```

If `OPENAI_API_KEY` is not set, the service automatically uses a local mock skill
so the dashboard can still be tested.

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
- `意图轨迹`: pending tracks can be manually confirmed into formal task state or
  rejected without writing to task state.
- `LLM 调用统计`: shows each model call, latency, token usage, merge mode, and
  the structured intent result returned by the model.
- In golden mode, `测评对比` shows expected track assignment, checkpoint state,
  formal-task merge timing, GM action, and Agent action beside the actual result.
  Green/red status compares deterministic checkpoint facts; title linkage remains
  visible for human review.

The checked OpenAI account returned 123 model IDs from `GET /v1/models`. The UI
dropdown intentionally filters this to text/reasoning models suitable for this
Responses API + strict JSON Schema workflow.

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

Returns the current runtime model, configured model options, and whether the
OpenAI API key is configured.

`POST /api/models`

```json
{
  "model": "gpt-5.4-mini"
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

The LLM does not directly write final task state. It emits task events,
collaboration intents, and a state delta. The merger decides whether the event is
committed, held as a candidate, or ignored.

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

- `confidence >= 0.8`: eligible for commit
- `0.5 <= confidence < 0.8`: candidate pool
- sensitive fields such as owner, deadline, scope, cancellation, and approval
  require confirmation unless the model provides strong explicit evidence
