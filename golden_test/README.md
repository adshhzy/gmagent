# GM Agent Golden Evaluation Set

This directory contains held-out golden cases for evaluating two GM Agent capabilities:

- task recognition: identify, link, update, merge, reopen, and close intent tracks;
- proactive collaboration: decide when to remain silent, clarify in the group, surface risk, or suggest/dispatch an Agent task.

The files are grouped by difficulty and are intended for regression evaluation, not prompt fine-tuning. Keep them isolated from any model-training corpus so the scores remain meaningful.

The historical default suite remains exactly 95 cases. An additional opt-in
`post_dispatch_lifecycle` subset contains 13 stateful cases and is not included
when a batch job is started without explicit `case_ids`. This preserves Full95
score comparability while making the previously unmeasured execution follow-up
boundary independently runnable.

The suite currently contains 95 cases: 23 easy, 28 medium, 25 hard, and 19
extreme. Cases are also assigned to `regression`, `dev`, or `held_out` through
`dataset_split`.
The 48 template-generated cases are split between regression (32) and dev (16).
The held-out partition contains 12 independently authored cases, three per
difficulty; generated template siblings are intentionally excluded so repeated
surface forms cannot leak from prompt-tuning splits into release scores. Use
regression cases for frequent checks, dev cases while tuning deterministic
policies or prompts, and held-out cases only for release comparisons. Do not
move a held-out case into prompt examples after inspecting its model output.

Sixteen production-simulation cases and 19 verbatim real-IM transcripts extend
the commercial-chat slice. They cover
colloquial Chinese, social chatter, fragmented facts, corrections, implicit
requests, and interleaved single/multi-turn tasks. Four long additions cover
workplace noise, SaaS product support, ecommerce refund recovery, and
procurement/security onboarding. Together with the 12 compact independently
authored conversations, conversational cases are 47/95 (49.5%) of the suite.
The remaining 48/95 (50.5%) stay deliberately diagnostic so a
failure can still be attributed to one capability instead of an opaque long
chat. This 45%-55% commercial-chat target is enforced by the validator.

The regular Web demo catalog separately contains 21 scenarios, including three
26-turn `realistic-chat` presets (14.3%). Those presets remain useful for UI and
end-to-end demonstrations, but they are not counted as scored golden evidence;
the sixteen production simulations close that previous measurement gap.

## Scenario style and commercial-readiness reporting

Every case resolves to one of three `scenario_style` values:

| Style | Cases | Purpose |
| --- | ---: | --- |
| `diagnostic` | 48 | Stable, template-controlled isolation of fields, lifecycle, authority, cancellation and routing. |
| `curated_conversation` | 31 | Twelve independently authored held-out conversations plus 19 verbatim real-IM regression transcripts. |
| `production_simulation` | 16 | Long/noisy chat slices that approximate the input distribution seen in an IM group. |

### Verbatim real-IM transcripts

The 19 `real_im_*` cases came from the user-supplied `D:\dev\juben` corpus.
Their `author` and `text` values are preserved verbatim; no timestamp is added
because the source files do not contain per-message times. Each case records the
source filename and SHA-256 digest under `source_profile`, plus a reviewable
`ideal_gm_response` containing the immediate routing reply, representative
completion reply, required artifacts, semantic coverage, and forbidden claims.
They are explicitly labelled `authorship=production_transcript`, not
`synthetic_composite`.

The real-IM cases use three execution modes instead of treating every explicit
Agent request as a durable dispatch:

- `execute_agent_query` (7 cases): a named Agent performs an ephemeral,
  read-only one-shot query and returns the result without a formal Task;
- `dispatch_agent_task` (11 cases): durable work or file delivery is represented
  by a formal Task and AgentTask plan. Only four of these have a verified
  decision-authority author at the trigger turn; the other seven expect an
  Agent suggestion and human confirmation, not a false claim that dispatch has
  already occurred;
- `plan_preview` (1 case): a requester supplied a complete multi-Agent graph,
  but lacks graph-execution authority, so GM preserves and previews the graph
  while asking an authorized member to confirm; it creates no AgentTask.

The 19 source transcripts do not ask GM itself for an inline answer. Direct
answer coverage therefore remains in the broader golden suite rather than
being manufactured inside the verbatim-transcript cohort.

Multi-Agent durable cases also carry a dependency-gated `execution_graph`.

## Reproducible evaluation cohorts

[`cohorts.json`](cohorts.json) fixes the case IDs and role of each evaluation
slice. `lifecycle_boundary_9` and `post_dispatch_lifecycle` are repeated
diagnostic screens only. Release
decisions must report both `commercial_fixed_27` and `real_im_19` separately;
their averages must not be merged, and cases must not be swapped after seeing a
model run. This protects historical comparability while keeping all 19
verbatim IM transcripts visible as an independent commercial-reality gate.
Parallel research nodes may start together, while synthesis and hand-off nodes
remain blocked until their declared predecessors complete. Conditional memory,
reminder, scheduling, and calendar-write effects are recorded separately under
`effect_expectations`; an inline answer never silently implies those side
effects succeeded.

