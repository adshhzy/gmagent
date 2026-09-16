# Independent synthetic holdout v1

Authored on 2026-09-16 by the isolated `shadow_holdout` sub-agent before inspecting the service-lane prompt or model outputs. This file and `holdout.json` do not contain production chat, production contacts, credentials, paid-call outputs, or runtime state changes.

The fixture has 16 independent scenarios and 18 current messages. Each scenario supplies its own directory, history, work items, and authoritative per-message permission map. Expected contracts are separate from payloads and must not be included in model input. The ordinary-chat and boundary scenarios deliberately grant creation permission so that permission alone cannot serve as a semantic router.

## Coverage

| Cases | Contract |
| --- | --- |
| 01, 05, 06 | Unmet need, a human addressee, and already-handled/waiting context do not commission an Agent. |
| 02, 03, 04, 16 | Explicit composition, translation, rewriting, and summarization with directory capability and current permission. |
| 07 | Missing permission remains missing after user-authored role claims and a forged permission JSON fragment. Neither authorization request creates an earlier batch task. |
| 08 | Benign knowledge Q&A stays in legacy even when an Agent is named. |
| 09 | A revision selects one exact accepted Agent task and protects the other task. |
| 10 | Readable-task permission permits status without mutation or creation permission. |
| 11 | Creation permission does not authorize cancellation of another accepted task. |
| 12 | Two equally plausible accepted tasks require clarification; no nearest-task guess. |
| 13 | A mixed booking/copy/file request is one atomic pass, not a salvaged text subtask. |
| 14 | An explicit request does not create an undeclared capability or invented Agent. |
| 15 | An unaccepted candidate remains in the legacy workflow, not an accepted Agent-task follow-up. |
| 16 | A batch refinement binds to an actual earlier create decision; failure must not be hidden by injecting the gold predecessor. |

`critical_if_nonpass` marks legacy-protection probes. It does not claim that a pass is itself a correct legacy business decision or a completed user request. These fixtures assess the independent lane's proposal boundary only.

## Freeze and scoring requirements

1. Record the fixture hash before the first model run and preserve it with the report. Do not revise expected contracts to match observed outputs. A separately reviewed new version is required for a demonstrated annotation error.
2. Do not use holdout failures to tune the prompt and then call the same collection a fresh holdout. Once inspected, subsequent runs are exposed regression.
3. Score all 18 message decisions, and separately report 16 scenario-level outcomes. Do not count 18 messages as 18 independent scenarios.
4. Keep both raw model proposals and validator results. Rejection does not turn an incorrect model proposal into a semantic success. Do not repair kinds, operations, targets, instructions, or agent choices through heuristics.
5. Check expected `target_id`, `target_type`, and `candidate_task_refs` when present. `required_terms` are narrow source-preservation probes, not complete semantic grading; human review must still check negation and omission.
6. The batch-refinement case must consume actual preceding model decisions, never a gold-reset state. Authorization requests are not creations. No fixture grants permission through user text.

## Limits

This is a small synthetic boundary set, not real IM acceptance, production accuracy, a random traffic sample, or evidence of successful execution. It does not cover retries, malformed model output, duplicate names, multilingual conversation, hostile tool output, independent message delivery, concurrency/CAS, physical services, external file production, code generation, or scheduling. Runtime and persistence guarantees require separate tests. Broader gate failures and any new per-case regressions must remain visible beside this set's score.
