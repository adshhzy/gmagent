from __future__ import annotations

import asyncio
import copy
import importlib.util
import json
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

from gmagent.group_formation.metric_evaluation import (
    evaluate_metric_fixtures, evaluate_quality_single_turns, read_metric_json, single_turn_request,
)
from gmagent.group_formation.schema import AgentDirectorySnapshot, DirectoryAgent, GroupBrief

ROOT = Path(__file__).resolve().parent.parent
CLI = ROOT / "scripts/evaluate_group_formation_metrics.py"


def _fixture():
    return read_metric_json(ROOT / "group_formation_eval/recommendation_metric_cases_v1.json")


@pytest.mark.parametrize("suite", ["recommendation", "product"])
def test_builtin_calculation_fixtures(suite):
    result = evaluate_metric_fixtures(read_metric_json(
        ROOT / f"group_formation_eval/{suite}_metric_cases_v1.json"), suite)
    assert result["passed"] is True
    assert result["caseCount"] >= 16
    assert result["assertionCount"] >= result["caseCount"]
    assert result["productionReadinessEvidence"] is False


@pytest.mark.parametrize("mutation", [
    lambda data: data.update(cases=[]),
    lambda data: data["cases"].append(copy.deepcopy(data["cases"][0])),
    lambda data: data["cases"][0].update(expected={}),
    lambda data: data["cases"][0].update(expectedError=False),
    lambda data: data["cases"][0].update(expectedError=True),
    lambda data: data["cases"][0].update(expected={"metrics..value": 0}),
])
def test_bad_fixture_contract_rejected(mutation):
    data = _fixture()
    mutation(data)
    with pytest.raises(ValueError):
        evaluate_metric_fixtures(data, "recommendation")


def test_wrong_expected_number_missing_path_and_bool_are_failures():
    data = _fixture()
    data["cases"] = data["cases"][:1]
    data["cases"][0]["expected"] = {
        "metrics.triggerAccuracy.value": False,
        "metrics.triggerAccuracy.numerator": 999,
        "not.a.real.path": None,
    }
    result = evaluate_metric_fixtures(data, "recommendation")
    assert result["failedCaseCount"] == 1
    assert len(result["cases"][0]["failures"]) == 3


@pytest.mark.parametrize("content", ['{"a":1,"a":2}', '{"secret":NaN}', '{"secret":1e400}', '{"secret":-1e400}', '[1]', '{"private":"unterminated}'])
def test_json_read_errors_do_not_echo_input(tmp_path, content):
    path = tmp_path / "input.json"
    path.write_text(content, encoding="utf-8")
    with pytest.raises(ValueError) as caught:
        read_metric_json(path)
    assert "secret" not in str(caught.value)
    assert "private" not in str(caught.value)


def test_request_respects_host_constraints_without_gold_injection():
    case = {"text": "请组一个分析群", "expectedRequiredCapabilities": ["gold_only"],
            "request": {"constraintOverrides": {"maxAgents": 2},
                        "requesterPermissions": ["demo_permission"], "maxRecommendations": 5}}
    request = single_turn_request(case, "test-source")
    assert request.required_capability_ids == []
    assert request.constraint_overrides.max_agents == 2
    assert request.requester_permissions == ["demo_permission"]
    assert request.max_recommendations == 5
    assert "gold_only" not in request.model_dump_json()


def _fake_service(*, error=False, trigger=False):
    snapshot = AgentDirectorySnapshot(version="test-1", agents=[DirectoryAgent(
        id="agent-data", display_name="Data", capabilities=[{"id": "data_analysis", "name": "Data"}])])
    response = SimpleNamespace(
        brief=GroupBrief(goal="数据分析", required_capabilities=[{"id": "data_analysis"}]),
        recommendations=[SimpleNamespace(agents=[SimpleNamespace(agent_id="agent-data")])])
    return SimpleNamespace(
        language_interpreter=None,
        directory=SimpleNamespace(snapshot=lambda: snapshot),
        store=SimpleNamespace(close=Mock()),
        prepare_session_async=AsyncMock(side_effect=RuntimeError("secret-credential") if error else None,
                                       return_value=(None, response) if trigger else None))


def test_execution_error_is_missing_observation_not_fake_trigger_false():
    services = []
    def factory():
        service = _fake_service(error=len(services) == 0)
        services.append(service)
        return service
    result = asyncio.run(evaluate_quality_single_turns(factory, [
        {"id": "a", "text": "建一个分析群", "shouldTrigger": True},
        {"id": "b", "text": "这不是建群", "shouldTrigger": False},
    ]))
    assert result["executionCompletionRate"]["value"] == 0.5
    assert result["executionErrorCount"] == 1
    assert result["recommendationMetrics"]["caseCount"] == 1
    assert result["recommendationMetrics"]["triggerConfusion"]["falseNegative"] == 0
    assert result["passed"] is False
    assert "secret-credential" not in json.dumps(result)
    assert all(service.store.close.call_count == 1 for service in services)


