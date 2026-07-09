# GM Agent Intent Recognition POC

This is a FastAPI-based first implementation for IM group-chat intent
recognition.

It includes:

- rule-based prefiltering for noisy group messages
- an explicit Intent Skill prompt and strict JSON schema
- OpenAI Responses API integration for `gpt-5.4-mini`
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
- `加载预设`: loads the selected multi-person conversation without sending it.
- `上一句` / `下一句`: moves through preset messages and fills the author/text
  inputs.
- `发送并识别`: sends the current input to `/api/messages`; if a preset queue is
  active, the next preset message is loaded automatically after the request
  succeeds.
- `LLM 调用统计`: shows each model call, latency, token usage, merge mode, and
  the structured intent result returned by the model.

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

`POST /api/demo`

Loads a short group-chat demo. By default this uses the same runtime mode as the
server. Pass `{ "forceMock": true }` to avoid model calls.

## Implementation Notes

The LLM does not directly write final task state. It emits task events,
collaboration intents, and a state delta. The merger decides whether the event is
committed, held as a candidate, or ignored.

Default thresholds:

- `confidence >= 0.8`: eligible for commit
- `0.5 <= confidence < 0.8`: candidate pool
- sensitive fields such as owner, deadline, scope, cancellation, and approval
  require confirmation unless the model provides strong explicit evidence
