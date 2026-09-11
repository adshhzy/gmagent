from __future__ import annotations

from collections import Counter
from collections.abc import Callable
from typing import Any
import time

from .evaluation_metrics import EvaluationInterpreterRecorder, summarize_measurements
from .recommender import agent_hard_filter_reason
from .retrieval import capability_retrieval_diagnostics, capability_match_score, select_candidate_agents
from .schema import (
    GroupFormationSessionCreateRequest,
    GroupRecommendationRequest,
    GroupRecommendationResponse,
    TeamRecommendation,
)
from .service import GroupFormationService


RecommendationProvider = Callable[
    [int, GroupRecommendationRequest],
    GroupRecommendationResponse,
]


def evaluate_group_formation_cases(
    service: GroupFormationService,
    cases: list[dict[str, Any]],
) -> dict[str, Any]:
    measurements: list[dict[str, Any]] = []

    def recommend(_index: int, request: GroupRecommendationRequest) -> GroupRecommendationResponse:
        started = time.perf_counter()
        response = service.recommend(request)
        measurements.append({
            "action": "recommend", "latencyMs": round((time.perf_counter() - started) * 1000, 2),
        })
        return response

    result = _evaluate_cases(
        service,
        cases,
        recommendation_provider=recommend,
        evaluation_mode="deterministic",
    )
    result["evaluationType"] = "single_turn"
    result["baselineKind"] = "deterministic"
    result["measurements"] = summarize_measurements([], measurements, requested_mode="deterministic")
    return result


async def evaluate_group_formation_cases_async(
    service: GroupFormationService,
    cases: list[dict[str, Any]],
    *,
    force_mock: bool = False,
) -> dict[str, Any]:
    """Evaluate the golden set through the structured-LLM request path."""
    responses: dict[int, GroupRecommendationResponse] = {}
    actual_triggers: dict[int, bool] = {}
    original = service.language_interpreter
    recorder = EvaluationInterpreterRecorder(original) if original is not None else None
    measurements: list[dict[str, Any]] = []
    if recorder is not None:
        service.language_interpreter = recorder  # type: ignore[assignment]
    try:
        for index, case in enumerate(cases):
            started = time.perf_counter()
            text = str(case.get("text") or "")
            request = _session_request_for_case(case, text, index)
            prepared = await service.prepare_session_async(
                request,
                force_mock=force_mock,
                require_detected_intent=True,
            )
            actual_triggers[index] = prepared is not None
            if prepared is not None:
                responses[index] = prepared[1]
            measurements.append({
                "action": "create",
                "latencyMs": round((time.perf_counter() - started) * 1000, 2),
                "stageLatencyMs": (
                    getattr(prepared[1].brief.interpretation_trace, "stage_latency_ms", {})
                    if prepared is not None else {}
                ),
            })
    finally:
        service.language_interpreter = original
    result = _evaluate_cases(
        service,
        cases,
        recommendation_provider=lambda index, _request: responses[index],
        evaluation_mode="structured_llm",
        actual_triggers=actual_triggers,
    )
    result["evaluationType"] = "single_turn"
    result["baselineKind"] = "mock_development" if force_mock else "live_model"
    result["measurements"] = summarize_measurements(
        recorder.calls if recorder else [], measurements,
        requested_mode="mock" if force_mock else "live",
    )
    if not force_mock:
        coverage = result["measurements"]["liveInitialRequestCoverage"]
        result["qualityGates"]["liveInitialRequestCoverage"] = (
            coverage is not None and coverage >= 0.95
        )
        result["passed"] = all(result["qualityGates"].values())
    return result


