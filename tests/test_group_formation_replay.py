from __future__ import annotations

import asyncio
import json
import os
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest
from pydantic import BaseModel, ValidationError

from gmagent.group_formation.directory import JsonAgentDirectory
from gmagent.group_formation.evaluation_metrics import (
    EvaluationInterpreterRecorder, percentile, summarize_measurements,
)
from gmagent.group_formation.llm_interpreter import GroupFormationLLMInterpreter
from gmagent.group_formation.replay_evaluation import evaluate_group_formation_replays
from gmagent.group_formation.service import GroupFormationService
from gmagent.integration_store import IntegrationStore


ROOT = Path(__file__).resolve().parent.parent


def _cases() -> list[dict[str, Any]]:
    return json.loads((ROOT / "group_formation_eval/replay_cases.json").read_text(encoding="utf-8"))["cases"]


def _service(tmp_path: Path) -> GroupFormationService:
    return GroupFormationService(
        JsonAgentDirectory(ROOT / "agent_directory/agents.json"),
        IntegrationStore(tmp_path / "replays.db"),
        language_interpreter=GroupFormationLLMInterpreter(enabled=True, model="local-task-planner"),
    )


def _mock_cli_environment() -> dict[str, str]:
    # conftest disables paid model traffic globally. These child processes
    # explicitly opt into the development mock and never load the user's .env.
    return {
        **os.environ,
        "GM_GROUP_FORMATION_LLM_ENABLED": "true",
        "GM_GROUP_FORMATION_MODEL": "local-task-planner",
        "GM_GROUP_FORMATION_MODEL_FAILOVER_ENABLED": "false",
        "GM_GROUP_FORMATION_LLM_FALLBACK_MODELS": "",
    }


def test_sixty_replays_cover_stateful_dialogue_and_never_claim_mock_is_live(tmp_path: Path) -> None:
    cases = _cases()
    assert len(cases) >= 60
    assert len({case["id"] for case in cases}) == len(cases)
    assert len({case["domain"] for case in cases}) >= 12
    assert all(3 <= len(case["turns"]) <= 6 for case in cases)
    assert len({case["category"] for case in cases}) >= 5
    report = asyncio.run(evaluate_group_formation_replays(_service(tmp_path), cases, force_mock=True))
    failures = [(case["id"], turn["failures"]) for case in report["diagnostics"]
                for turn in case["turns"] if not turn["passed"]]
    assert report["passed"], failures
    assert report["turnCount"] >= 180
    assert report["measurements"]["realLLMInvocationCount"] == 0
    assert report["measurements"]["mockInvocationCount"] >= 60
    assert report["productionReadinessEvidence"] is False
    assert report["measurements"]["tokens"]["totalTokens"]["total"] is None
    assert report["metrics"]["explicitConstraintRetentionRate"] == 1
    assert report["metrics"]["readOnlyIntegrityRate"] == 1


def test_live_requested_run_cannot_pass_with_implicit_mock_provider(tmp_path: Path) -> None:
    class ImplicitMockInterpreter(GroupFormationLLMInterpreter):
        async def _run(self, *args: Any, **kwargs: Any) -> Any:
            kwargs["force_mock"] = True
            return await super()._run(*args, **kwargs)

    service = _service(tmp_path)
    service.language_interpreter = ImplicitMockInterpreter(enabled=True, model="local-task-planner")
    report = asyncio.run(evaluate_group_formation_replays(service, _cases()[:1]))
    assert report["measurements"]["mockInvocationCount"] > 0
    assert report["measurements"]["realLLMInvocationCount"] == 0
    assert report["qualityGates"]["liveInitialRequestCoverage"] is False
    assert report["passed"] is False


def test_replay_catches_unrelated_constraint_mutation(tmp_path: Path) -> None:
    service = _service(tmp_path)
    original = service.respond_to_feedback_async

    async def defective(*args: Any, **kwargs: Any) -> Any:
        response = await original(*args, **kwargs)
        if response.kind == "updated":
            response.session.brief.constraints.max_agents = 8
        return response

    service.respond_to_feedback_async = defective  # type: ignore[method-assign]
    report = asyncio.run(evaluate_group_formation_replays(service, _cases()[:1], force_mock=True))
    assert report["qualityGates"]["explicitConstraintRetentionRate"] is False
    assert report["passed"] is False


def test_cli_limits_repeats_and_writes_isolated_json_report(tmp_path: Path) -> None:
    output = tmp_path / "report.json"
    completed = subprocess.run([
        sys.executable, str(ROOT / "scripts/evaluate_group_formation.py"),
        "--multi-turn", "--force-mock", "--limit", "1", "--repeat", "2", "--output", str(output),
    ], cwd=ROOT, env=_mock_cli_environment(), capture_output=True, text=True,
       encoding="utf-8", errors="replace", check=False)
    assert completed.returncode == 0, completed.stdout + completed.stderr
    report = json.loads(output.read_text(encoding="utf-8"))
    assert report["caseCount"] == 2
    assert report["uniqueCaseCount"] == 1
    assert report["repeat"] == 2
    assert report["measurements"]["realLLMInvocationCount"] == 0


