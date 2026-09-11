from __future__ import annotations

import asyncio
import json
import os
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest

from gmagent.group_formation.directory import JsonAgentDirectory
from gmagent.group_formation.evaluation_manifest import (
    build_evaluation_manifest, enforce_configuration_lock,
)
from gmagent.group_formation.evaluation_metrics import EvaluationInterpreterRecorder, summarize_measurements
from gmagent.group_formation.evaluation_quality import replay_quality_summary
from gmagent.group_formation.llm_interpreter import GroupFormationLLMInterpreter
from gmagent.group_formation.replay_evaluation import evaluate_group_formation_replays_isolated
from gmagent.group_formation.schema import GroupFormationSessionCreateRequest
from gmagent.group_formation.service import GroupFormationService
from gmagent.integration_store import IntegrationStore


ROOT = Path(__file__).resolve().parent.parent


def _service(path: Path) -> GroupFormationService:
    return GroupFormationService(JsonAgentDirectory(ROOT / "agent_directory/agents.json"),
                                 IntegrationStore(path), GroupFormationLLMInterpreter(enabled=True, model="local-task-planner"))


def _live_observation(*, valid: bool | None = True, observed: bool = True) -> dict[str, Any]:
    # Synthetic telemetry only; no provider invocation or live report is produced.
    return {
        "kind": "initial_request", "executionMode": "live", "realLLMCalled": True,
        "status": "completed", "latencyMs": 20, "inputTokens": None,
        "outputTokens": None, "totalTokens": None, "firstPassSchemaValid": valid,
        "parseAttempted": observed,
    }


def _complete_diagnostics() -> list[dict[str, Any]]:
    return [{"id": f"{split}-{index}", "split": split, "repeat": repeat, "passed": True,
             "turns": [{"semanticTarget": True}]}
            for repeat in range(1, 4) for split in ("dev", "blind") for index in range(30)]


def _telemetry(calls: list[dict[str, Any]] | None = None, latency: int = 100) -> dict[str, Any]:
    return summarize_measurements(calls if calls is not None else [_live_observation()], [
        {"action": "create", "latencyMs": latency, "recommendationRelevant": True},
    ], requested_mode="live")


def test_semantic_corpus_is_disjoint_sixty_free_form_cases_with_frozen_splits() -> None:
    datasets = [json.loads((ROOT / "group_formation_eval" / name).read_text(encoding="utf-8"))
                for name in ("live_replay_cases.json", "blind_replay_cases.json")]
    assert [len(dataset["cases"]) for dataset in datasets] == [30, 30]
    cases = [case for dataset in datasets for case in dataset["cases"]]
    assert len({case["id"] for case in cases}) == 60
    target_texts = []
    for dataset in datasets:
        assert dataset["datasetVersion"]
        for case in dataset["cases"]:
            assert case["split"] == dataset["split"]
            assert 3 <= len(case["turns"]) <= 6
            targets = [turn for turn in case["turns"] if turn.get("expect", {}).get("requireLiveLLM")]
            assert targets, case["id"]
            target_texts.extend(turn["text"] for turn in targets)
            assert any(turn.get("expect", {}).get("preserve") for turn in case["turns"])
            for target in targets:
                expected = target["expect"]
                assert expected.get("equals") or expected.get("contains") or expected.get("excludes") or expected.get("textContainsAny") or expected.get("atLeast") or expected.get("unchanged")
            GroupFormationSessionCreateRequest.model_validate({
                "tenantId": "evaluation", "platform": "generic", "requesterId": "evaluator",
                "purpose": case["turns"][0]["text"], **case["request"],
            })
    assert len(set(target_texts)) == len(target_texts), "free-form semantic targets must not be cloned"


def test_first_pass_observation_never_infers_success_from_retry_or_missing_parser() -> None:
    calls = [_live_observation(valid=False), _live_observation(valid=None),
             _live_observation(valid=True, observed=False), _live_observation()]
    report = _telemetry(calls)
    first = report["firstPassStructured"]
    assert first == {"realInvocationCount": 4, "observedCount": 2, "validCount": 1,
                     "invalidCount": 1, "unknownCount": 2, "validityRate": 0.5,
                     "observationCoverage": 0.5}
    summary = replay_quality_summary(_complete_diagnostics(), report, {}, force_mock=False, repeat=3)
    assert summary["qualityGates"]["firstPassStructuredObservationCoverage"] is False
    assert summary["qualityGates"]["firstPassStructuredValidity"] is False
    assert summary["coreQualityPassed"] is False