def _evaluate_cases(
    service: GroupFormationService,
    cases: list[dict[str, Any]],
    *,
    recommendation_provider: RecommendationProvider,
    evaluation_mode: str,
    actual_triggers: dict[int, bool] | None = None,
) -> dict[str, Any]:
    diagnostics: list[dict[str, Any]] = []
    intent_counts: Counter[str] = Counter()
    capability_hits = 0
    capability_total = 0
    agent_hits = 0
    agent_total = 0
    top_team_agent_hits = 0
    top_team_agent_total = 0
    precision_hits = 0
    precision_total = 0
    exclusion_violations = 0
    irrelevant_agent_violations = 0
    dominated_recommendations = 0
    full_coverage_cases = 0
    recommendation_cases = 0
    recommendation_count = 0
    recommended_team_members = 0
    structured_llm_cases = 0
    llm_fallback_cases = 0
    candidate_recall_misses = 0
    unavailable_capabilities = 0
    policy_unavailable_capabilities = 0

    for index, case in enumerate(cases):
        text = str(case.get("text") or "")
        expected_trigger = bool(case.get("shouldTrigger"))
        intent = service.detect_intent(text)
        actual_trigger = (
            actual_triggers[index]
            if actual_triggers is not None
            else intent.matched
        )
        if actual_trigger and expected_trigger:
            intent_counts["tp"] += 1
        elif actual_trigger:
            intent_counts["fp"] += 1
        elif expected_trigger:
            intent_counts["fn"] += 1
        else:
            intent_counts["tn"] += 1
        diagnostic: dict[str, Any] = {
            "id": case.get("id"),
            "expectedTrigger": expected_trigger,
            "actualTrigger": actual_trigger,
            "intentPassed": actual_trigger == expected_trigger,
            "intentConfidence": intent.confidence,
            "detectedPurpose": intent.purpose,
            "reasonCodes": list(intent.reason_codes),
            "triggerPath": evaluation_mode,
        }
        if not expected_trigger or not actual_trigger:
            diagnostics.append(diagnostic)
            continue

        response = recommendation_provider(
            index,
            _request_for_case(case, intent.purpose),
        )
        trace_mode = response.brief.interpretation_trace.mode
        if trace_mode == "structured_llm":
            structured_llm_cases += 1
        elif trace_mode == "deterministic_fallback":
            llm_fallback_cases += 1

        actual_capabilities = {
            item.id for item in response.brief.required_capabilities
        }
        expected_capabilities = {
            str(item) for item in case.get("expectedRequiredCapabilities") or []
        }
        capability_hits += len(expected_capabilities & actual_capabilities)
        capability_total += len(expected_capabilities)

        recommended_agents = {
            agent.agent_id
            for team in response.recommendations
            for agent in team.agents
        }
        top_team_agents = (
            {item.agent_id for item in response.recommendations[0].agents}
            if response.recommendations
            else set()
        )
        expected_any_agents = {
            str(item) for item in case.get("expectedAnyAgentIds") or []
        }
        if expected_any_agents:
            agent_total += 1
            top_team_agent_total += 1
            if recommended_agents & expected_any_agents:
                agent_hits += 1
            if top_team_agents & expected_any_agents:
                top_team_agent_hits += 1

        relevant_agents = {
            str(item) for item in case.get("relevantAgentIds") or []
        }
        if relevant_agents:
            precision_hits += len(recommended_agents & relevant_agents)
            precision_total += len(recommended_agents)

        excluded_agents = {
            str(item) for item in case.get("excludedAgentIds") or []
        }
        violations = sorted(recommended_agents & excluded_agents)
        exclusion_violations += len(violations)
        irrelevant_agents = {
            str(item) for item in case.get("irrelevantAgentIds") or []
        }
        irrelevant_violations = sorted(recommended_agents & irrelevant_agents)
        irrelevant_agent_violations += len(irrelevant_violations)
        case_dominated = _count_dominated(response.recommendations)
        dominated_recommendations += case_dominated
        request = _request_for_case(case, intent.purpose)
        snapshot = service.directory.snapshot()
        eligible = [agent for agent in snapshot.agents if not agent_hard_filter_reason(
            agent, response.brief, tenant_id=request.tenant_id, platform=request.platform,
            requester_id=request.requester_id, requester_permissions=request.requester_permissions,
        )]
        retrieval = capability_retrieval_diagnostics(
            eligible, select_candidate_agents(eligible, response.brief), response.brief,
        )
        for capability in retrieval:
            if capability["status"] == "retrieval_miss":
                candidate_recall_misses += 1
            elif capability["status"] == "unavailable":
                directory_has_capability = any(
                    capability_match_score(agent, str(capability["capabilityId"])) > 0
                    for agent in snapshot.agents
                )
                capability["status"] = "policy_unavailable" if directory_has_capability else "catalog_missing"
                policy_unavailable_capabilities += int(directory_has_capability)
                unavailable_capabilities += int(not directory_has_capability)

        if response.recommendations:
            recommendation_cases += 1
            recommendation_count += len(response.recommendations)
            recommended_team_members += sum(
                len(item.agents) for item in response.recommendations
            )
            if response.recommendations[0].required_coverage == 1:
                full_coverage_cases += 1
        diagnostic.update({
            "status": response.status,
            "evaluationMode": evaluation_mode,
            "interpretationMode": trace_mode,
            "expectedCapabilities": sorted(expected_capabilities),
            "actualCapabilities": sorted(actual_capabilities),
            "recommendedAgentIds": sorted(recommended_agents),
            "topTeamAgentIds": sorted(top_team_agents),
            "relevantAgentIds": sorted(relevant_agents),
            "agentPrecision": (
                round(
                    len(recommended_agents & relevant_agents)
                    / len(recommended_agents),
                    4,
                )
                if relevant_agents and recommended_agents
                else None
            ),
            "excludedAgentViolations": violations,
            "irrelevantAgentViolations": irrelevant_violations,
            "dominatedRecommendations": case_dominated,
            "capabilityRetrieval": retrieval,
            "requiredCoverage": (
                response.recommendations[0].required_coverage
                if response.recommendations
                else 0
            ),
        })
        diagnostics.append(diagnostic)

    tp = intent_counts["tp"]
    fp = intent_counts["fp"]
    fn = intent_counts["fn"]
    precision = tp / (tp + fp) if tp + fp else 1
    recall = tp / (tp + fn) if tp + fn else 1
    llm_attempted_cases = structured_llm_cases + llm_fallback_cases
    metrics = {
        "intentPrecision": round(precision, 4),
        "intentRecall": round(recall, 4),
        "capabilityRecall": round(
            capability_hits / capability_total if capability_total else 1,
            4,
        ),
        "agentRecallAt3": round(
            agent_hits / agent_total if agent_total else 1,
            4,
        ),
        "topTeamExpectedAgentHitRate": round(
            top_team_agent_hits / top_team_agent_total
            if top_team_agent_total
            else 1,
            4,
        ),
        "agentPrecisionAt3": round(
            precision_hits / precision_total if precision_total else 1,
            4,
        ),
        "fullCoverageRate": round(
            full_coverage_cases / recommendation_cases
            if recommendation_cases
            else 0,
            4,
        ),
        "averageRecommendationCount": round(
            recommendation_count / recommendation_cases
            if recommendation_cases
            else 0,
            4,
        ),
        "averageTeamSize": round(
            recommended_team_members / recommendation_count
            if recommendation_count
            else 0,
            4,
        ),
        "excludedAgentViolations": exclusion_violations,
        "irrelevantAgentViolations": irrelevant_agent_violations,
        "dominatedRecommendations": dominated_recommendations,
        "candidateRecallMisses": candidate_recall_misses,
        "catalogMissingCapabilities": unavailable_capabilities,
        "policyUnavailableCapabilities": policy_unavailable_capabilities,
        "structuredLLMCoverage": round(
            structured_llm_cases / recommendation_cases
            if recommendation_cases
            else 0,
            4,
        ),
        "llmFallbackRate": round(
            llm_fallback_cases / llm_attempted_cases
            if llm_attempted_cases
            else 0,
            4,
        ),
    }
    quality_gates = {
        "intentPrecision": metrics["intentPrecision"] >= 1,
        "intentRecall": metrics["intentRecall"] >= 1,
        "capabilityRecall": metrics["capabilityRecall"] >= 0.95,
        "agentRecallAt3": metrics["agentRecallAt3"] >= 0.9,
        "topTeamExpectedAgentHitRate": (
            metrics["topTeamExpectedAgentHitRate"] >= 0.9
        ),
        "agentPrecisionAt3": metrics["agentPrecisionAt3"] >= 0.9,
        "fullCoverageRate": metrics["fullCoverageRate"] >= 0.85,
        "excludedAgentViolations": exclusion_violations == 0,
        "irrelevantAgentViolations": irrelevant_agent_violations == 0,
        "dominatedRecommendations": dominated_recommendations == 0,
        "candidateRecallMisses": candidate_recall_misses == 0,
    }
    if evaluation_mode == "structured_llm":
        quality_gates["structuredLLMCoverage"] = (
            metrics["structuredLLMCoverage"] >= 0.95
        )
        quality_gates["llmFallbackRate"] = metrics["llmFallbackRate"] <= 0.05
    return {
        "schemaVersion": "1.2",
        "evaluationMode": evaluation_mode,
        "caseCount": len(cases),
        "passed": all(quality_gates.values()),
        "qualityGates": quality_gates,
        "metrics": metrics,
        "intentConfusion": dict(intent_counts),
        "diagnostics": diagnostics,
    }


