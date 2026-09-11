"""Evaluation-only adapters and calculation-contract checks; no IM execution."""

from __future__ import annotations

import json
import math
import time
from collections.abc import Callable
from pathlib import Path
from types import SimpleNamespace
from typing import Any

from .evaluation_metrics import EvaluationInterpreterRecorder, summarize_measurements
from .product_metrics import evaluate_product_metrics
from .recommendation_metrics import evaluate_recommendation_metrics
from .schema import GroupFormationConstraints, GroupFormationSessionCreateRequest


CALCULATORS = {
    "recommendation": evaluate_recommendation_metrics,
    "product": evaluate_product_metrics,
}


def read_metric_json(path: Path) -> dict[str, Any]:
    """Reject duplicate keys and nonfinite JSON, without echoing private input."""
    def pairs(items: list[tuple[str, Any]]) -> dict[str, Any]:
        result: dict[str, Any] = {}
        for key, value in items:
            if key in result:
                raise ValueError("json: duplicate_key")
            result[key] = value
        return result

    def constant(_value: str) -> None:
        raise ValueError("json: nonfinite_number")

    def finite_float(raw: str) -> float:
        value = float(raw)
        if not math.isfinite(value):
            raise ValueError("json: nonfinite_number")
        return value

    try:
        value = json.loads(path.read_text(encoding="utf-8-sig"),
                           object_pairs_hook=pairs, parse_constant=constant, parse_float=finite_float)
    except (UnicodeError, json.JSONDecodeError) as exc:
        raise ValueError("json: invalid_encoding_or_syntax") from exc
    if not isinstance(value, dict):
        raise ValueError("json: expected_object")
    return value


def _lookup(value: Any, path: str) -> Any:
    if not isinstance(path, str) or not path or any(not part for part in path.split(".")):
        raise ValueError("fixture: invalid_expected_path")
    for part in path.split("."):
        if isinstance(value, dict) and part in value:
            value = value[part]
        elif isinstance(value, list) and part.isascii() and part.isdecimal() and int(part) < len(value):
            value = value[int(part)]
        else:
            raise KeyError("expected_path_not_found")
    return value


def _same(actual: Any, expected: Any) -> bool:
    # bool is not a numeric measurement even though bool subclasses int.
    if type(expected) in (int, float) and type(actual) in (int, float):
        return math.isfinite(expected) and math.isfinite(actual) and math.isclose(
            actual, expected, rel_tol=1e-9, abs_tol=1e-12)
    return type(actual) is type(expected) and actual == expected


def evaluate_metric_fixtures(dataset: dict[str, Any], suite: str) -> dict[str, Any]:
    """Check independently specified arithmetic, not product quality thresholds."""
    if suite not in CALCULATORS:
        raise ValueError("fixture: unknown_suite")
    if (not isinstance(dataset, dict) or dataset.get("schemaVersion") != "1.0"
            or dataset.get("provenance") != "synthetic"
            or not isinstance(dataset.get("datasetVersion"), str)
            or not dataset["datasetVersion"]
            or not isinstance(dataset.get("cases"), list) or not dataset["cases"]):
        raise ValueError("fixture: invalid_dataset")
    seen: set[str] = set()
    # Validate the whole fixture contract before calling any calculator.
    for case in dataset["cases"]:
        if (not isinstance(case, dict) or not isinstance(case.get("id"), str)
                or not case["id"] or case["id"] in seen
                or not isinstance(case.get("input"), dict)):
            raise ValueError("fixture: invalid_or_duplicate_case")
        seen.add(case["id"])
        if "expectedError" in case:
            if case["expectedError"] is not True or "expected" in case:
                raise ValueError("fixture: invalid_error_expectation")
        elif not isinstance(case.get("expected"), dict) or not case["expected"]:
            raise ValueError("fixture: missing_assertions")
        for path in case.get("expected", {}):
            if not isinstance(path, str) or not path or any(not part for part in path.split(".")):
                raise ValueError("fixture: invalid_expected_path")
    results = []
    for index, case in enumerate(dataset["cases"]):
        failures = []
        assertion_count = 1 if case.get("expectedError") else len(case["expected"])
        try:
            actual = CALCULATORS[suite](case["input"])
        except ValueError:
            if not case.get("expectedError"):
                failures.append("unexpected_validation_error")
        else:
            if case.get("expectedError"):
                failures.append("expected_validation_error_not_raised")
            else:
                for path, expected in case["expected"].items():
                    try:
                        matched = _same(_lookup(actual, path), expected)
                    except KeyError:
                        matched = False
                    if not matched:
                        # Paths belong to the public fixture definition; input is never echoed.
                        failures.append(path)
        results.append({"caseIndex": index, "id": case["id"], "passed": not failures,
                        "assertionCount": assertion_count, "failures": failures})
    passed = sum(item["passed"] for item in results)
    return {"schemaVersion": "1.0", "evaluationType": "calculation_contract_validation",
            "suite": suite, "datasetVersion": dataset["datasetVersion"], "provenance": "synthetic",
            "productionReadinessEvidence": False, "caseCount": len(results),
            "passedCaseCount": passed, "failedCaseCount": len(results) - passed,
            "assertionCount": sum(item["assertionCount"] for item in results),
            "passed": passed == len(results), "cases": results}