def test_all_semantic_initial_fixtures_have_real_directory_preconditions(tmp_path: Path) -> None:
    """Validate setup, not free-form understanding; mock is explicitly local."""
    cases = [case for name in ("live_replay_cases.json", "blind_replay_cases.json")
             for case in json.loads((ROOT / "group_formation_eval" / name).read_text(encoding="utf-8"))["cases"]]
    service = _service(tmp_path / "fixtures.sqlite3")

    async def validate() -> None:
        for case in cases:
            initial = case["turns"][0]
            request = GroupFormationSessionCreateRequest.model_validate({
                "tenantId": "evaluation", "platform": "generic", "requesterId": "evaluator",
                "purpose": initial["text"], **case["request"],
            })
            session = await service.create_session_async(request, force_mock=True)
            teams = session.current_recommendation.recommendations
            for index, expected_agents in initial["expect"].get("setupRecommendationMembers", {}).items():
                assert int(index) < len(teams), (case["id"], index, "missing initial team")
                assert set(expected_agents) <= {member.agent_id for member in teams[int(index)].agents}, case["id"]
    try:
        asyncio.run(validate())
    finally:
        service.store.close()


def test_unknown_first_pass_is_not_accepted_even_when_final_result_is_good() -> None:
    summary = replay_quality_summary(_complete_diagnostics(), _telemetry([_live_observation(valid=None)]),
                                     {}, force_mock=False, repeat=3)
    assert summary["coreQualityPassed"] is False
    assert summary["releaseEvidencePassed"] is False


@pytest.mark.parametrize("flag", ["usedMock", "used_mock"])
def test_mock_flag_overrides_a_real_provider_label_and_claimed_parse_success(flag: str) -> None:
    class DevelopmentProvider:
        async def interpret_request(self, **kwargs: Any):
            return object(), {"provider": "openai", "llm_called": True, flag: True,
                              "first_pass_schema_valid": True, "parse_attempted": True,
                              "total_tokens": 123}

    recorder = EvaluationInterpreterRecorder(DevelopmentProvider())
    asyncio.run(recorder.interpret_request())
    report = summarize_measurements(recorder.calls, [], requested_mode="live")
    assert report["realLLMInvocationCount"] == 0
    assert report["firstPassStructured"]["observedCount"] == 0
    assert report["tokens"]["totalTokens"]["total"] is None


def test_cross_repeat_hard_gate_catches_flaky_cases_hidden_by_aggregate_rate() -> None:
    diagnostics = _complete_diagnostics()
    for item in diagnostics:
        if item["repeat"] == 1 and item["id"] in {"blind-0", "blind-1"}:
            item["passed"] = False
    summary = replay_quality_summary(diagnostics, _telemetry(), {"casePassRate": True}, force_mock=False, repeat=3)
    assert sum(item["passed"] for item in diagnostics) / len(diagnostics) > 0.95
    assert summary["splitSummary"]["blind"]["allRepeatsCasePassRate"] == 0.9333
    assert summary["qualityGates"]["perSplitCasePassRate"] is False
    assert summary["releaseEvidencePassed"] is False
    assert summary["repeatStability"]["cases"][30]["failedRepeats"] == [1]


def test_recommendation_p95_is_not_diluted_by_fast_readonly_turns() -> None:
    turns = [{"action": "feedback", "latencyMs": 1} for _ in range(100)]
    turns += [{"action": "create", "latencyMs": 9000, "recommendationRelevant": True}]
    telemetry = summarize_measurements([_live_observation()], turns, requested_mode="live")
    assert telemetry["latencyMs"]["service_turn"]["p95"] == 1
    assert telemetry["latencyMs"]["recommendation_request"]["p95"] == 9000
    result = replay_quality_summary(_complete_diagnostics(), telemetry, {}, force_mock=False, repeat=3)
    assert result["coreQualityPassed"] is True
    assert result["performancePassed"] is False
    assert result["releaseEvidencePassed"] is False


def test_full_evidence_needs_three_repeats_and_both_splits() -> None:
    for selected, repeat in [(_complete_diagnostics()[:30], 1),
                             ([item for item in _complete_diagnostics() if item["split"] == "dev"], 3)]:
        result = replay_quality_summary(selected, _telemetry(), {}, force_mock=False, repeat=repeat)
        assert result["releaseEvidencePassed"] is False
    result = replay_quality_summary(_complete_diagnostics(), _telemetry(), {}, force_mock=False, repeat=3)
    assert result["coreQualityPassed"] is True
    assert result["releaseEvidenceGates"]["configurationFrozen"] is False
    assert result["llmReleaseEvidencePassed"] is False


