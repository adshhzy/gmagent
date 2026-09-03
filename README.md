# GM Agent Intent Recognition POC

This is a FastAPI-based GM Agent service for IM group-chat understanding,
goal/intent state management, interaction planning, task decomposition, and
durable execution handoff.

It includes:

- rule-based prefiltering for noisy group messages
- an explicit Intent Skill prompt and strict JSON schema
- a V7.3 architecture candidate: one native Semantic Observer emits message
  acts, work identity, lifecycle signals, and evidence-grounded facts through
  named typed channels before Action Arbiter; reducers apply only explicit
  operations and finite validators execute the Arbiter proposal without
  reinterpreting chat text. V7.1 remains the behavioral rollback baseline
  until V7.3 exceeds its full behavior and contract-quality gates
- OpenAI Responses API plus DeepSeek official, Alibaba Cloud Bailian, Huawei
  Cloud ModelArts, and Volcengine Ark adapters, defaulting to official
  `deepseek-v4-flash`
- structured output normalization
- task-state merging with candidate/commit separation
- tenant/platform/group isolated runtimes with SQLite development storage or
  shared PostgreSQL cloud storage
- durable asynchronous IM inbox, independent workers, message versioning,
  same-group intent micro-batching, strict-serial validation fallback,
  edit/recall compensation, and stale LLM result protection
- state-aware routing for direct answers, lightweight single-Agent goals, and
  complex multi-turn/multi-Agent tasks, with deterministic fast paths where safe
- natural-language Agent team recommendation, revisioned feedback/selection,
  and approval-gated idempotent group provisioning with compensation