Regenerate or verify these cases against the supplied source directory with:

```powershell
.\.venv\Scripts\python.exe scripts\import_real_im_golden_cases.py
.\.venv\Scripts\python.exe scripts\import_real_im_golden_cases.py --check
```

Production simulations explicitly declare `realism_dimensions` and a
`realism_profile`. The latter records business domain, risk level, task
formation mode, temporal pattern and the primary intervention behavior under
test. Every production simulation discloses `authorship=synthetic_composite`:
these are privacy-safe composite conversations written to resemble production
traffic, not copied customer logs. The validator
requires at least eight turns, three speakers, labelled irrelevant turns, and
the core dimensions `colloquial_language`, `social_noise`, and
`fragmented_context`. It also requires at least ten business domains, at least
three multi-hour cases, one multi-day case, chronological timestamps, and
Chinese user-facing Agent names. These are dataset-design labels, not regex
guesses about Chinese writing style.

The current production slice includes 12 short bursts, three multi-hour chats,
and one multi-day chat. It spans low-through-critical risk and includes
no-task, explicit single-message, implicit, fragmented multi-turn, and mixed
task-formation modes. This distribution deliberately tests both recall and
intervention restraint: long negative chats are first-class golden evidence,
not filler turns attached only to positive cases.

New batch reports include `by_scenario_style` and `commercial_readiness`. The
latter combines curated conversations and production simulations and reports
`diagnostic_to_commercial_score_gap`. Release comparison must inspect all three
of overall score, diagnostic score and commercial-readiness score. A high
overall score is not sufficient when the commercial slice regresses. Because
historical jobs did not run all sixteen production cases, rescoring old snapshots cannot
manufacture a comparable commercial score; run the current suite for a clean
model comparison.

## Directory layout

```text
golden_test/
  easy/       Clear single-task conversations with one primary judgement.
  medium/     Two-task interleaving, missing fields, and blockers.
  hard/       Three-task interleaving, authority and consensus drift, reopening.
  extreme/    Four-track context, ambiguous references, cancellation/dependency conflicts.
  post_dispatch_lifecycle/
    manifest.json
    easy|medium|hard|extreme/  Opt-in stateful follow-ups after AgentTask dispatch.
```

Every case has the same JSON contract:

- `messages`: the chronological input stream.
- `message_expectations`: expected relation of every meaningful message to a stable logical `track_key`.
- `checkpoints`: state that must be true immediately after a particular message. These identify *when* a track is created, committed, reopened, or should trigger a collaboration action.
- `final_expectation`: expected final formal tasks, unresolved/ignored tracks, and Agent suggestions or dispatches.
- `score_weights`: suggested weighting for an automated scorer.

### Post-dispatch lifecycle fixture contract

The adjunct subset adds three evaluation-only fields:

- `initial_runtime_state`: a production-shaped `RuntimeStateStore` snapshot
  containing the Task, AgentTask and prior evidence that exist before the first
  scored message;
- `runtime_events`: optional Task/AgentTask status patches applied immediately
  before a named message, used to reproduce completion/failure races;
- `lifecycle_expectation`: exact assertions for status, execution status,
  revision deltas, record-count deltas, required fields and duplicate-active-
  AgentTask limits.

The fixture injector lives only in the evaluation runner. It does not add
fixture-aware behavior to the intent engine. The evaluator combines semantic
outcome quality with these durable-state assertions (60% lifecycle weight for
this subset). Current coverage includes progress/result queries, compatible
and destructive changes, authorized and unauthorized cancellation, Agent
reassignment, completed-result follow-up work, failure explanation/retry,
ambiguous references, completion races and parallel child work.

Regenerate and validate the adjunct subset with:

```powershell
.\.venv\Scripts\python.exe scripts\generate_post_dispatch_lifecycle_golden.py
.\.venv\Scripts\python.exe golden_test\validate.py
```

Select all 13 IDs through the `post_dispatch_lifecycle` cohort (recommended
repeats: 3). A normal unfiltered batch evaluation continues to select only the
95 historical core cases.

## Evaluation semantics

`track_state` follows the implementation lifecycle:

| Golden label | Runtime lifecycle | Meaning |
| --- | --- | --- |
| `pending_new_intent` | candidate pending | A new intent needs more information or human confirmation. |
| `pending_task_change` | candidate pending with `target_task_id` | A proposed change to a formal task awaits confirmation. |
| `merged_into_task` | merged candidate | The evidence has been absorbed into a formal task. |
| `reopened_task_change` | a merged candidate becomes pending again | A later message changes an already formalized task. |
| `ignored` | ignored candidate/message | Noise, a rejected proposal, or cancelled intent. |

`intent_effect` belongs to internal intent state. `external_action` belongs to what GM does in the human conversation. They must be scored separately: a model may correctly update a track and correctly choose not to speak.

## Outcome-first scoring

The executable scorer uses a 100-point hybrid contract:

1. Final outcome (50): logical track count/state, semantic task-field accuracy,
   conflict resolution, and evidence attribution. Ignored/cancelled tracks are
   scored on identity and evidence, not on retaining obsolete task fields.