def test_failed_requested_updates_are_separate_from_actual_generation_latency() -> None:
    telemetry = summarize_measurements([_live_observation()], [
        {"action": "create", "latencyMs": 100, "recommendationRelevant": True, "recommendationRequested": True},
        {"action": "feedback", "latencyMs": 9000, "recommendationRelevant": False, "recommendationRequested": True},
    ], requested_mode="live")
    assert telemetry["latencyMs"]["recommendation_request"]["sampleCount"] == 1
    assert telemetry["latencyMs"]["recommendation_request"]["p95"] == 100
    assert telemetry["latencyMs"]["requested_recommendation_operation"]["p95"] == 9000
    result = replay_quality_summary(_complete_diagnostics(), telemetry, {}, force_mock=False, repeat=3)
    assert result["performanceGates"]["recommendationP95Ms"] is True
    assert result["performanceGates"]["requestedRecommendationP95Ms"] is False


def test_config_lock_rejects_drift_and_excludes_credentials(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    service = _service(tmp_path / "manifest.sqlite3")
    try:
        monkeypatch.setenv("OPENAI_API_KEY", "private-api-key-one")
        monkeypatch.setenv("OPENAI_BASE_URL", "https://user:private-password@example.invalid/?key=private-query")
        manifest = build_evaluation_manifest(service, ROOT, force_mock=True, concurrency=4)
        serialized = json.dumps(manifest)
        assert "private-api-key" not in serialized and "private-password" not in serialized and "private-query" not in serialized
        assert manifest["configuration"]["effectiveProtocol"] in {"v1", "v2"}
        assert manifest["configuration"]["effectiveBudget"]["totalTimeoutSeconds"] > 0
        assert len(manifest["configuration"]["schemaFingerprints"]) == 2
        lock = tmp_path / "config.lock.json"
        assert enforce_configuration_lock(lock, manifest) == "created"
        monkeypatch.setenv("OPENAI_API_KEY", "private-api-key-two")
        unchanged = build_evaluation_manifest(service, ROOT, force_mock=True, concurrency=4)
        assert enforce_configuration_lock(lock, unchanged) == "verified"
        changed = build_evaluation_manifest(service, ROOT, force_mock=True, concurrency=1)
        with pytest.raises(ValueError, match="configuration lock mismatch"):
            enforce_configuration_lock(lock, changed)
    finally:
        service.store.close()


def test_isolated_concurrency_keeps_stores_and_interpreter_records_separate(tmp_path: Path) -> None:
    cases = json.loads((ROOT / "group_formation_eval/replay_cases.json").read_text(encoding="utf-8"))["cases"][:2]
    services = []
    events = []

    def factory():
        service = _service(tmp_path / f"{len(services)}.sqlite3")
        services.append(service)
        return service

    result = asyncio.run(evaluate_group_formation_replays_isolated(
        factory, cases, force_mock=True, repeat=3, concurrency=4, progress=events.append,
    ))
    assert result["passed"] is True
    assert len(services) == 6
    assert len({id(service.language_interpreter) for service in services}) == 6
    assert result["caseCount"] == 6
    assert result["repeatStability"]["allRepeatsCasePassRate"] == 1
    assert sorted(event["completedCases"] for event in events) == [1, 2, 3, 4, 5, 6]
    assert result["measurements"]["realLLMInvocationCount"] == 0
    assert result["productionReadinessEvidence"] is False


def test_semantic_cli_defaults_dev_three_repeats_and_mock_never_passes(tmp_path: Path) -> None:
    output = tmp_path / "semantic-mock.json"
    env = {**os.environ, "GM_GROUP_FORMATION_LLM_ENABLED": "true", "GM_GROUP_FORMATION_MODEL": "local-task-planner",
           "GM_GROUP_FORMATION_MODEL_FAILOVER_ENABLED": "false", "GM_GROUP_FORMATION_LLM_FALLBACK_MODELS": ""}
    completed = subprocess.run([
        sys.executable, str(ROOT / "scripts/evaluate_group_formation.py"), "--semantic-suite",
        "--force-mock", "--limit", "1", "--concurrency", "2", "--output", str(output),
    ], cwd=ROOT, env=env, capture_output=True, text=True, encoding="utf-8", errors="replace", check=False)
    assert completed.returncode == 1, completed.stdout + completed.stderr
    report = json.loads(output.read_text(encoding="utf-8"))
    assert report["repeat"] == 3 and report["caseCount"] == 3
    assert report["experiment"]["split"] == "dev"
    assert "blind_replay_cases.json" not in report["experiment"]["datasetFingerprints"]
    assert report["qualityGates"]["semanticLiveTurnCoverage"] is False
    assert report["llmReleaseEvidencePassed"] is False