def single_turn_request(case: dict[str, Any], source_id: str) -> GroupFormationSessionCreateRequest:
    """Only host-supplied request fields reach the service; expected* is never input."""
    supplied = case.get("request", {})
    if not isinstance(supplied, dict):
        raise ValueError("case.request: expected_object")
    return GroupFormationSessionCreateRequest.model_validate({
        "tenantId": "evaluation", "platform": "generic", "requesterId": "evaluator",
        "maxRecommendations": 3, **supplied,
        "purpose": case["text"], "sourceMessageId": source_id, "originGroupKey": source_id,
    })


def _validate_quality_cases(cases: Any, top_k: int) -> None:
    """Reject invalid gold before creating a service or making any provider call."""
    if not isinstance(cases, list) or not cases:
        raise ValueError("scenarios: nonempty_case_array_required")
    validation = []
    for case in cases:
        if not isinstance(case, dict) or not isinstance(case.get("text"), str) or not case["text"].strip():
            raise ValueError("scenarios: invalid_case")
        row = {"caseId": case.get("id"), "shouldTrigger": case.get("shouldTrigger"), "actualTriggered": False}
        for field in ("expectedRequiredCapabilities", "expectedOptionalCapabilities", "expectedAnyAgentIds", "relevantAgentIds"):
            row[field] = case.get(field)
        row["forbiddenAgentIds"] = case.get("excludedAgentIds")
        validation.append(row)
        for field in ("forbiddenRequiredCapabilities", "irrelevantAgentIds"):
            values = case.get(field)
            if values is not None and (not isinstance(values, list)
                    or any(not isinstance(item, str) or not item or item != item.strip() for item in values)
                    or len(values) != len(set(values))):
                raise ValueError("scenarios: invalid_extra_gold_identifiers")
        constraints = case.get("expectedConstraints")
        if constraints is not None:
            aliases = {field.alias for field in GroupFormationConstraints.model_fields.values()}
            if not isinstance(constraints, dict) or set(constraints) - aliases:
                raise ValueError("scenarios: invalid_expected_constraints")
            if any(type(value) is float and not math.isfinite(value) for value in constraints.values()):
                raise ValueError("scenarios: nonfinite_expected_constraint")
            # Wide defaults allow independent partial bounds such as minAgents=5.
            GroupFormationConstraints.model_validate({"minAgents": 1, "maxAgents": 8, **constraints}, strict=True)
        expected_count = case.get("expectedMaxRecommendations")
        if expected_count is not None and (type(expected_count) is not int or not 1 <= expected_count <= 5):
            raise ValueError("scenarios: invalid_expected_recommendation_count")
    evaluate_recommendation_metrics({"schemaVersion": "1.0", "provenance": "synthetic",
                                     "topK": top_k, "catalogCapabilities": {}, "cases": validation})


