from __future__ import annotations

from collections import Counter
from typing import Any

from .schema import GroupRecommendationRequest
from .service import GroupFormationService


def evaluate_group_formation_cases(
    service: GroupFormationService,
    cases: list[dict[str, Any]],
) -> dict[str, Any]:
    diagnostics: list[dict[str, Any]] = []
    intent_counts: Counter[str] = Counter()
    capability_hits = 0
    capability_total = 0
    agent_hits = 0
    agent_total = 0
    exclusion_violations = 0
    full_coverage_cases = 0
    recommendation_cases = 0

    for case in cases:
        text = str(case.get("text") or "")
        expected_trigger = bool(case.get("shouldTrigger"))
        intent = service.detect_intent(text)
        if intent.matched and expected_trigger:
            intent_counts["tp"] += 1
        elif intent.matched:
            intent_counts["fp"] += 1
        elif expected_trigger:
            intent_counts["fn"] += 1
        else:
            intent_counts["tn"] += 1
        diagnostic: dict[str, Any] = {
            "id": case.get("id"),
            "expectedTrigger": expected_trigger,
            "actualTrigger": intent.matched,
            "intentPassed": intent.matched == expected_trigger,
            "intentConfidence": intent.confidence,
            "detectedPurpose": intent.purpose,
            "reasonCodes": list(intent.reason_codes),
        }
        if not expected_trigger or not intent.matched:
            diagnostics.append(diagnostic)
            continue

        response = service.recommend(GroupRecommendationRequest(
            tenant_id=str(case.get("tenantId") or "evaluation"),
            platform=str(case.get("platform") or "generic"),
            purpose=intent.purpose,
            requester_id=str(case.get("requesterId") or "evaluator"),
            requester_permissions=[
                str(item) for item in case.get("requesterPermissions") or []
            ],
            max_recommendations=3,
        ))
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
        expected_any_agents = {
            str(item) for item in case.get("expectedAnyAgentIds") or []
        }
        if expected_any_agents:
            agent_total += 1
            if recommended_agents & expected_any_agents:
                agent_hits += 1
        excluded_agents = {
            str(item) for item in case.get("excludedAgentIds") or []
        }
        violations = sorted(recommended_agents & excluded_agents)
        exclusion_violations += len(violations)
        if response.recommendations:
            recommendation_cases += 1
            if response.recommendations[0].required_coverage == 1:
                full_coverage_cases += 1
        diagnostic.update({
            "status": response.status,
            "expectedCapabilities": sorted(expected_capabilities),
            "actualCapabilities": sorted(actual_capabilities),
            "recommendedAgentIds": sorted(recommended_agents),
            "excludedAgentViolations": violations,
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
        "fullCoverageRate": round(
            full_coverage_cases / recommendation_cases
            if recommendation_cases
            else 0,
            4,
        ),
        "excludedAgentViolations": exclusion_violations,
    }
    quality_gates = {
        "intentPrecision": metrics["intentPrecision"] >= 1,
        "intentRecall": metrics["intentRecall"] >= 1,
        "capabilityRecall": metrics["capabilityRecall"] >= 0.95,
        "agentRecallAt3": metrics["agentRecallAt3"] >= 0.9,
        "fullCoverageRate": metrics["fullCoverageRate"] >= 0.85,
        "excludedAgentViolations": exclusion_violations == 0,
    }
    return {
        "schemaVersion": "1.1",
        "caseCount": len(cases),
        "passed": all(quality_gates.values()),
        "qualityGates": quality_gates,
        "metrics": metrics,
        "intentConfusion": dict(intent_counts),
        "diagnostics": diagnostics,
    }
