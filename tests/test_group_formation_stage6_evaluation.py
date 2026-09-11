from __future__ import annotations

import asyncio
import hashlib
import json
from pathlib import Path
from typing import Any

import pytest

from gmagent.group_formation.directory import JsonAgentDirectory
from gmagent.group_formation.evaluation_manifest import build_evaluation_manifest, enforce_configuration_lock
from gmagent.group_formation.evaluation_metrics import EvaluationInterpreterRecorder, summarize_measurements
from gmagent.group_formation.evaluation_quality import QUALITY_THRESHOLDS, replay_quality_summary
from gmagent.group_formation.llm_interpreter import GroupFormationLLMInterpreter
from gmagent.group_formation.replay_evaluation import _path_value, _recommendations_are_safe, _validate_cases
from gmagent.group_formation.schema import GroupFormationSessionCreateRequest
from gmagent.group_formation.service import GroupFormationService
from gmagent.integration_store import IntegrationStore
from scripts.evaluate_group_formation import load_selected_datasets, semantic_corpus_paths


ROOT = Path(__file__).resolve().parent.parent
HOLDOUT = ROOT / "group_formation_eval/stage6_holdout_replay_cases.json"


def _call(**extra: Any) -> dict[str, Any]:
    return {
        "kind": "initial_request", "executionMode": "live", "realLLMCalled": True,
        "status": "completed", "latencyMs": 25, "inputTokens": None,
        "outputTokens": None, "totalTokens": None, "firstPassSchemaValid": True,
        "parseAttempted": True, **extra,
    }


def _telemetry(calls: list[dict[str, Any]]) -> dict[str, Any]:
    return summarize_measurements(calls, [], requested_mode="live")


def _service(path: Path) -> GroupFormationService:
    return GroupFormationService(JsonAgentDirectory(ROOT / "agent_directory/agents.json"),
                                 IntegrationStore(path), GroupFormationLLMInterpreter(
                                     enabled=True, model="local-task-planner"))


def test_stage6_thresholds_do_not_lower_original_acceptance() -> None:
    assert QUALITY_THRESHOLDS == {
        "casePassRate": 0.95, "allRepeatsCasePassRate": 0.95,
        "semanticChangeAccuracy": 0.98, "explicitConstraintRetentionRate": 1.0,
        "readOnlyIntegrityRate": 1.0, "unexpectedConfirmations": 0,
        "firstPassStructuredValidity": 0.99, "firstPassStructuredObservationCoverage": 1.0,
        "recommendationP95Ms": 8000, "releaseMinimumRepeats": 3,
        "releaseMinimumCasesPerSplit": 30,
    }


def test_pure_json_and_core_type_success_cannot_erase_combined_failure() -> None:
    measurements = _telemetry([_call(
        firstPassSchemaValid=False, firstPassSyntaxValid=True, firstPassCoreSchemaValid=True,
        firstPassBusinessContractValid=False, firstPassAuthorizationValid=None,
        modelAttempts=[{"normalization_codes": ["inferred_kind", "inferred_kind"]}],
    )])
    assert measurements["firstPassStructured"]["validityRate"] == 0
    assert measurements["firstPassStages"]["syntax"]["validityRate"] == 1
    assert measurements["firstPassStages"]["core_schema"]["validityRate"] == 1
    assert measurements["firstPassStages"]["business_contract"]["validityRate"] == 0
    assert measurements["firstPassStages"]["authorization"]["unknownCount"] == 1
    summary = replay_quality_summary([], measurements, {}, force_mock=False, repeat=3)
    assert summary["qualityGates"]["firstPassStructuredValidity"] is False
    normalizations = measurements["structuredNormalizations"]
    assert normalizations["firstPassCodeCounts"] == {"inferred_kind": 1}
    assert normalizations["firstPassNormalizedInvocationCount"] == 1


def test_old_traces_have_unknown_layers_not_inferred_stage_success() -> None:
    report = _telemetry([_call()])
    assert report["firstPassStructured"]["validityRate"] == 1
    for stage in report["firstPassStages"].values():
        assert stage["observedCount"] == 0
        assert stage["validityRate"] is None
        assert stage["unknownReasonCounts"] == {"stage_not_observed_or_legacy_trace": 1}


def test_unobserved_parse_does_not_count_claimed_layer_success() -> None:
    report = _telemetry([_call(parseAttempted=False, firstPassSyntaxValid=True)])
    assert report["firstPassStages"]["syntax"]["unknownReasonCounts"] == {"first_parse_not_observed": 1}
    assert report["firstPassStages"]["syntax"]["observationCoverage"] == 0