- local or S3-compatible durable task-graph artifacts
- leased outbound Relay and independent Task Execution Dispatcher services
- versioned IM, context/memory, collaboration outbox, planning, and execution APIs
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
$env:VOLCENGINE_ARK_API_KEY="your_volcengine_ark_api_key"
$env:VOLCENGINE_ARK_BASE_URL="https://ark.cn-beijing.volces.com/api/v3"
$env:DEEPSEEK_BASE_URL="https://api.deepseek.com"
$env:DEEPSEEK_STRUCTURED_OUTPUT_RETRIES="1"
$env:DEEPSEEK_TEMPERATURE="0"
$env:GM_AGENT_MODEL="deepseek:deepseek-v4-flash"
$env:GM_AGENT_INTENT_PIPELINE_VERSION="7"
$env:GM_AGENT_SEMANTIC_WIRE_VERSION="6.9"
$env:GM_AGENT_ACTION_WIRE_VERSION="6.9"
$env:GM_AGENT_MODEL_FAILOVER_ENABLED="true"
# Ordered, optional intent-only fallback chain. Every provider must return the
# same strict V2 execution decision; credentials stay in provider API-key vars.
$env:GM_AGENT_INTENT_FALLBACK_MODELS="modelarts:deepseek-v3.2"
$env:GM_AGENT_MODEL_ATTEMPT_TIMEOUT_SECONDS="30"
$env:GM_AGENT_MODEL_TOTAL_TIMEOUT_SECONDS="60"
$env:GM_AGENT_MODEL_CIRCUIT_FAIL_THRESHOLD="3"
$env:GM_AGENT_MODEL_CIRCUIT_COOLDOWN_SECONDS="30"
$env:GM_EXPLICIT_MENTION_MODEL_FAILURE_POLICY="execute_minimal"
# Optional when switching back to an OpenAI model in the Web UI:
$env:OPENAI_API_KEY="your_openai_api_key"
$env:GM_AGENT_AVAILABLE_MODELS="gpt-5.4-mini,gpt-5.4-mini-2026-03-17,gpt-5-nano,gpt-5-nano-2025-08-07,gpt-5.4,gpt-5.4-2026-03-05,gpt-5.4-nano,gpt-5.4-nano-2026-03-17,gpt-5.4-pro,gpt-5.4-pro-2026-03-05,gpt-5.5,gpt-5.5-2026-04-23,gpt-5.5-pro,gpt-5.5-pro-2026-04-23,gpt-5.6-luna,gpt-5.6-sol,gpt-5.6-terra,gpt-5.3-chat-latest,gpt-5.2,gpt-5.2-2025-12-11,gpt-5.2-chat-latest,gpt-5.2-pro,gpt-5.2-pro-2025-12-11,gpt-5.1,gpt-5.1-2025-11-13,gpt-5.1-chat-latest,gpt-5,gpt-5-2025-08-07,gpt-5-chat-latest,gpt-5-mini,gpt-5-mini-2025-08-07,gpt-5-pro,gpt-5-pro-2025-10-06,gpt-4.1,gpt-4.1-2025-04-14,gpt-4.1-mini,gpt-4.1-mini-2025-04-14,gpt-4.1-nano,gpt-4.1-nano-2025-04-14,gpt-4o,gpt-4o-2024-08-06,gpt-4o-2024-11-20,gpt-4o-mini,gpt-4o-mini-2024-07-18,o1,o1-2024-12-17,o1-pro,o1-pro-2025-03-19,o3,o3-2025-04-16,o3-mini,o3-mini-2025-01-31,o4-mini,o4-mini-2025-04-16"
$env:GM_AGENT_REASONING_EFFORT="low"
$env:GM_AGENT_TASK_FORMATION_POLICY="auto_authorized"
$env:GM_AGENT_DB_PATH="data/gmagent.db"
# Optional external context engine implementing POST /v1/context/query:
# Port 3040 is reserved by the local Task Execution Dispatcher example.
$env:GM_CONTEXT_ENGINE_URL="http://127.0.0.1:3050"
```

In development, a missing provider credential may use the local mock skill only
when the runtime policy allows it. Production must set
`GM_AGENT_ENVIRONMENT=production`; mock execution and silent mock fallback are
then rejected instead of being presented as a real model result.

For integration diagnostics, set `GM_AGENT_DECISION_LOG` to a writable JSONL
path and `GM_AGENT_LOG_PAYLOAD_MODE=full`. The orchestration endpoints then log
their redacted input/output plus prefilter, routing, execution, context-policy,
DAG, assignment, and validation decisions. Keep the default `metadata` mode in
long-lived environments; authentication secrets are redacted in every mode.

Open:

```text
http://localhost:3030
http://localhost:3030/agent-tasks
```

The multi-group asynchronous simulator is available at:

```text
http://localhost:3030/multi-group
```

It submits isolated group conversations through `/api/v1/im/events`, displays
queue/worker timelines and per-group intent state, and can clean up the groups
created by a run.

The independent IM-style single-group simulator is available at:

```text
http://localhost:3030/chat-simulator
```

## Web UI Testing

- The independent IM-style simulator is available at `/chat-simulator`. It can
  restore a preset group and renders GM Agent interactions, including
  `direct_answer`, from that group's IM outbox. Its read-only outbox query always
  supplies `groupKey`; it does not acknowledge or consume production delivery
  records.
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
- `当前群聊运行时`: switches the dashboard between isolated IM groups. The
  `微服务集成` strip shows pending IM, memory, and task outbox items plus the
  external context version.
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
- `任务图黄金测评` uses a separate 40-case suite after task formation. It sends
  normalized AgentTask objects and complete executable group rosters directly to
  the decomposer, then scores planning decision, work-unit coverage, DAG
  topology, Agent routing, executability, and plan economy/fidelity. The panel
  also shows real LLM duration, retries/fallbacks, tokens, cache telemetry,
  structural consistency, and per-case failures.
  Evaluation v1.1 separates model planning quality from final published-graph
  quality, keeps failed attempts in all primary denominators, displays
  successful-only scores as secondary diagnostics, and only reports structural
  consistency when a case has at least two repeats.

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
retried up to twice when the variable is unset; the example configuration pins
`DEEPSEEK_STRUCTURED_OUTPUT_RETRIES=1` to cap latency/cost. Usage from every
provider attempt is retained.

Volcengine Ark uses the Beijing OpenAI-compatible Chat Completions endpoint.
`https://ark.cn-beijing.volces.com/api/v3` is the standard online-inference
endpoint for **token pay-as-you-go**; there is no separate paid API path. Trial
quota and postpaid token usage are selected by the model's control-plane state.

