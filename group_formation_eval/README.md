# Natural-language group-formation evaluation

This evaluator calls the independent group-formation service, not general intent recognition. Each CLI case/repeat has its own service, interpreter, provider circuit and temporary SQLite store. It does not create an external IM group. Never interpret an offline pass as IM, PostgreSQL, authorization or queue-delivery acceptance.

## Corpora and holdout discipline

### Reviewed participant gold (2026-09-15)

Use the explicit `*_20260915_reviewed_v1.json` revision files for the reviewed
participant oracle contract. They reference frozen sibling datasets by SHA-256
and carry complete before/after decisions; both evaluators load them without
changing the original files or any initial state. Historical defaults and the
frozen nonregression gate remain unchanged. Run
`scripts/evaluate_participant_gold_review.py --require-clean --output reports/my-gold-review.json`
for offline old/reviewed comparisons. These score changes are **not** model or
product improvements. Failures and unsupported scenarios still block clean
acceptance. See [review scope, unresolved cases and commands](../docs/group-formation-gold-review-20260915.md).

### Permanent participant nonregression gate (2026-09-11)

`conversations_regressions_20260911_v1.json` adds 8 scenarios / 28 turns from the procurement simulator incident and related name/purpose, roster, quantity and chat-continuation cases. It is a public synthetic regression corpus, not a blind split. The original core/boundaries corpora are unchanged.

```powershell
.\.venv\Scripts\python.exe -X utf8 scripts/check_group_formation_regressions.py --output reports/group-formation-regression-gate.json
# Strict full-clean check also fails on unchanged known failures or skipped scenarios:
.\.venv\Scripts\python.exe -X utf8 scripts/check_group_formation_regressions.py --require-clean
```

The default command fails on any new per-turn failure, changed known-failure signature, missing/duplicate turn, expanded skip or changed corpus hash. It does not approve a new baseline. `noRegressions=true` is distinct from `allSuitesPassed=true`: the frozen baseline still records 3 strict failures and 2 unsupported scenarios in the historical replay runner. Offline outputs are manual fixtures, never LLM accuracy evidence. `tests/test_group_formation_regression_gate.py` also runs this gate under pytest and deliberately reintroduces the old title/purpose defect to test detection.

See [regression contracts and lessons](../docs/group-formation-regression-contracts.md). Capability changes require a reviewed new baseline version, not silent exemptions or edited gold.

- `cases.json`: single-turn regression, compatible with the original `--llm` option.
- `replay_cases.json`: 60 deterministic/stateful regression cases; Mock is useful for fast local checks.
- `live_replay_cases.json`: 30 free-expression development cases, `split: dev`.
- `blind_replay_cases.json`: the exposed stage5 holdout; retained unchanged for baseline reproduction only, not fresh blind evidence.
- `stage6_holdout_replay_cases.json`: 30 newly and independently worded stage6 holdout cases, `split: blind`. Its author used public service schemas, directory capabilities and development fixture shape, without consulting the exposed holdout or previous report diagnostics.

Every semantic case has 3–6 real service actions, with exact state expectations, constraint retention and/or read-only checks. Every free-expression target requires an actual completed LLM invocation. Bare ambiguous references and invalid recommendation numbers instead require a deterministic safe clarification without invoking the interpreter. Historical role fixtures verify that the referenced role is actually present in the specified initial team. Successful Mock execution validates fixtures and code paths only; it cannot satisfy semantic acceptance.

Tune using development cases only. Freeze code, model/configuration, Agent directory and corpus hashes before evaluating the holdout. Do not change expected answers or tune prompts against holdout failures to make the same version pass. A subsequent tuning cycle needs a new experiment version and a fresh holdout. The CLI does not deserialize holdout case contents by default; the configuration lock hashes the entire development corpus and the actual configured holdout, including when the run selects only development or a few cases. Initial fixture feasibility can be checked independently with explicit Mock execution; failure to understand free expressions in Mock is not permission to simplify the expressions or loosen expected answers.

## Commands

Run from the repository root with its Python environment. Provider variables are not loaded automatically; `--env-file .env` explicitly opts in, while existing environment variables take precedence. No credentials are included in reports or configuration locks.

```powershell
# Fast state-machine regression, no paid model calls.
.venv\Scripts\python.exe scripts/evaluate_group_formation.py --multi-turn --force-mock --repeat 3 --concurrency 4 --output reports/replay_mock.json

# Development canary. Semantic runs default to dev and three repeats.
.venv\Scripts\python.exe scripts/evaluate_group_formation.py --env-file .env --semantic-suite --split dev --limit 3 --repeat 1 --progress --output reports/semantic_canary.json

# Freeze only after development is complete. Read-only diagnostics do not count as recommendation latency samples.
.venv\Scripts\python.exe scripts/evaluate_group_formation.py --env-file .env --semantic-suite --split all --holdout-file group_formation_eval/stage6_holdout_replay_cases.json --repeat 3 --concurrency 4 --config-lock reports/stage6_llm_acceptance.lock.json --gate release --progress --output reports/stage6_semantic_acceptance.json

# Reproduce the exposed old corpus as a baseline, never call it fresh blind evidence.
.venv\Scripts\python.exe scripts/evaluate_group_formation.py --env-file .env --semantic-suite --split all --holdout-file group_formation_eval/blind_replay_cases.json --repeat 3 --concurrency 4 --output reports/stage6_old_corpus_baseline.json

# No paid model calls: tests cover the new holdout schema and initial fixtures,
# default-dev non-disclosure, exact corpus locks, stage metrics and hard gates.
.venv\Scripts\python.exe -m pytest tests/test_group_formation_stage6_evaluation.py -q
```