def test_first_attempt_normalizations_remain_separate_from_retries() -> None:
    report = _telemetry([_call(modelAttempts=[
        {"normalization_codes": []},
        {"normalization_codes": ["redundant_noop", "redundant_noop"]},
    ])])
    observed = report["structuredNormalizations"]
    assert observed["firstPassNormalizedInvocationCount"] == 0
    assert observed["normalizedAttemptCount"] == 1
    assert observed["attemptCodeCounts"] == {"redundant_noop": 1}


@pytest.mark.parametrize("metadata_summary", [False, True])
def test_recorder_retains_per_layer_diagnostics(metadata_summary: bool) -> None:
    class Stub:
        async def interpret_request(self, **kwargs: Any):
            attempts = [{"parse_attempted": True, "syntax_valid": True,
                         "core_schema_valid": True, "business_contract_valid": False,
                         "authorization_valid": None, "normalization_codes": ["inferred_kind"]}]
            meta = {"provider": "synthetic-provider", "llm_called": True,
                    "model_attempts": attempts, "first_pass_schema_valid": False}
            if metadata_summary:
                meta.update({f"first_pass_{name}_valid": attempts[0][f"{name}_valid"]
                             for name in ("syntax", "core_schema", "business_contract", "authorization")})
            return object(), meta

    recorder = EvaluationInterpreterRecorder(Stub())
    asyncio.run(recorder.interpret_request())
    call = recorder.calls[0]
    assert call["firstPassSyntaxValid"] is True
    assert call["firstPassCoreSchemaValid"] is True
    assert call["firstPassBusinessContractValid"] is False
    assert call["firstPassAuthorizationValid"] is None
    assert call["firstPassSchemaValid"] is False


def test_mock_normalizations_are_excluded_from_real_evidence() -> None:
    report = _telemetry([_call(realLLMCalled=False, executionMode="mock",
                             modelAttempts=[{"normalization_codes": ["inferred_kind"]}])])
    assert report["structuredNormalizations"]["normalizedAttemptCount"] == 0
    assert report["firstPassStages"]["syntax"]["realInvocationCount"] == 0


def test_failure_attribution_partitions_cases_and_turns_without_changing_gates() -> None:
    cases = []
    for index, (business, evidence) in enumerate([(True, True), (False, True), (True, False), (False, False)]):
        cases.append({"id": str(index), "split": "dev", "repeat": 1,
                      "passed": business and evidence,
                      "turns": [{"index": 0, "businessPassed": business,
                                 "evidencePassed": evidence, "semanticTarget": True}]})
    report = replay_quality_summary(cases, _telemetry([_call()]), {"semanticChangeAccuracy": False},
                                    force_mock=False, repeat=1)
    counts = report["failureAttribution"]["caseRunCounts"]
    assert counts == {"passed": 1, "businessOnlyFailure": 1, "evidenceOnlyFailure": 1,
                      "businessAndEvidenceFailure": 1, "unknown": 0}
    assert report["failureAttribution"]["turnCounts"] == counts
    assert report["qualityGates"]["semanticChangeAccuracy"] is False
    assert report["coreQualityPassed"] is False


def test_legacy_failure_attribution_stays_unknown() -> None:
    report = replay_quality_summary([
        {"id": "legacy", "repeat": 1, "passed": False, "turns": [{"semanticTarget": True}]},
    ], _telemetry([]), {}, force_mock=True, repeat=1)
    assert report["failureAttribution"]["caseRunCounts"]["unknown"] == 1


def test_default_development_selection_does_not_deserialize_holdout(monkeypatch: pytest.MonkeyPatch) -> None:
    corpora = semantic_corpus_paths(ROOT)
    assert corpora["blind"] == ROOT / "group_formation_eval/blind_replay_cases.json"
    original = Path.read_text

    def guarded(path: Path, *args: Any, **kwargs: Any) -> str:
        if path.resolve() != corpora["dev"].resolve():
            raise AssertionError("default dev must not open holdout contents")
        return original(path, *args, **kwargs)

    monkeypatch.setattr(Path, "read_text", guarded)
    datasets = load_selected_datasets(corpora, "dev")
    assert len(datasets) == 1
    assert len(next(iter(datasets.values()))["cases"]) == 30


