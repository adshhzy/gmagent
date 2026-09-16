# Same-effect recommendation corpus review — 2026-09-16

## Scope and freeze

This is a new synthetic development corpus, not a replacement for an old corpus, frozen gold, scorer, or historical report. No LLM, live IM, real directory, service operation, or Git push was performed by the corpus task.

- Dataset: [conversations_same_effect_recommendation_20260916_v1.json](../group_formation_eval/conversations_same_effect_recommendation_20260916_v1.json).
- SHA-256 frozen before any live evaluation: `19332f0cf22f904f61e64f0921271a0a5a6a77873c1c75d6a17c34c70310e312`.
- Tests: [test_participant_same_effect_corpus.py](../tests/test_participant_same_effect_corpus.py).
- Recorded pytest: [20260916_same_effect_corpus_pytest.xml](20260916_same_effect_corpus_pytest.xml): **30 passed**.
- HEAD at offline verification: `49093c1fd2f56c69c2569f6ac86a5fe948ea3fbe`. Other agents had working-tree edits; this is not a claim that the full candidate was frozen at that commit.
- Compiler file SHA-256 at verification: `c12f02e260cc0c916cf9f6e7218d1bb600e39890fabbf34cb39e77b855ab7838`.
- Test file SHA-256 at verification: `f9281432d7f4f874be2a08c0aa91576972054cc25665761a8f7e6184b0f588ad`.

The gold was reviewed against human intent and GF-05/06/07/22/26/28. Subsequent live outcomes must not be used to rewrite it. Runtime, old datasets, and scorers were not modified by this task.

## Six trajectories, 24 turns

| Trajectory | Initial authority and actual sequence | Required outcome |
| --- | --- | --- |
| Pure Agent | Only requester is a human; exact 2 → query → delta +1 → query | Actual target 2 → 3; no extra human, fabricated base, or creation |
| Cap is not target | Initial target 2 / cap 5; cap 4 → query → cap 3 → delta +1 | Target remains 2 until explicit +1; then target 3 / cap 3 |
| Existing five plans/page | Explicit five plans of one → explicitly refresh → exact 2 → delta +1 | Five plans built by the first turn; page 1 built by the second; quantity turns preserve both |
| Name and purpose | Rename + exact 2 → change purpose + exact 3 → query → rename + exact 2 | Name and purpose independently persist; count changes do not overwrite either |
| Smalltalk interruption | Exact 2 → lunch smalltalk → explicit return with +1 → query | Same real draft resumes at target 3; smalltalk is fully read-only |
| Quantity withdrawal | Exact 2 → clear target → politely clear cap → query | Target stays absent; cap becomes system 8/default; previous candidate sizes do not re-establish a target |

Every scenario initializes its fixture only once. There are no per-turn overrides or gold-derived state resets. Every round is observed from the actual SQLite state.

All turns assert a concrete purpose, display name, Agent target, cap, cap source, proposal sizes, proposal count, recommendation page, zero pending requirements, and zero created groups. The scenario with five plans does not preload a special recommendation fixture: the preceding turns create the actual state consumed by the count updates.

## Gold versus model representation

Thirteen quantity turns deliberately use a valid `count(agent, exact/delta/max) + recommend(first, null)` offline proposal. Both actions have the same original quantity evidence; they remain present in the semantic and persisted decision audits, and the execution performs exactly one recommendation.

Human gold does **not** require `recommendationMode=first`. It allows the optional field and fixes the resulting business state instead. The same six complete trajectories are also replayed with only the equally valid count action, keeping the original gold unchanged. This avoids equating one model's preferred syntax with the user's requirement.

Unrequested `more` or `refresh` cannot gain a free pass: proposal counts and page numbers are independently exact assertions, and the runtime still must authorize the original proposal. The tests do not insert omitted actions or alter a model's quantity relation.

The first draft query “现在有哪些方案” was made unambiguously status-oriented (“现在Agent总共要几个？”) during authoring, before freezing and live evaluation, to avoid a status-versus-candidates gold dispute. This is corpus authoring, not a product improvement.

## Offline evidence

The original 24-turn corpus replay passed **24/24 turns and 6/6 trajectories**, with **15 recommendation-stub calls** in total, never more than one in a turn. Query, smalltalk, and quantity withdrawal made zero recommendation calls. There were no pending-requirement appends, unexpected creations, unauthorized writes, or over-edits in this replay.

The independent pytest file contains:

- 2 corpus structure/semantic-dimension checks.
- 12 complete persisted replays: six with count+first, six with count only.
- 16 atomic-negative checks: eight malformed/unauthorized proposals, each in original and reversed operation order.

Positive replays verify saved decision audit, both complete semantic operations, no false no-effect classification, selected-Agent list unchanged, actual human IDs unchanged, call count, and query/smalltalk **zero persisted field changes**. These assertions execute before the aggregate pass/fail assertion.

Negative proposals cover target withdrawal, cap withdrawal, keep, missing count, wrong number, wrong subject, unauthorized create sibling, and query evidence being incorrectly attached to first. They must reject atomically with the original proposal intact and no effective operations; they do not ask the backend to repair semantic mistakes.

An initial test authoring error used the nonexistent report key `businessChangedFields`, causing 10 KeyErrors. The test was corrected to the runner's actual `businessFieldsChanged` and additionally asserts `persistedFieldsChanged == []`. No gold or runtime was changed for these failures. The recorded final run is 30/30 passing.

Command:

```powershell
& 'D:/dev/MAOS/gmagent/.venv/Scripts/python.exe' -X utf8 -m pytest tests/test_participant_same_effect_corpus.py -q --tb=short --junitxml=reports/20260916_same_effect_corpus_pytest.xml
```

## Limitations and integration obligations

These are offline workflow/safety checks, not language accuracy, actual recommendation quality, token cost, commercial latency, or live-IM acceptance evidence. The fixed correct proposals cannot establish that a real model will choose them. This dataset is public development material, not a blind holdout.

The parent task must pair the frozen corpus with the finalized source revision for live comparison and the complete old-suite nonregression matrix. Old pass→fail turns, old failures, known scorer limitations, and provider/network errors must remain separately disclosed. The compiler hash above is a provenance check for this limited offline run, not a substitute for final candidate provenance.