def test_recorder_keeps_provenance_and_unavailable_tokens_truthful() -> None:
    class FakeProvider:
        async def interpret_request(self, **kwargs: Any) -> Any:
            return object(), {"provider": "mock", "llm_called": True, "total_tokens": 0}

    recorder = EvaluationInterpreterRecorder(FakeProvider())
    asyncio.run(recorder.interpret_request())
    report = summarize_measurements(recorder.calls, [], requested_mode="live")
    assert report["realLLMInvocationCount"] == 0
    assert report["mockInvocationCount"] == 1
    assert report["tokens"]["totalTokens"]["total"] is None
    assert percentile([], 0.95) is None
    assert percentile([1, 2, 3, 4, 100], 0.95) == 100


def test_semantic_acceptance_requires_actual_llm_even_when_rules_answer_correctly(tmp_path: Path) -> None:
    case = _cases()[0]
    case["turns"][1]["expect"]["requireLiveLLM"] = True
    report = asyncio.run(evaluate_group_formation_replays(_service(tmp_path), [case], force_mock=True))
    assert report["metrics"]["changeAccuracy"] == 1
    assert report["metrics"]["semanticLiveTurnCoverage"] == 0
    assert report["qualityGates"]["semanticLiveTurnCoverage"] is False
    assert report["passed"] is False


def test_free_form_suite_contains_live_required_context_and_mixed_actions() -> None:
    cases = json.loads((ROOT / "group_formation_eval/live_replay_cases.json").read_text(encoding="utf-8"))["cases"]
    assert len(cases) >= 12
    assert len({case["category"] for case in cases}) >= 10
    assert all(3 <= len(case["turns"]) <= 6 for case in cases)
    assert all(any(turn.get("expect", {}).get("requireLiveLLM") for turn in case["turns"])
               for case in cases)
    assert any(case["category"] == "clarification_history_followup" for case in cases)
    contextual = next(case for case in cases if case["category"] == "clarification_history_followup")
    assert contextual["turns"][2]["expect"]["requireNoLLM"] is True
    assert contextual["turns"][3]["expect"]["requireLiveLLM"] is True


def test_deterministic_boundary_gate_rejects_unnecessary_interpreter_calls(tmp_path: Path) -> None:
    case = _cases()[0]
    case["turns"][0]["expect"]["requireNoLLM"] = True
    report = asyncio.run(evaluate_group_formation_replays(_service(tmp_path), [case], force_mock=True))
    assert report["metrics"]["deterministicBoundaryRate"] == 0
    assert report["qualityGates"]["deterministicBoundaryRate"] is False
    assert report["passed"] is False


def test_cli_case_id_selects_requested_case(tmp_path: Path) -> None:
    output = tmp_path / "selected.json"
    completed = subprocess.run([
        sys.executable, str(ROOT / "scripts/evaluate_group_formation.py"),
        "--multi-turn", "--force-mock", "--case-id", "support-dialogue-boundaries",
        "--output", str(output),
    ], cwd=ROOT, env=_mock_cli_environment(), capture_output=True, text=True,
       encoding="utf-8", errors="replace", check=False)
    assert completed.returncode == 0, completed.stdout + completed.stderr
    report = json.loads(output.read_text(encoding="utf-8"))
    assert [case["id"] for case in report["diagnostics"]] == ["support-dialogue-boundaries"]


def test_failed_model_recorder_unwraps_schema_error_without_exposing_input() -> None:
    class OutputSchema(BaseModel):
        max_agents: int

    class FailingProvider:
        async def interpret_request(self, **kwargs: Any) -> Any:
            try:
                OutputSchema.model_validate({"max_agents": "private-prompt-and-key-sk-test-secret"})
            except ValidationError as validation:
                wrapper = RuntimeError("do not log full provider response")
                wrapper.last_error = validation
                raise wrapper

    recorder = EvaluationInterpreterRecorder(FailingProvider())
    with pytest.raises(RuntimeError):
        asyncio.run(recorder.interpret_request(force_mock=True))
    record = recorder.calls[0]
    assert record["underlyingErrorType"] == "ValidationError"
    assert record["failureCategory"] == "structured_output_validation"
    assert record["validationErrors"][0]["location"] == ["max_agents"]
    assert "private-prompt" not in json.dumps(record)
    assert "sk-test-secret" not in json.dumps(record)


def test_cli_progress_keeps_stdout_a_single_json_document(tmp_path: Path) -> None:
    completed = subprocess.run([
        sys.executable, str(ROOT / "scripts/evaluate_group_formation.py"),
        "--multi-turn", "--force-mock", "--case-id", "support-dialogue-boundaries", "--progress",
    ], cwd=ROOT, env=_mock_cli_environment(), capture_output=True, text=True,
       encoding="utf-8", errors="replace", check=False)
    assert completed.returncode == 0, completed.stdout + completed.stderr
    assert json.loads(completed.stdout)["caseCount"] == 1
    events = [json.loads(line) for line in completed.stderr.splitlines() if line.strip()]
    assert events[-1]["completedCases"] == 1
    assert events[-1]["caseId"] == "support-dialogue-boundaries"
