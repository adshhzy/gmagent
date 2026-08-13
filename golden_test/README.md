# GM Agent Golden Evaluation Set

This directory contains held-out golden cases for evaluating two GM Agent capabilities:

- task recognition: identify, link, update, merge, reopen, and close intent tracks;
- proactive collaboration: decide when to remain silent, clarify in the group, surface risk, or suggest/dispatch an Agent task.

The files are grouped by difficulty and are intended for regression evaluation, not prompt fine-tuning. Keep them isolated from any model-training corpus so the scores remain meaningful.

The suite currently contains 68 cases: 17 cases at each difficulty. Cases are
also assigned to `regression`, `dev`, or `held_out` through `dataset_split`.
The 48 template-generated cases are split between regression (32) and dev (16).
The held-out partition contains 12 independently authored cases, three per
difficulty; generated template siblings are intentionally excluded so repeated
surface forms cannot leak from prompt-tuning splits into release scores. Use
regression cases for frequent checks, dev cases while tuning deterministic
policies or prompts, and held-out cases only for release comparisons. Do not
move a held-out case into prompt examples after inspecting its model output.

Eight additional regression cases form a production-simulation slice. They use
colloquial Chinese, social chatter, fragmented facts, corrections, implicit
requests, and interleaved single/multi-turn tasks. Together with the 12 compact
independently authored conversations, conversational cases are 20/68 (29.4%)
of the suite. The remaining 48/68 (70.6%) stay deliberately diagnostic so a
failure can still be attributed to one capability instead of an opaque long
chat. This 25%-35% commercial-chat target is enforced by the validator.

The regular Web demo catalog separately contains 21 scenarios, including three
26-turn `realistic-chat` presets (14.3%). Those presets remain useful for UI and
end-to-end demonstrations, but they are not counted as scored golden evidence;
the eight production simulations close that previous measurement gap.

## Scenario style and commercial-readiness reporting

Every case resolves to one of three `scenario_style` values:

| Style | Cases | Purpose |
| --- | ---: | --- |
| `diagnostic` | 48 | Stable, template-controlled isolation of fields, lifecycle, authority, cancellation and routing. |
| `curated_conversation` | 12 | Independently authored compact conversations used as held-out release evidence. |
| `production_simulation` | 8 | Long/noisy chat slices that approximate the input distribution seen in an IM group. |

Production simulations explicitly declare `realism_dimensions`. The validator
requires at least eight turns, three speakers, labelled irrelevant turns, and
the core dimensions `colloquial_language`, `social_noise`, and
`fragmented_context`. These are dataset-design labels, not regex guesses about
Chinese writing style.

New batch reports include `by_scenario_style` and `commercial_readiness`. The
latter combines curated conversations and production simulations and reports
`diagnostic_to_commercial_score_gap`. Release comparison must inspect all three
of overall score, diagnostic score and commercial-readiness score. A high
overall score is not sufficient when the commercial slice regresses. Because
historical jobs did not run the eight new cases, rescoring old snapshots cannot
manufacture a comparable commercial score; run the current suite for a clean
model comparison.

## Directory layout

```text
golden_test/
  easy/       Clear single-task conversations with one primary judgement.
  medium/     Two-task interleaving, missing fields, and blockers.
  hard/       Three-task interleaving, authority and consensus drift, reopening.
  extreme/    Four-track context, ambiguous references, cancellation/dependency conflicts.
```

Every case has the same JSON contract:

- `messages`: the chronological input stream.
- `message_expectations`: expected relation of every meaningful message to a stable logical `track_key`.
- `checkpoints`: state that must be true immediately after a particular message. These identify *when* a track is created, committed, reopened, or should trigger a collaboration action.
- `final_expectation`: expected final formal tasks, unresolved/ignored tracks, and Agent suggestions or dispatches.
- `score_weights`: suggested weighting for an automated scorer.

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
3. Proactive collaboration (20): whether an acceptable action occurs inside its
   opportunity window, covers the required topic, and avoids extra interruptions.
4. Turn diagnostics (10): prefilter recall, message-to-track attribution, and
   coarse message-role accuracy. Turn labels explain failures but do not define a
   unique required trajectory.

`evaluation_contracts.json` declares the shared weights, hard invariants, and
case-specific opportunity windows. A window has `earliest_after`, `latest_after`,
an `acceptable_actions` set, and optional semantic `must_cover` concepts. This
allows reasonable timing/action variation while still detecting late or harmful
behavior.

A completed case passes when its total is at least 75, final outcome is at least
85%, required collaboration reaches 60%, and no critical violation occurred.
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