Configure one or more account-enabled Ark Model IDs or custom Endpoint IDs:

```dotenv
VOLCENGINE_ARK_API_KEY=<secret>
VOLCENGINE_ARK_MODELS=deepseek-v4-flash-ga-260731,ep-2026xxxx-xxxx
VOLCENGINE_ARK_TEMPERATURE=0
GM_AGENT_MODEL=volcengine:ep-2026xxxx-xxxx
```

Identifiers in `VOLCENGINE_ARK_MODELS` are added to the WebUI catalog at
startup. A Model ID and an `ep-...` Endpoint ID are both accepted by Ark's
`model` request field. Account-specific configured identifiers are reported as
`configured_unverified` until a real call succeeds; the previously probed
DeepSeek model remains `verified`.

Before production use, open the target model under [Ark Model Activation](https://console.volcengine.com/ark/region:ark+cn-beijing/openManagement),
make sure its service is enabled, and raise or close its **Safety Experience
Mode** inference limit. Recharging the common Volcengine balance does not
remove this per-model guard. A blocked model returns HTTP 429
`SetLimitExceeded`; GM Agent now records it as `account_inference_limit` with
`operator_action_required=true`, instead of treating it as a transient rate
limit. Usage can be checked in [Ark usage statistics](https://console.volcengine.com/ark/region:ark+cn-beijing/usage).

Intent and structured skill calls send `thinking: {"type":"disabled"}` by
default and use the common named-tool parser. Set
`VOLCENGINE_ARK_SEND_THINKING_DISABLED=false` only when the selected model does
not support that field. Configure the API key only in `.env` or a secret
manager.

DeepSeek official intent and structured calls also default to explicit
non-thinking mode. For a controlled experiment, set
`DEEPSEEK_THINKING_MODE=enabled` and
`DEEPSEEK_REASONING_EFFORT=low|high|max`. Thinking consumes the same completion
budget as the final tool result, so enabled calls reserve
`DEEPSEEK_THINKING_MAX_OUTPUT_TOKENS=8192` by default (valid range 4096–32768).
Leave the mode unset or set it to `disabled` in the normal low-latency path.
The effective mode, effort and budget are recorded in provider call metadata.
See the [2026-08-29 thinking-mode experiment](evaluation_reports/thinking_mode/DEEPSEEK_V4_FLASH_THINKING_EXPERIMENT_20260829.md)
before enabling it in a latency-sensitive service.

## API

Detailed documentation:

- [`docs/project-structure.md`](docs/project-structure.md): code layout,
  runtime data flow, domain objects, persistence, concurrency, and extension
  boundaries.
- [`docs/api-reference.md`](docs/api-reference.md): complete v1 and WebUI API
  reference, request/response examples, event schemas, errors, and integration
  recipes.
- [`docs/special-scenario-standalone-im-integration.md`](docs/special-scenario-standalone-im-integration.md):
  standalone Scenario SOP integration for a mainline IM system without depending
  on the intent-recognition module.
- [`docs/special-scenario-gateway-routing.md`](docs/special-scenario-gateway-routing.md):
  shared rule-first pre-intent routing, bounded compact-LLM refinement,
  deterministic arbitration, async-batch handling, and cost controls.
- [`docs/special-scenario-api-reference.md`](docs/special-scenario-api-reference.md):
  Scenario HTTP APIs, schedules, execution events, IM webhook payloads, errors,
  idempotency, and current limitations.
- [`docs/microservice-api.md`](docs/microservice-api.md): concise service
  ownership and integration overview.
- [`docs/cloud-async-deployment.md`](docs/cloud-async-deployment.md): PostgreSQL,
  durable workers, edit/recall races, S3 task graphs, and container deployment.
- [`docs/full-system-deployment.md`](docs/full-system-deployment.md): complete
  cross-machine deployment guide for GM Agent, PostgreSQL/S3, Temporal
  Execution Core, real Codex Agents, Relay, validation, backup, and operations.
- [`docs/outbox-relay.md`](docs/outbox-relay.md): leased outbox delivery,
  retries, dead-letter replay, and the stable IM Adapter webhook envelope.
- [`docs/task-execution-dispatcher.md`](docs/task-execution-dispatcher.md):
  automatic planning, idempotent Execution Core submission, durable leases,
  retries, and execution-status callbacks.
- [`docs/task-decomposition.md`](docs/task-decomposition.md): execution-graph
  generation, user-defined/user-guided planning, Agent capability assignment,
  validation, persistence, and failure semantics.
- [`docs/goal-orchestration.md`](docs/goal-orchestration.md): MessageAct,
  GoalTrack, ActionPlan, single-Agent routing, and execution receipts.
- [`docs/group-formation-phase-one.md`](docs/group-formation-phase-one.md):
  hybrid rule/LLM request understanding, grounded Agent semantic scoring,
  deterministic hard filters, and recommendation quality gates.
- [`docs/group-formation-phase-two.md`](docs/group-formation-phase-two.md):
  revisioned natural-language feedback, LLM fallback, selection, and session
  lifecycle.
- [`docs/group-formation-phase-three.md`](docs/group-formation-phase-three.md):
  controlled approval, provisioning, compensation, and WebUI simulation.
- [`docs/special-scenario-group-formation-module.md`](docs/special-scenario-group-formation-module.md):
  the `collaboration.group_formation` pre-intent module contract, state ownership,
  LLM/deterministic boundary, projections, and isolation guarantees.
- [`docs/group-formation-standalone-im-integration.md`](docs/group-formation-standalone-im-integration.md):
  the recommended integration guide for moving natural-language Agent group
  formation into a main IM system that still uses an older intent pipeline,
  including APIs, durable async UX, storage ports, migration, and acceptance.
- [`docs/intent-output-postprocessing-refactor.md`](docs/intent-output-postprocessing-refactor.md):
  TaskDelta v3 boundaries, deterministic state/policy architecture, legacy
  postprocessor cleanup, migration stages, and acceptance metrics.
- [`docs/intent-understanding-v5-architecture.md`](docs/intent-understanding-v5-architecture.md):
  isolated V5 rollback architecture and its historical design.
- [`docs/intent-understanding-v6-architecture.md`](docs/intent-understanding-v6-architecture.md):
  production-default proposal contract, immutable ActionPlan, finite
  invariants, trusted exact-Agent dispatch authorization, permission downgrade,
  V6 runtime effects, observability, isolation, and rollback.
- [`docs/intent-understanding-v69-sparse-wire.md`](docs/intent-understanding-v69-sparse-wire.md):
  sparse Semantic/Action provider contracts, deterministic projection boundary,
  output budgets, observability, validation evidence, and wire-only rollback.
- [`docs/intent-understanding-v4-refactor-plan.md`](docs/intent-understanding-v4-refactor-plan.md):
  the current native production path—exact identity, typed mutation
  authorization, canonical reducer, immutable PolicyVerdict, and the native
  effect executor. Native v3 no longer depends on migration feature flags.
- [`docs/complex-intent-decomposition-examples.md`](docs/complex-intent-decomposition-examples.md):
  realistic complex/multi-intent chat examples and their decomposition behavior.

The endpoints below are retained as Web UI compatibility APIs. Add
`groupKey=<opaque group key>` to target a group selected from `GET /api/v1/groups`.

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

`GET /api/evaluation/task-graph/suite`

Validates and lists the independent task-graph golden suite. It returns the
suite hash, 40 case summaries, difficulty/split counts, expected planning
strategy, and group Agent counts.

`POST /api/evaluation/task-graph/batch`

Starts a durable task-decomposition evaluation under
`evaluation_runs/task_graph/<job_id>/`. Autonomous cases call the selected LLM;
`user_defined` cases intentionally exercise the deterministic protected-topology
compiler without an LLM call. The default is three repeats per case.

```json
{
  "model": "gpt-5.4-mini",
  "difficulties": ["easy", "medium", "hard", "extreme"],
  "datasetSplits": ["regression", "dev", "held_out"],
  "repeats": 3
}
```

`GET /api/evaluation/task-graph/batch` lists reports,
`GET /api/evaluation/task-graph/batch/<job_id>` returns live progress, and
`POST /api/evaluation/task-graph/batch/<job_id>/cancel` requests cancellation.
See [`task_graph_golden/README.md`](task_graph_golden/README.md) for the scoring
contract and dataset editing workflow.

Historical task-graph reports can be rescored without calling any model:

```powershell
.\.venv\Scripts\python.exe scripts\rescore_task_graph_evaluations.py
```

The rescoring workflow backs up the original job, case details, and summary
under each job's `rescore_history/` directory before replacing the live report.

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
supports `manual`, `assisted`, and `auto_authorized`: manual only records state,
assisted can propose an Agent assignment for confirmation, while auto-authorized
may proactively dispatch a runnable low-risk request from an authorized group
member. Privileged/destructive, conflicting, incomplete, or low-confidence work
still falls back to suggestion or clarification. The model's
`execution_decision` describes only a direct Agent request; autonomous authority
comes from this audited backend policy rather than from model wording.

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

## Task Decomposition and MAOS Graph Output

Runnable Agent tasks can be compiled into the task graph contract used by the
sibling `temporal_execution_core` project. The decomposition skill first emits a
strict internal plan, then deterministic code validates capability IDs, assigns
configured group Agents, builds an acyclic MAOS graph, validates the vendored
contract, and atomically writes the JSON file under `GM_TASK_GRAPH_DIR`.

When intent recognition extracts a `user_execution_plan`, decomposition switches
to `user_defined` or `user_guided`. `user_defined` preserves every explicit Agent
binding as a hard constraint and skips LLM replanning. `user_guided` preserves the
user's node/edge topology, treats only evidence-backed `assignment_policy=hard`
bindings as immutable, and may call the planner to repair missing or infeasible
capability sets before deterministic assignment. Model-inferred bindings are soft
preferences and may be replaced when they do not cover the required capabilities.
The response and graph metadata include `user_plan_fidelity`, planner diagnostics,
and capability-repair records.

```http
POST /api/v1/groups/{group_key}/task-decompositions
Content-Type: application/json

{
  "agentTaskId": "agent_task_...",
  "forceMock": false,
  "persist": true,
  "validateRemote": true
}
```

The endpoint also accepts a detailed task directly through `task`. Group Agent
members must declare `metadata.capabilities` and
`metadata.execution.backend`; execution routing supports the MAOS
`backend`, `agent_key`, `agent_id`, and `agent_name` fields. Set
`GM_EXECUTION_CORE_URL` to validate generated graphs through the execution
core's `/api/preview` endpoint before publishing the JSON file. See
`docs/task-decomposition.md` for the full contract and failure semantics.

The stateless `/api/v1/orchestration/task-decompositions` endpoint returns a
structured `detail.blocker` and `detail.responseDirective` with HTTP 422 for a
genuine business block. Callers may expose only `publicReason` and
`suggestedAction`; raw planner issues are diagnostics. When
`task.runtime_context_contract.delivery_guaranteed=true`, missing inline chat or
memory evidence is not a blocker because semantic-schedule injects that evidence
immediately before Agent execution.

Default thresholds:

- `confidence >= 0.8`: eligible for commit only when `link_type=task` and the
  event operation is `commit_update`
- `0.5 <= confidence < 0.8`: candidate pool
- sensitive fields such as owner, deadline, scope, cancellation, and approval
  require confirmation unless the model provides strong explicit evidence