def test_explicit_old_holdout_path_is_resolvable_without_reading_it() -> None:
    previous = ROOT / "group_formation_eval/blind_replay_cases.json"
    assert semantic_corpus_paths(ROOT, previous)["blind"] == previous
    assert semantic_corpus_paths(ROOT, HOLDOUT)["blind"] == HOLDOUT


def test_lock_hashes_exact_full_corpora_and_detects_external_holdout_drift(tmp_path: Path) -> None:
    # The synthetic external corpus need not be a runnable suite for hashing.
    external = tmp_path / "new-holdout.json"
    external.write_text('{"version":1}', encoding="utf-8")
    service = _service(tmp_path / "manifest.sqlite3")
    corpora = list(semantic_corpus_paths(ROOT, external).values())
    try:
        manifest = build_evaluation_manifest(service, ROOT, force_mock=True, corpus_paths=corpora)
        hashes = manifest["configuration"]["frozenDatasetHashes"]
        assert len(hashes) == 2
        assert hashes[external.resolve().as_posix()] == hashlib.sha256(external.read_bytes()).hexdigest()
        assert "blind_replay_cases.json" not in hashes
        lock = tmp_path / "stage6.lock.json"
        assert enforce_configuration_lock(lock, manifest) == "created"
        external.write_text('{"version":2}', encoding="utf-8")
        changed = build_evaluation_manifest(service, ROOT, force_mock=True, corpus_paths=corpora)
        with pytest.raises(ValueError, match="configuration lock mismatch"):
            enforce_configuration_lock(lock, changed)
    finally:
        service.store.close()


def test_fresh_holdout_schema_independence_and_objective_expectations() -> None:
    # Never read the already exposed previous holdout or previous diagnostics.
    corpus = json.loads(HOLDOUT.read_text(encoding="utf-8"))
    dev = json.loads((ROOT / "group_formation_eval/live_replay_cases.json").read_text(encoding="utf-8"))
    cases = corpus["cases"]
    _validate_cases(cases)
    assert len(cases) == 30 and corpus["split"] == "blind"
    assert corpus["provenance"]["previousHoldoutConsulted"] is False
    assert corpus["provenance"]["previousReportDiagnosticsConsulted"] is False
    assert {case["id"] for case in cases}.isdisjoint(case["id"] for case in dev["cases"])
    targets = []
    dev_texts = {turn.get("text") for case in dev["cases"] for turn in case["turns"]}
    for case in cases:
        assert case["split"] == "blind"
        semantic_targets = [turn for turn in case["turns"] if turn.get("expect", {}).get("requireLiveLLM")]
        assert semantic_targets, case["id"]
        for turn in semantic_targets:
            expected = turn["expect"]
            assert any(expected.get(key) for key in ("equals", "contains", "excludes", "textContainsAny", "atLeast", "unchanged"))
            assert expected.get("preserve")
            assert not expected.get("requireNoLLM")
            assert turn["text"] not in dev_texts
            targets.append(turn["text"])
        initial = case["turns"][0]
        GroupFormationSessionCreateRequest.model_validate({
            "tenantId": "evaluation", "platform": "generic", "requesterId": "evaluator",
            **case["request"], **initial.get("request", {}), "purpose": initial["text"],
        })
    assert len(set(targets)) == len(targets)


def test_fresh_holdout_initial_fixtures_are_feasible_without_model_calls(tmp_path: Path) -> None:
    corpus = json.loads(HOLDOUT.read_text(encoding="utf-8"))
    service = _service(tmp_path / "holdout-fixtures.sqlite3")

    async def validate() -> None:
        for case in corpus["cases"]:
            initial = case["turns"][0]
            request = GroupFormationSessionCreateRequest.model_validate({
                "tenantId": "evaluation", "platform": "generic", "requesterId": "evaluator",
                **case["request"], **initial.get("request", {}), "purpose": initial["text"],
            })
            session = await service.create_session_async(request, force_mock=True)
            teams = session.current_recommendation.recommendations
            assert teams, case["id"]
            assert _recommendations_are_safe(session, service.directory.snapshot().agents), case["id"]
            state = session.model_dump(by_alias=True)
            for path, expected in initial["expect"].get("equals", {}).items():
                assert _path_value(state, path) == expected, case["id"]
            for index, member_ids in initial["expect"].get("setupRecommendationMembers", {}).items():
                assert int(index) < len(teams), case["id"]
                assert set(member_ids) <= {member.agent_id for member in teams[int(index)].agents}, case["id"]
    try:
        asyncio.run(validate())
    finally:
        service.store.close()