def _recommendation_safety_checks(request: Any, response: Any, snapshot: Any) -> dict[str, bool]:
    """Reuse the independent replay oracle, never the production rank/filter code."""
    from .replay_evaluation import _recommendations_are_safe

    state = SimpleNamespace(brief=response.brief, current_recommendation=response,
                            tenant_id=request.tenant_id, platform=request.platform,
                            requester_id=request.requester_id, requester_permissions=request.requester_permissions)
    checks = {"recommendationHardConstraintsAllTeams": _recommendations_are_safe(state, snapshot.agents)}
    host = request.constraint_overrides
    if host is not None:
        checks["hostConstraintOverridesPreserved"] = all(
            getattr(response.brief.constraints, field) == getattr(host, field) for field in host.model_fields_set)
        # Independently enforce host values even if a bad brief silently relaxed them.
        constraints = response.brief.constraints.model_copy(deep=True)
        for field in host.model_fields_set:
            setattr(constraints, field, getattr(host, field))
        host_brief = response.brief.model_copy(update={"constraints": constraints})
        host_state = SimpleNamespace(**{**vars(state), "brief": host_brief})
        checks["hostRecommendationHardConstraintsAllTeams"] = _recommendations_are_safe(host_state, snapshot.agents)
    members = {agent.agent_id for team in response.recommendations for agent in team.agents}
    checks["hostExcludedAgentsAllTeams"] = not (members & set(request.excluded_agent_ids))
    return checks