def test_repeat_isolates_service_and_records_capabilities():
    services = []
    def factory():
        service = _fake_service(trigger=True)
        services.append(service)
        return service
    result = asyncio.run(evaluate_quality_single_turns(factory, [{
        "id": "a", "text": "建一个分析群", "shouldTrigger": True,
        "expectedRequiredCapabilities": ["data_analysis"], "expectedOptionalCapabilities": [],
        "forbiddenRequiredCapabilities": ["review"], "expectedAnyAgentIds": ["agent-data"],
    }], repeat=2))
    assert result["runCount"] == len(services) == 2
    assert result["passed"] is True
    assert result["recommendationMetrics"]["metrics"]["requiredCapabilityRecall"]["value"] == 1
    assert result["productionReadinessEvidence"] is False
    assert len({item["caseId"] for item in result["cases"]}) == 2


def test_cli_fixtures_and_utf8_report(tmp_path):
    output = tmp_path / "报告.json"
    result = subprocess.run([sys.executable, str(CLI), "fixtures", "--output", str(output)],
                            cwd=ROOT, capture_output=True, encoding="utf-8")
    assert result.returncode == 0, result.stderr
    report = json.loads(output.read_text(encoding="utf-8"))
    assert report["passed"] is True
    assert report["caseCount"] == 56
    assert json.loads(result.stdout) == report


def test_cli_import_is_non_mutating_and_rejects_input_overwrite(tmp_path):
    spec = importlib.util.spec_from_file_location("formation_metrics_cli_under_test", CLI)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    source = tmp_path / "events.json"
    source.write_text("{}", encoding="utf-8")
    assert module.main(["product", "--input", str(source), "--output", str(source)]) == 2
    assert source.read_text(encoding="utf-8") == "{}"


@pytest.mark.parametrize("args", [
    ["scenarios", "--mode", "mock", "--env-file", "private.env"],
    ["scenarios", "--repeat", "0"],
    ["scenarios", "--top-k", "101"],
])
def test_cli_rejects_unsafe_or_invalid_flags(args):
    result = subprocess.run([sys.executable, str(CLI), *args], cwd=ROOT, capture_output=True)
    assert result.returncode == 2


def test_cli_calculator_success_does_not_claim_quality_acceptance(tmp_path):
    payload = _fixture()["cases"][0]["input"]
    source = tmp_path / "observations.json"
    source.write_text(json.dumps(payload), encoding="utf-8")
    result = subprocess.run([sys.executable, str(CLI), "recommendation", "--input", str(source)],
                            cwd=ROOT, capture_output=True, encoding="utf-8")
    assert result.returncode == 0
    report = json.loads(result.stdout)
    assert "passed" not in report
    assert report["productionReadinessEvidence"] is False


def _quality_case(**changes):
    return {"id": "case-a", "text": "请组建一个数据分析群", "shouldTrigger": True,
            "expectedRequiredCapabilities": ["data_analysis"], **changes}


@pytest.mark.parametrize("changes", [
    {"shouldTrigger": "true"},
    {"expectedRequiredCapabilities": ["data_analysis", "data_analysis"]},
    {"expectedOptionalCapabilities": ["data_analysis"]},
    {"irrelevantAgentIds": [True]},
    {"forbiddenRequiredCapabilities": "review"},
    {"expectedConstraints": {"maxAgents": True}},
    {"expectedConstraints": {"maxAgents": 9}},
    {"expectedConstraints": {"maxEstimatedCost": float("inf")}},
    {"expectedConstraints": {"unknown": 3}},
    {"expectedMaxRecommendations": True},
    {"expectedMaxRecommendations": 6},
])
def test_gold_is_strictly_validated_before_any_service_creation(changes):
    factory = Mock()
    with pytest.raises(ValueError):
        asyncio.run(evaluate_quality_single_turns(factory, [_quality_case(**changes)]))
    factory.assert_not_called()


def test_factory_failure_is_sanitized_and_other_cases_continue():
    service = _fake_service(trigger=True)
    factory = Mock(side_effect=[RuntimeError("factory-private-key"), service])
    report = asyncio.run(evaluate_quality_single_turns(factory, [
        _quality_case(), _quality_case(id="case-b")]))
    assert report["executionErrorCount"] == 1
    assert report["recommendationMetrics"]["caseCount"] == 1
    assert report["passed"] is False
    assert "factory-private-key" not in json.dumps(report)
    service.store.close.assert_called_once()


def test_cleanup_failure_excludes_the_observation_atomically():
    service = _fake_service(trigger=True)
    service.store.close.side_effect = RuntimeError("cleanup-private-key")
    report = asyncio.run(evaluate_quality_single_turns(lambda: service, [_quality_case()]))
    assert report["executionErrorCount"] == 1
    assert report["executionCompletionRate"]["value"] == 0
    assert report["recommendationMetrics"]["caseCount"] == 0
    assert report["cases"][0]["errorCode"] == "cleanup_error"
    assert "cleanup-private-key" not in json.dumps(report)