def _request_for_case(
    case: dict[str, Any],
    purpose: str,
) -> GroupRecommendationRequest:
    return GroupRecommendationRequest(
        tenant_id=str(case.get("tenantId") or "evaluation"),
        platform=str(case.get("platform") or "generic"),
        purpose=purpose,
        requester_id=str(case.get("requesterId") or "evaluator"),
        requester_permissions=[
            str(item) for item in case.get("requesterPermissions") or []
        ],
        max_recommendations=3,
    )


def _session_request_for_case(
    case: dict[str, Any],
    purpose: str,
    index: int,
) -> GroupFormationSessionCreateRequest:
    base = _request_for_case(case, purpose)
    return GroupFormationSessionCreateRequest.model_validate({
        **base.model_dump(by_alias=True),
        "originGroupKey": "group-formation-evaluation",
        "sourceMessageId": f"evaluation-{index}",
    })


def _count_dominated(teams: list[TeamRecommendation]) -> int:
    return sum(
        1
        for candidate in teams
        if any(
            other.id != candidate.id and _dominates(other, candidate)
            for other in teams
        )
    )


def _dominates(
    left: TeamRecommendation,
    right: TeamRecommendation,
) -> bool:
    coverage_contains = (
        set(left.covered_required_capabilities)
        >= set(right.covered_required_capabilities)
        and set(left.covered_optional_capabilities)
        >= set(right.covered_optional_capabilities)
    )
    if not coverage_contains:
        return False
    return (
        left.score >= right.score
        and left.estimated_cost <= right.estimated_cost
        and len(left.agents) <= len(right.agents)
        and (
            left.score > right.score
            or left.estimated_cost < right.estimated_cost
            or len(left.agents) < len(right.agents)
        )
    )