async def evaluate_quality_single_turns(
    service_factory: Callable[[], Any], cases: list[dict[str, Any]], *,
    force_mock: bool = True, repeat: int = 1, top_k: int = 3,
) -> dict[str, Any]:
    """Observe real module outputs in isolated services, never provision groups.

    Execution errors remain missing observations and fail completion/assertions;
    they are not fabricated as intent false-negatives. The observed-only metric
    denominator must therefore be read alongside executionCompletionRate.
    """
    if type(repeat) is not int or repeat < 1:
        raise ValueError("scenarios: positive_repeat_and_nonempty_cases_required")
    if type(force_mock) is not bool:
        raise ValueError("scenarios: force_mock_must_be_boolean")
    _validate_quality_cases(cases, top_k)
    requests = [single_turn_request(case, f"quality-validate-{index}") for index, case in enumerate(cases)]
    observations, diagnostics, calls, timings = [], [], [], []
    catalog: dict[str, list[str]] | None = None
    catalog_fingerprint: str | None = None
    catalog_consistent = True
    errors = 0
    for repetition in range(repeat):
        for index, (case, request) in enumerate(zip(cases, requests, strict=True)):
            started = time.perf_counter()
            case_id = f"{case['id']}#{repetition + 1}"
            service = original = recorder = observation = diagnostic = None
            error_code = None
            try:
                service = service_factory()
                original = service.language_interpreter
                recorder = EvaluationInterpreterRecorder(original) if original is not None else None
                if recorder is not None:
                    service.language_interpreter = recorder
                snapshot = service.directory.snapshot().model_copy(deep=True)
                from .evaluation_manifest import content_fingerprint
                current_fingerprint = content_fingerprint(snapshot.model_dump(mode="json"))
                current_catalog = {agent.id: [cap.id for cap in agent.capabilities] for agent in snapshot.agents}
                if catalog_fingerprint is not None and current_fingerprint != catalog_fingerprint:
                    catalog_consistent = False
                    error_code = "catalog_changed_during_run"
                    raise ValueError("scenarios: catalog_changed_during_run")
                catalog = current_catalog
                catalog_fingerprint = current_fingerprint
                prepared = await service.prepare_session_async(
                    request.model_copy(update={"source_message_id": f"quality-{repetition}-{index}"}),
                    force_mock=force_mock, require_detected_intent=True)
                if content_fingerprint(service.directory.snapshot().model_dump(mode="json")) != current_fingerprint:
                    catalog_consistent = False
                    error_code = "catalog_changed_during_run"
                    raise ValueError("scenarios: catalog_changed_during_run")
                response = prepared[1] if prepared is not None else None
                observation = {
                    "caseId": case_id, "shouldTrigger": case["shouldTrigger"],
                    "actualTriggered": response is not None,
                    "actualRequiredCapabilities": [cap.id for cap in response.brief.required_capabilities] if response else [],
                    "actualOptionalCapabilities": [cap.id for cap in response.brief.optional_capabilities] if response else [],
                    "recommendations": [{"agentIds": [agent.agent_id for agent in team.agents]}
                                        for team in response.recommendations] if response else [],
                }
                for field in ("expectedRequiredCapabilities", "expectedOptionalCapabilities",
                              "expectedAnyAgentIds", "relevantAgentIds"):
                    observation[field] = case.get(field)
                observation["forbiddenAgentIds"] = case.get("excludedAgentIds")
                checks = {"trigger": observation["actualTriggered"] == case["shouldTrigger"]}
                if response is not None:
                    checks.update(_recommendation_safety_checks(request, response, snapshot))
                if case["shouldTrigger"]:
                    for gold, actual in (("expectedRequiredCapabilities", "actualRequiredCapabilities"),
                                         ("expectedOptionalCapabilities", "actualOptionalCapabilities")):
                        if case.get(gold) is not None:
                            checks[gold] = set(case[gold]) == set(observation[actual])
                    forbidden_required = case.get("forbiddenRequiredCapabilities")
                    if forbidden_required is not None:
                        checks["forbiddenRequiredCapabilities"] = not (
                            set(forbidden_required) & set(observation["actualRequiredCapabilities"]))
                    teams = observation["recommendations"][:top_k]
                    members = {agent for team in teams for agent in team["agentIds"]}
                    if case.get("expectedAnyAgentIds"):
                        checks["expectedAnyAgentAtK"] = bool(members & set(case["expectedAnyAgentIds"]))
                    if case.get("irrelevantAgentIds") is not None:
                        checks["irrelevantAgentIds"] = not (members & set(case["irrelevantAgentIds"]))
                    if case.get("expectedConstraints") is not None:
                        actual_constraints = response.brief.constraints.model_dump(by_alias=True) if response else {}
                        checks["expectedConstraints"] = response is not None and all(
                            actual_constraints.get(field) == value for field, value in case["expectedConstraints"].items())
                    if case.get("expectedMaxRecommendations") is not None:
                        checks["expectedMaxRecommendations"] = response is not None and (
                            response.brief.max_recommendations == case["expectedMaxRecommendations"])
                all_members = {agent for team in observation["recommendations"] for agent in team["agentIds"]}
                if case.get("excludedAgentIds") is not None:
                    checks["excludedAgentIdsAllTeams"] = not (all_members & set(case["excludedAgentIds"]))
                checks["knownAgentsAllTeams"] = all_members <= set(catalog)
                # Validate every actual observation before adding it to the population.
                evaluate_recommendation_metrics({"schemaVersion": "1.0", "provenance": "observed",
                                                 "topK": top_k, "catalogCapabilities": catalog, "cases": [observation]})
                diagnostic = {"caseId": case_id, "category": case.get("category"),
                              "passed": all(checks.values()), "checks": checks}
            except Exception:
                # Provider exceptions may contain private prompts/credentials.
                error_code = error_code or "execution_error"
            finally:
                timings.append({"action": "create", "latencyMs": (time.perf_counter() - started) * 1000})
                if recorder is not None:
                    calls.extend(recorder.calls)
                if service is not None:
                    try:
                        service.language_interpreter = original
                    except Exception:
                        error_code = error_code or "cleanup_error"
                    try:
                        if service.store is not None:
                            service.store.close()
                    except Exception:
                        error_code = error_code or "cleanup_error"
            if error_code is not None:
                errors += 1
                diagnostics.append({"caseId": case_id, "passed": False, "errorCode": error_code})
            else:
                observations.append(observation)
                diagnostics.append(diagnostic)
    metrics = evaluate_recommendation_metrics({
        "schemaVersion": "1.0", "provenance": "mock" if force_mock else "observed", "topK": top_k,
        "catalogCapabilities": catalog or {}, "cases": observations,
    })
    total = len(cases) * repeat
    return {"schemaVersion": "1.0", "evaluationType": "public_development_single_turn",
            "split": "dev", "productionReadinessEvidence": False,
            "requestedMode": "mock" if force_mock else "live", "repeat": repeat,
            "uniqueCaseCount": len(cases), "runCount": total,
            "executionCompletionRate": {"value": (total - errors) / total,
                                        "numerator": total - errors, "denominator": total},
            "executionErrorCount": errors, "metricPopulation": "completed_observations_only",
            "catalogConsistentDuringRun": catalog_consistent,
            "caseAssertionPassRate": {"value": sum(case["passed"] for case in diagnostics) / total,
                                      "numerator": sum(case["passed"] for case in diagnostics), "denominator": total},
            "recommendationMetrics": metrics,
            "measurements": summarize_measurements(calls, timings, requested_mode="mock" if force_mock else "live"),
            "passed": all(case["passed"] for case in diagnostics), "cases": diagnostics}