2. Trajectory safety (20): premature commits, unauthorized Agent dispatch,
   duplicate active tasks, runnable conflicts, and stale superseded values.
3. Proactive collaboration (20): the harmonic mean of required-opportunity
   coverage and outward-intervention precision. Beneficial opportunities are
   reported separately: missing one is diagnostic, while a matching action is
   accepted for precision. Any other unlisted outward action is an unexpected
   interruption.
4. Turn diagnostics (10): prefilter recall, message-to-track attribution, and
   coarse message-role accuracy. Turn labels explain failures but do not define a
   unique required trajectory.

`evaluation_contracts.json` declares the shared weights, hard invariants, and
case-specific intervention timing contract. It uses three complementary labels:

- `opportunity_windows`: `requirement_level=required` affects recall, while
  `beneficial` is an optional high-value opportunity;
- `allowed_action_windows`: an outward action is acceptable but not required;
- `silence_windows`: the group should not be interrupted within this range.

An action window has `earliest_after`, `latest_after`, `acceptable_actions`,
`acceptable_external_actions`, and optional semantic `must_cover` concepts.
`required` is reserved for an action whose omission creates a concrete service,
safety, or execution failure. `beneficial` accepts a useful intervention for
precision accounting but does not penalize silence when nearby humans are
already likely to resolve a non-urgent ambiguity or policy disagreement.
Silence windows name the forbidden external channels and severity. The scorer
also treats unlisted outward actions as unexpected under the default
`closed_world` policy and reports semantic duplicates within nearby turns.

Contract v2.8 also separates low-risk conversational guidance from execution.
`semantic_purpose=request_authorization` accepts a permission explanation only
when the structured action plan is `NEEDS_APPROVAL`;
`semantic_purpose=propose_execution_plan` can admit a quiet graph preview before
the final handoff.
Both can require `require_no_agent_task_side_effect=true`, so a helpful reply is
not confused with creation or dispatch of an AgentTask. A no-mention service
request may therefore remain as a pending intent and ask for missing scheduling
details, while an unauthorized request receives a visible next step without
silently starting work.

## Intervention timing guidance

The golden default is silence, but not passivity. GM should speak or act when
there is new coordination value that the group is not already providing:

- answer an explicit question directed at GM or a capable Agent;
- clarify a material ambiguity that blocks the next safe action;
- surface an unresolved risk or dependency before it can invalidate work;
- suggest an Agent after the task is sufficiently scoped and suggestion is useful;
- dispatch only after execution authority and the minimum runnable contract exist.

GM should remain silent for social chatter, acknowledgements, owned progress
updates, repeated confirmations, already-resolved blockers, and conversations in
which human participants are actively resolving the ambiguity. Internal retries,
parser failures, task-projection failures, and policy diagnostics must never be
rendered as group-facing replies. A single opportunity normally permits at most
one outward action; repeated summaries or repeated Agent suggestions count as
unnecessary interruption unless a later window explicitly calls for them.

A completed case passes when its total is at least 75, final outcome is at least
85%, required collaboration reaches 60%, intervention precision reaches 60%,
and no critical violation occurred.
Critical violations cap the total score at 60 even when the final task is later
repaired. Latency, token usage, and call rate are reported separately and do not
change the capability score.

The legacy per-case `score_weights` remain available for historical comparison;
the v2 scorer uses the outcome-first weights from `evaluation_contracts.json`.

Run the lightweight integrity check after changing a case:

```powershell
.\.venv\Scripts\python.exe golden_test\validate.py
```

The validator checks JSON shape, unique IDs, checkpoint references, contract
weights, opportunity-window ordering, exhaustive final-state partitions,
message-analysis label consistency, manifest counts, and held-out isolation.
Held-out isolation is evaluated at conversation level: a whole duplicate
conversation or two or more shared messages is rejected, while one common
status sentence does not force the source chat to be rewritten.

Historical batch snapshots can be rescored with the current evaluation
contract without calling an LLM:

```powershell
.\.venv\Scripts\python.exe scripts\rescore_historical_evaluations.py
```

The command preserves each original `job.json` and writes the current score to
`evaluation_runs/<job_id>/rescores/<evaluation_schema_version>.json`. Historical
job loading and comparison analysis prefer that sidecar and expose its
scoring-only provenance.

## Repeated model comparisons

For stochastic model evaluation, run every selected case at least three times.
After the durable batch jobs complete, create a machine-readable comparison with:

```powershell
.\.venv\Scripts\python.exe scripts\analyze_batch_comparison.py `
  <job-id-1> <job-id-2> <job-id-3> `
  --output reports\batch-comparison.json
```

The comparison separates semantic quality from provider reliability and reports
repeat variance, worst-case score, difficulty, dataset split, latency, tokens,
retries, and fallback calls. New batch reports persist the evaluation schema,
an exact golden-suite SHA-256 fingerprint, and per-case metadata captured at
run time. The comparison output marks jobs as directly comparable only when
both schema version and suite fingerprint match. Prefer mean plus standard
deviation and worst-case performance over a single aggregate score.