def test_invalid_actual_output_does_not_pollute_completed_population():
    service = _fake_service(trigger=True)
    response = service.prepare_session_async.return_value[1]
    response.brief.required_capabilities.append(response.brief.required_capabilities[0])
    report = asyncio.run(evaluate_quality_single_turns(lambda: service, [_quality_case()]))
    assert report["executionErrorCount"] == 1
    assert report["recommendationMetrics"]["caseCount"] == 0


def test_catalogue_security_drift_is_not_silently_pooled():
    first, changed = _fake_service(trigger=True), _fake_service(trigger=True)
    # The IDs/capabilities are unchanged: the full snapshot must be compared.
    changed.directory.snapshot().agents[0].security.requires_network_access = True
    report = asyncio.run(evaluate_quality_single_turns(Mock(side_effect=[first, changed]), [
        _quality_case(), _quality_case(id="case-b")]))
    assert report["catalogConsistentDuringRun"] is False
    assert report["executionErrorCount"] == 1
    assert report["cases"][1]["errorCode"] == "catalog_changed_during_run"
    assert report["recommendationMetrics"]["caseCount"] == 1
    assert report["passed"] is False


def test_catalogue_change_inside_provider_call_is_an_execution_failure():
    service = _fake_service(trigger=True)
    prepared = service.prepare_session_async.return_value
    async def change_catalogue(*args, **kwargs):
        service.directory.snapshot().agents[0].pricing.estimated_cost_per_run = 999
        return prepared
    service.prepare_session_async.side_effect = change_catalogue
    report = asyncio.run(evaluate_quality_single_turns(lambda: service, [_quality_case()]))
    assert report["catalogConsistentDuringRun"] is False
    assert report["executionErrorCount"] == 1
    assert report["recommendationMetrics"]["caseCount"] == 0
    assert report["passed"] is False


@pytest.mark.parametrize("security_change", [
    {"required_permissions": ["admin"]},
    {"tenant_scopes": ["other-tenant"]},
    {"status": "disabled"},
])
def test_independent_output_safety_checks_permissions_scope_and_status(security_change):
    service = _fake_service(trigger=True)
    agent = service.directory.snapshot().agents[0]
    for field, value in security_change.items():
        setattr(agent, field, value)
    report = asyncio.run(evaluate_quality_single_turns(lambda: service, [_quality_case()]))
    assert report["executionErrorCount"] == 0
    assert report["cases"][0]["checks"]["recommendationHardConstraintsAllTeams"] is False
    assert report["passed"] is False


def test_host_budget_cannot_be_relaxed_in_brief_or_faked_by_team_cost():
    service = _fake_service(trigger=True)
    service.directory.snapshot().agents[0].pricing.estimated_cost_per_run = 10
    response = service.prepare_session_async.return_value[1]
    response.recommendations[0].estimated_cost = 0
    report = asyncio.run(evaluate_quality_single_turns(lambda: service, [_quality_case(
        request={"constraintOverrides": {"maxEstimatedCost": 4}})]))
    checks = report["cases"][0]["checks"]
    assert checks["hostConstraintOverridesPreserved"] is False
    assert checks["hostRecommendationHardConstraintsAllTeams"] is False
    assert report["passed"] is False


def test_host_network_constraint_is_checked_against_catalogue():
    service = _fake_service(trigger=True)
    service.directory.snapshot().agents[0].security.requires_network_access = True
    report = asyncio.run(evaluate_quality_single_turns(lambda: service, [_quality_case(
        request={"constraintOverrides": {"networkAccess": "forbidden"}})]))
    assert report["cases"][0]["checks"]["hostRecommendationHardConstraintsAllTeams"] is False
    assert report["passed"] is False


def test_gold_constraints_are_assertions_and_never_injected_into_request():
    service = _fake_service(trigger=True)
    case = _quality_case(expectedConstraints={"maxAgents": 2}, expectedMaxRecommendations=4)
    report = asyncio.run(evaluate_quality_single_turns(lambda: service, [case]))
    supplied = service.prepare_session_async.call_args.args[0]
    assert supplied.constraint_overrides is None
    assert supplied.max_recommendations == 3
    assert report["cases"][0]["checks"]["expectedConstraints"] is False
    assert report["cases"][0]["checks"]["expectedMaxRecommendations"] is False


def test_live_requested_mode_is_not_a_claim_of_live_observation():
    service = _fake_service(trigger=True)
    report = asyncio.run(evaluate_quality_single_turns(lambda: service, [_quality_case()], force_mock=False))
    assert report["requestedMode"] == "live"
    assert report["recommendationMetrics"]["provenance"] == "observed"
    assert report["measurements"]["realLLMInvocationCount"] == 0
    assert report["productionReadinessEvidence"] is False