`--case-id` is repeatable. `--holdout-file` chooses an explicit semantic holdout and is valid only with `--semantic-suite`. Omitting it preserves the original exposed `blind_replay_cases.json` baseline, so existing commands do not silently change corpus. A fresh stage6 run must explicitly pass `--holdout-file group_formation_eval/stage6_holdout_replay_cases.json`. `--split blind` explicitly selects only the configured holdout, and `--split all` selects it together with the original development 30. A filtered or single-split run cannot meet full-release coverage. `--concurrency` defaults to 1; it applies synthetic provider load and is frozen into the configuration fingerprint. Compare performance only under matching concurrency and configuration. `--progress` emits one JSON line per finished case to stderr; stdout remains one report JSON document. Reports are written even when acceptance fails, and the process exits with status 1.

An existing `--config-lock` must match exactly; a missing lock is created. Locks include effective protocol, schema hashes, actual model/failover/deadline/retry/reasoning settings, output-token limit when configured (otherwise explicitly unknown/provider default), implementation and corpus hashes, directory hash and concurrency. Endpoint identities are hashed, never serialized as URLs. API keys are never captured. Editing implementation/configuration during a run makes the end-of-run configuration stability check fail.

## Stage6 report and unchanged hard gates

The `passed` field follows `exitGate`:

- `quality` (default): scoped `coreQualityPassed`.
- `performance`: core quality plus `performancePassed`.
- `release`: `llmReleaseEvidencePassed`, requiring both complete 30-case splits, at least three repeats, a configuration lock, live-only execution, core quality and performance.

Core acceptance requires at least 95% complete-case passes, at least 95% of unique cases passing **every** repeat (also independently in each split), 98% semantic-turn business accuracy, 100% safety/constraint retention/read-only integrity, zero unintended confirmations and 100% actual-LLM coverage on semantic targets. A semantic turn is one binary business outcome, not an average diluted by many easy assertions. Required deterministic boundaries must not invoke the interpreter.

First-pass structured validity must be at least 99%, with 100% observation coverage. `measurements.firstPassStructured` reports real/observed/valid/invalid/unknown counts. Only a real provider invocation with an observed first parser attempt counts. A successful retry does not erase a malformed first output; a successful final business result does not prove structural validity; absent observations stay unknown and fail acceptance. Transport/output diagnostics and semantic-state failures are reported separately.

The original `schema_valid`/`firstPassSchemaValid` metric remains the combined parser, evidence/action-contract and authorization acceptance indicator, not a pure JSON-syntax or provider-schema compliance rate. The new additive `measurements.firstPassStages` separates `syntax`, `core_schema` (core field/type checks), `business_contract`, and `authorization`. Each includes real/observed/valid/invalid/unknown counts, rate, coverage and unknown-reason counts. A layer not reached after an earlier failure stays unknown. Legacy traces with no layer observation stay unknown too; combined success does not manufacture evidence for the layers. None of these new rates replace or lower the original 99% combined first-pass requirement.

Per-attempt `failure_phase`, `rejection_reason_codes` and `normalization_codes` explain the acceptance boundary without raw model outputs. `measurements.structuredNormalizations` reports normalized first-pass invocation and all-attempt counts, plus per-code counts. Codes are counted once per attempt, not once per changed item. A subsequent retry or an added stage-success observation never rewrites an observed first-pass combined failure. Behavior-preserving normalization is explicitly counted, not silently conflated with unmodified model output.

`metrics.semanticChangeAccuracy` is the proportion of semantic targets whose `businessPassed` is true: requested state, constraint, read-only and safety assertions, before the separate evidence checks. It does **not** incorporate actual-LLM coverage. `metrics.semanticLiveTurnCoverage` separately measures whether each semantic target completed a real LLM invocation; its gate remains 100%. Full `passed`/case/repeat outcomes still require both. Thus a Mock may produce a correct business state and a good semantic business rate while failing actual-call evidence and overall acceptance.

`performancePassed` requires actual recommendation-generating service request P95 ≤ 8,000 ms. Generation is determined by the observed recommendation revision, not an expected response kind. Failed requested updates are measured separately under `requested_recommendation_operation`, whose P95 must also stay within 8,000 ms. Fast explanations, selections and clarifications do not dilute the actual-generation percentile. Segmented latency includes initial/create, feedback, interpreter and available service-stage P50/P95/max values. This boundary excludes IM queueing and asynchronous card delivery.

Additional fields:

- `experiment`: evaluator/policy versions, configuration fingerprint, corpus/selection hashes, selected IDs, repeat, split and end-of-run stability.
- `repeatStability`: per-case pass count, failed repeat numbers, all-repeats pass rate and outcome agreement. Consistently failing is stable but not passing.
- `splitSummary` / `repeatSummary`: independent complete-case quality for split and repeat.
- `failureAttribution`: case-run and turn counts partitioned into business-only failure, evidence-only failure, both, passed, or unknown; failed case/repeat IDs and business/evidence failed-turn indices. This is diagnostic only, never a substitute threshold. Business/evidence observation is unknown for legacy diagnostics without the explicit fields.
- `metrics`: change assertions, semantic business accuracy, semantic actual-call coverage, retained constraints, read-only integrity, recommendation safety and unexpected confirmations.
- `measurements`: live versus Mock invocation counts, original combined first-pass acceptance, additive syntax/type/contract/authorization evidence, explicitly counted normalizations, failure categories, segmented latency and tokens. Tokens are summed only for real calls; missing usage is null, never a fabricated zero.
- `diagnostics`: each real service action, tested actual values, recommendation members, concise successful interpretation summaries, safe schema/error locations, and per-attempt parser metadata. No prompts, raw provider output or credentials are recorded by the evaluator.

`productionReadinessEvidence` is always false; `integrationValidation` explains the unmeasured IM/PostgreSQL boundary. `releaseEvidencePassed` is a compatibility alias of `llmReleaseEvidencePassed`, not a claim that the complete production integration was accepted.

## Stage7 independent holdout appendix

For the additional **public** `quality_v1_*` development corpora, 56 hand-calculated metric fixtures, normalized product event contract and standalone metric CLI, see [Metrics and datasets](../docs/group-formation-metrics-and-datasets.md). They supplement the frozen historical suites; they are not a new blind split and do not change the acceptance gates below.

`stage7_holdout_replay_cases.json` is a fresh, independently authored 30-case blind corpus with 116 service actions, 3–6 turns per case. Its author consulted public request/state schemas, the Agent directory, evaluator contracts, fixture-test conventions and a small development excerpt; neither earlier holdout gold nor earlier report diagnostics were consulted. Every feedback target states why it requires a completed live LLM call or a deterministic no-interpreter boundary. Every turn asserts the recommendation-only safety boundary, and read-only turns assert complete semantic-state retention.

The corpus is frozen at SHA-256 `a9e220b41c866df3e947039d569565001cdf8043911022b7a80cafca5fa83927`. Do not change its text or expected answers after examining semantic results, including Mock results. Initial fixture QA is deliberately separate from feedback scoring: a minimal service with no interpreter validates typed initial requests, complete initial capability coverage, recommendation safety and historical-member preconditions. Test failure messages use opaque validation codes and do not emit the blind text or gold.

```powershell
# Independent offline fixture/gate QA; no provider or real model calls.
.venv\Scripts\python.exe -m pytest tests/test_group_formation_stage7_evaluation.py -q --tb=short

# Only after development, implementation, directory and configuration are frozen.
# This opens the fresh holdout, consumes provider calls and writes diagnostics.
.venv\Scripts\python.exe scripts/evaluate_group_formation.py --env-file .env --semantic-suite --split all --experiment-version stage7 --holdout-file group_formation_eval/stage7_holdout_replay_cases.json --repeat 3 --concurrency 4 --config-lock reports/stage7_llm_acceptance.lock.json --gate release --progress --output reports/stage7_semantic_acceptance.json
```

All acceptance thresholds and evidence requirements above remain unchanged. The stage6-named quality-policy identifier denotes the same unmodified policy, not a separate relaxed stage7 standard. A dev-only preparation run should explicitly configure this stage7 holdout path so its full bytes are included in the lock without deserializing the blind split. Configuration locks are not interchangeable between Mock and live runs. Offline fixture/gate test success does not establish semantic acceptance, provider performance, external IM creation, PostgreSQL integration, authorization delivery or queue acceptance.

## Participant conversations: public development expansion (2026-09-10)

The new `conversations_core_v1.json` and `conversations_boundaries_v1.json` contain **51 multi-turn scenarios / 201 utterances**, including the latest nine-turn simulator language and colloquial variations. Every turn specifies the intended operation, expected state, and a Chinese `expectedReaction` explaining the correct user-facing behavior.

This is a public synthetic development corpus adapted from the user's language, **not a blind holdout and not a replacement for the historical gates above**. Annotation revisions are recorded in each dataset. The participant runner uses the actual scenario module and disposable state; subsequent turns consume actual prior outputs instead of gold resets. Live mode selectively calls the small parser. Recommendation quality and real IM invitations are outside the default stubbed recommendation/registration boundary.

See [Conversation dataset contract and commands](../docs/group-formation-conversation-dataset.md) and [Frozen evaluation findings](../reports/20260910_group_formation_conversation_assessment.md). The latter distinguishes live multi-turn results, offline compiler/state diagnostics, real recommendation samples, and the separate repeated creation-guard failure. Earlier canary and pre-annotation reports must not be merged into the final figures.
