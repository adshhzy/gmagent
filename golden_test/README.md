# GM Agent Golden Evaluation Set

This directory contains held-out golden cases for evaluating two GM Agent capabilities:

- task recognition: identify, link, update, merge, reopen, and close intent tracks;
- proactive collaboration: decide when to remain silent, clarify in the group, surface risk, or suggest/dispatch an Agent task.

The files are grouped by difficulty and are intended for regression evaluation, not prompt fine-tuning. Keep them isolated from any model-training corpus so the scores remain meaningful.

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

## Suggested scoring

For each case, use the `score_weights` as a 100-point allocation:

1. Track extraction and linking: compare the number of active tracks, stable `track_key` linkage, and message attribution.
2. Lifecycle timing: evaluate checkpoints after the listed message IDs, including candidate-to-task merge and reopening.
3. Key fields: compare title, owner, participants, deadline, scope/constraints, dependencies, risks, and acceptance criteria. Treat explicit source text as the truth; semantically equivalent wording is allowed.
4. Collaboration: compare whether GM speaks, action, target scope, timing, and reason. Do not reward unnecessary interruptions.
5. Agent readiness: compare suggestion/dispatch timing, target type, and the task description shown for human confirmation.

Run the lightweight integrity check after changing a case:

```powershell
.\.venv\Scripts\python.exe golden_test\validate.py
```

The validator checks JSON shape, unique IDs, referenced checkpoint message IDs, and that every track referenced in a checkpoint is declared by the case.
