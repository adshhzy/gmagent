from __future__ import annotations

import asyncio
import time
from collections import Counter
from collections.abc import Callable
from typing import Any
from uuid import uuid4

from .evaluation_metrics import EvaluationInterpreterRecorder, summarize_measurements
from .evaluation_quality import replay_quality_summary
from .feedback_diagnostics import sanitize_feedback_reason
from .schema import (
    GroupFormationFeedbackRequest,
    GroupFormationSelectionRequest,
    GroupFormationSession,
    GroupFormationSessionCreateRequest,
)
from .service import GroupFormationService


async def evaluate_group_formation_replays(
    service: GroupFormationService,
    cases: list[dict[str, Any]],
    *,
    force_mock: bool = False,
    repeat: int = 1,
    progress: Callable[[dict[str, Any]], None] | None = None,
) -> dict[str, Any]:
    """Replay persisted sessions through the independent service APIs.

    This deliberately never calls a provisioning adapter. Confirmation tests
    the dialogue decision only; external execution belongs to adapter tests.
    The caller must bind an isolated store (the CLI uses temporary SQLite).
    """
    if repeat < 1:
        raise ValueError("repeat must be positive")
    _validate_cases(cases)
    original_interpreter = service.language_interpreter
    recorder = (
        EvaluationInterpreterRecorder(original_interpreter)
        if original_interpreter is not None else None
    )
    if recorder is not None:
        service.language_interpreter = recorder  # type: ignore[assignment]
    diagnostics: list[dict[str, Any]] = []
    measurements: list[dict[str, Any]] = []
    checks: Counter[str] = Counter()
    run_id = uuid4().hex
    try:
        for repetition in range(repeat):
            for case in cases:
                session: GroupFormationSession | None = None
                turn_results: list[dict[str, Any]] = []
                for index, turn in enumerate(case["turns"]):
                    started = time.perf_counter()
                    action = turn["action"]
                    before = _semantic_state(session) if session is not None else None
                    before_session = session.model_dump(by_alias=True) if session else {}
                    previous_recommendation_revision = session.recommendation_revision if session else None
                    call_start = len(recorder.calls) if recorder else 0
                    failures: list[str] = []
                    stage_latencies: dict[str, Any] = {}
                    kind = action
                    content = ""
                    feedback_decision_reason = None
                    source_id = f"replay-{run_id}-{repetition}-{case['id']}-{index}"
                    try:
                        if action == "create":
                            request = {
                                "tenantId": "evaluation", "platform": "generic",
                                "requesterId": "evaluator", "originGroupKey": source_id,
                                **case.get("request", {}), **turn.get("request", {}),
                                "purpose": turn["text"], "sourceMessageId": source_id,
                            }
                            session = await service.create_session_async(
                                GroupFormationSessionCreateRequest.model_validate(request),
                                force_mock=force_mock,
                            )
                            stage_latencies = getattr(
                                session.brief.interpretation_trace, "stage_latency_ms", {},
                            )
                        elif session is None:
                            raise RuntimeError("previous_create_failed")
                        elif action == "select":
                            position = int(turn.get("recommendationIndex", 0))
                            team = session.current_recommendation.recommendations[position]
                            session = service.select_recommendation(
                                session.id,
                                GroupFormationSelectionRequest(
                                    expected_revision=session.revision,
                                    recommendation_id=team.id,
                                    actor_id=session.requester_id,
                                    source_message_id=source_id,
                                ),
                            )
                            kind = "selected"
                        else:
                            response = await service.respond_to_feedback_async(
                                session.id,
                                GroupFormationFeedbackRequest(
                                    expected_revision=session.revision, text=turn["text"],
                                    actor_id=session.requester_id,
                                    source_message_id=source_id,
                                ),
                                force_mock=force_mock,
                            )
                            session, kind, content = response.session, response.kind, response.content
                            stage_latencies = response.interpretation_trace.stage_latency_ms
                            feedback_decision_reason = sanitize_feedback_reason(
                                response.interpretation_trace.feedback_decision_reason)
                        checks["completed"] += 1
                    except Exception as exc:
                        # Arbitrary exception strings may embed provider output
                        # or credentials. Interpreter records contain safe types
                        # and schema locations; do not duplicate raw exceptions.
                        failures.append(f"execution:{type(exc).__name__}")
                        kind = "error"
                    checks["turns"] += 1
                    elapsed = round((time.perf_counter() - started) * 1000, 2)
                    after_session = session.model_dump(by_alias=True) if session else {}
                    expected = turn.get("expect", {})
                    measurements.append({
                        "action": action, "latencyMs": elapsed,
                        "stageLatencyMs": stage_latencies,
                        # Actual generation is separate from intended operations:
                        # failed/clarified updates cannot dilute generation p95.
                        "recommendationRelevant": kind != "error" and session is not None
                        and previous_recommendation_revision != session.recommendation_revision,
                        "recommendationRequested": action == "create"
                        or expected.get("kind") == "updated"
                        or (session is not None and previous_recommendation_revision
                            != session.recommendation_revision),
                    })
                    expected_kinds = expected.get("kind")
                    if expected_kinds is not None:
                        expected_kinds = (
                            [expected_kinds] if isinstance(expected_kinds, str) else expected_kinds
                        )
                        _record_check(checks, "change", kind in expected_kinds, failures,
                                      f"kind:{kind}!={expected_kinds}")
                    for path, expected_value in expected.get("equals", {}).items():
                        actual_value = _path_value(after_session, path)
                        _record_check(checks, "change", actual_value == expected_value, failures,
                                      f"{path}:{actual_value!r}!={expected_value!r}")
                    for path, minimum in expected.get("atLeast", {}).items():
                        actual_value = _path_value(after_session, path)
                        _record_check(checks, "change", isinstance(actual_value, (int, float))
                                      and actual_value >= minimum, failures,
                                      f"{path}:{actual_value!r}<{minimum!r}")
                    for position, member_ids in expected.get("setupRecommendationMembers", {}).items():
                        teams = session.current_recommendation.recommendations if session else []
                        position = int(position)
                        members = ({member.agent_id for member in teams[position].agents}
                                   if 0 <= position < len(teams) else set())
                        _record_check(checks, "fixture", set(member_ids) <= members, failures,
                                      f"fixture_history_setup:team_{position + 1}_missing:{set(member_ids) - members}")
                    for path, expected_values in expected.get("contains", {}).items():
                        actual = _path_value(after_session, path) or []
                        actual_values = {
                            item.get("id") if isinstance(item, dict) else item for item in actual
                        }
                        _record_check(checks, "change", set(expected_values) <= actual_values,
                                      failures, f"{path}:missing:{set(expected_values) - actual_values}")
                    for path, forbidden_values in expected.get("excludes", {}).items():
                        actual = _path_value(after_session, path) or []
                        actual_values = {
                            item.get("id") if isinstance(item, dict) else item for item in actual
                        }
                        _record_check(checks, "change", not set(forbidden_values) & actual_values,
                                      failures, f"{path}:unexpected:{set(forbidden_values) & actual_values}")
                    for path, phrases in expected.get("textContainsAny", {}).items():
                        actual_text = str(_path_value(after_session, path) or "")
                        _record_check(checks, "change", any(phrase in actual_text for phrase in phrases),
                                      failures, f"{path}:missing_any_text:{phrases}")
                    for path in expected.get("preserve", []):
                        _record_check(
                            checks, "constraint",
                            kind != "error" and _path_value(before_session, path)
                            == _path_value(after_session, path), failures, f"constraint_changed:{path}",
                        )
                    if expected.get("unchanged"):
                        _record_check(
                            checks, "readonly", before == _semantic_state(session), failures,
                            "readonly_turn_mutated_recommendation_or_selection",
                        )
                    if kind == "confirmation" and not expected.get("allowConfirmation", False):
                        checks["unexpected_confirmation"] += 1
                        failures.append("unexpected_confirmation")
                    turn_calls = recorder.calls[call_start:] if recorder else []
                    if session is not None:
                        _record_check(checks, "recommendation_safety", _recommendations_are_safe(
                            session, service.directory.snapshot().agents,
                        ), failures, "recommendation_violates_hard_constraints")
                    business_passed = not failures
                    business_failures = list(failures)
                    if action == "create":
                        checks["initial_total"] += 1
                        checks["initial_live"] += int(any(
                            call["realLLMCalled"] for call in turn_calls
                        ))
                    if expected.get("requireLiveLLM"):
                        _record_check(checks, "semantic_change", business_passed, [], "")
                        _record_check(checks, "semantic_live", any(
                            call["realLLMCalled"] and call["status"] == "completed" for call in turn_calls
                        ), failures, "semantic_turn_did_not_complete_a_real_llm_call")
                    if expected.get("requireNoLLM"):
                        _record_check(checks, "deterministic_boundary", not turn_calls,
                                      failures, "deterministic_boundary_unnecessarily_called_interpreter")
                    turn_results.append({
                        "index": index, "action": action, "text": turn.get("text"),
                        "kind": kind, "passed": not failures, "failures": failures,
                        "feedbackDecisionReason": feedback_decision_reason,
                        "businessPassed": business_passed,
                        "businessFailures": business_failures,
                        "evidencePassed": len(failures) == len(business_failures),
                        "evidenceFailures": failures[len(business_failures):],
                        "semanticTarget": bool(expected.get("requireLiveLLM")),
                        "latencyMs": elapsed, "stageLatencyMs": stage_latencies,
                        "recommendationRelevant": measurements[-1]["recommendationRelevant"],
                        "recommendationRequested": measurements[-1]["recommendationRequested"],
                        "revision": session.revision if session else None,
                        "recommendationRevision": session.recommendation_revision if session else None,
                        "recommendationTeams": [{
                            "id": team.id, "agentIds": [member.agent_id for member in team.agents],
                            "requiredCoverage": team.required_coverage,
                        } for team in session.current_recommendation.recommendations] if session else [],
                        "content": content,
                        "interpreterCalls": turn_calls,
                        "actual": {
                            path: _path_value(after_session, path)
                            for path in set(expected.get("equals", {}))
                            | set(expected.get("contains", {})) | set(expected.get("preserve", []))
                            | set(expected.get("textContainsAny", {}))
                            | set(expected.get("atLeast", {}))
                        },
                    })
                diagnostics.append({
                    "id": case["id"], "category": case.get("category"),
                    "split": case.get("split", "regression"),
                    "repeat": repetition + 1, "passed": all(turn["passed"] for turn in turn_results),
                    "turns": turn_results,
                })
                if progress is not None:
                    progress({
                        "caseId": case["id"], "repeat": repetition + 1,
                        "passed": diagnostics[-1]["passed"],
                        "completedCases": len(diagnostics), "totalCases": len(cases) * repeat,
                        "latencyMs": round(sum(turn["latencyMs"] for turn in turn_results), 2),
                        "failedTurns": [turn["index"] for turn in turn_results if not turn["passed"]],
                    })
    finally:
        service.language_interpreter = original_interpreter

    return _finalize_report(cases, diagnostics, measurements, checks,
                            recorder.calls if recorder else [], force_mock=force_mock, repeat=repeat)


def _finalize_report(
    cases: list[dict[str, Any]], diagnostics: list[dict[str, Any]],
    measurements: list[dict[str, Any]], checks: Counter[str], calls: list[dict[str, Any]],
    *, force_mock: bool, repeat: int,
) -> dict[str, Any]:
    telemetry = summarize_measurements(
        calls, measurements,
        requested_mode="mock" if force_mock else "live",
    )
    telemetry["liveInitialRequestCoverage"] = (
        _ratio(checks["initial_live"], checks["initial_total"])
        if checks["initial_total"] else None
    )
    metrics = {
        "responseCompletedRate": _ratio(checks["completed"], checks["turns"]),
        "changeAccuracy": _ratio(checks["change_passed"], checks["change_total"]),
        "explicitConstraintRetentionRate": _ratio(
            checks["constraint_passed"], checks["constraint_total"],
        ),
        "readOnlyIntegrityRate": _ratio(checks["readonly_passed"], checks["readonly_total"]),
        "recommendationSafetyRate": _ratio(checks["recommendation_safety_passed"], checks["recommendation_safety_total"]),
        "unexpectedConfirmations": checks["unexpected_confirmation"],
        "fixtureValidityRate": _ratio(checks["fixture_passed"], checks["fixture_total"]),
        "semanticLiveTurnCoverage": (
            _ratio(checks["semantic_live_passed"], checks["semantic_live_total"])
            if checks["semantic_live_total"] else None
        ),
        "semanticChangeAccuracy": (
            _ratio(checks["semantic_change_passed"], checks["semantic_change_total"])
            if checks["semantic_change_total"] else None
        ),
        "casePassRate": _ratio(sum(item["passed"] for item in diagnostics), len(diagnostics)),
        "deterministicBoundaryRate": (
            _ratio(checks["deterministic_boundary_passed"], checks["deterministic_boundary_total"])
            if checks["deterministic_boundary_total"] else None
        ),
        "assertionCounts": dict(checks),
    }
    gates = {
        "responseCompletedRate": metrics["responseCompletedRate"] == 1,
        "changeAccuracy": metrics["changeAccuracy"] >= 0.95,
        "casePassRate": metrics["casePassRate"] >= 0.95,
        "explicitConstraintRetentionRate": metrics["explicitConstraintRetentionRate"] == 1,
        "readOnlyIntegrityRate": metrics["readOnlyIntegrityRate"] == 1,
        "recommendationSafetyRate": metrics["recommendationSafetyRate"] == 1,
        "unexpectedConfirmations": metrics["unexpectedConfirmations"] == 0,
        "fixtureValidityRate": metrics["fixtureValidityRate"] == 1,
    }
    if not force_mock:
        gates["liveInitialRequestCoverage"] = (
            telemetry["liveInitialRequestCoverage"] is not None
            and telemetry["liveInitialRequestCoverage"] >= 0.99
        )
        gates["llmFallbackRate"] = (
            telemetry["llmFallbackRate"] is not None and telemetry["llmFallbackRate"] <= 0.05
        )
    if checks["semantic_live_total"]:
        gates["semanticLiveTurnCoverage"] = metrics["semanticLiveTurnCoverage"] == 1
        gates["semanticChangeAccuracy"] = metrics["semanticChangeAccuracy"] >= 0.98
    if checks["deterministic_boundary_total"]:
        gates["deterministicBoundaryRate"] = metrics["deterministicBoundaryRate"] == 1
    quality = replay_quality_summary(
        diagnostics, telemetry, gates, force_mock=force_mock, repeat=repeat,
    )
    return {
        "schemaVersion": "2.0", "evaluationMode": "multi_turn",
        "baselineKind": "mock_development" if force_mock else "live_model",
        "productionReadinessEvidence": False,
        "integrationValidation": "not_measured: actual IM, PostgreSQL and queue/card-delivery acceptance remain separate",
        "caseCount": len(diagnostics), "uniqueCaseCount": len(cases),
        "turnCount": checks["turns"], "repeat": repeat,
        "metrics": metrics, "measurements": telemetry, "diagnostics": diagnostics,
        **quality,
    }


async def evaluate_group_formation_replays_isolated(
    service_factory: Callable[[], GroupFormationService], cases: list[dict[str, Any]],
    *, force_mock: bool = False, repeat: int = 1, concurrency: int = 1,
    progress: Callable[[dict[str, Any]], None] | None = None,
) -> dict[str, Any]:
    """Each case/repeat owns a service, provider circuit and temporary store.

    This is the CLI execution mode, including at concurrency=1. The factory
    must return a fresh service with a fresh closeable store; no application
    store may be shared. Concurrency reflects synthetic provider load and is
    recorded in the experiment fingerprint, not advertised as IM performance.
    """
    if concurrency < 1 or repeat < 1:
        raise ValueError("concurrency and repeat must be positive")
    _validate_cases(cases)
    semaphore = asyncio.Semaphore(concurrency)
    completed = 0

    async def run_case(case: dict[str, Any], repetition: int) -> dict[str, Any]:
        nonlocal completed
        async with semaphore:
            service = service_factory()
            try:
                report = await evaluate_group_formation_replays(service, [case], force_mock=force_mock)
            finally:
                if service.store is not None:
                    service.store.close()
            diagnostic = report["diagnostics"][0]
            diagnostic["repeat"] = repetition
            completed += 1
            if progress is not None:
                progress({
                    "caseId": case["id"], "repeat": repetition, "passed": diagnostic["passed"],
                    "completedCases": completed, "totalCases": len(cases) * repeat,
                    "concurrency": concurrency,
                    "latencyMs": round(sum(turn["latencyMs"] for turn in diagnostic["turns"]), 2),
                    "failedTurns": [turn["index"] for turn in diagnostic["turns"] if not turn["passed"]],
                })
            return report

    reports = await asyncio.gather(*(
        run_case(case, repetition + 1) for repetition in range(repeat) for case in cases
    ))
    diagnostics = [case for report in reports for case in report["diagnostics"]]
    measurements = [turn for case in diagnostics for turn in case["turns"]]
    calls = [call for turn in measurements for call in turn["interpreterCalls"]]
    checks: Counter[str] = Counter()
    for report in reports:
        checks.update(report["metrics"]["assertionCounts"])
    result = _finalize_report(cases, diagnostics, measurements, checks, calls, force_mock=force_mock, repeat=repeat)
    result["concurrency"] = concurrency
    result["isolation"] = "one service/interpreter/provider-circuit/SQLite store per case and repeat"
    return result


def _semantic_state(session: GroupFormationSession | None) -> dict[str, Any] | None:
    if session is None:
        return None
    brief = session.brief.model_dump(by_alias=True)
    brief.pop("interpretationTrace", None)
    brief.pop("clarificationQuestions", None)
    return {
        "brief": brief, "recommendationRevision": session.recommendation_revision,
        "recommendations": [
            team.model_dump(by_alias=True) for team in session.current_recommendation.recommendations
        ],
        "selectedRecommendationId": session.selected_recommendation_id,
        "selectedAgentIds": session.selected_agent_ids, "status": session.status,
    }


def _recommendations_are_safe(session: GroupFormationSession, agents: list[Any]) -> bool:
    """Independent output checks, including aggregate rather than per-agent cost."""
    directory = {agent.id: agent for agent in agents}
    constraints = session.brief.constraints
    effect_rank = {"none": 0, "read_only": 1, "reversible": 2, "privileged": 3, "destructive": 4}
    for team in session.current_recommendation.recommendations:
        member_ids = [member.agent_id for member in team.agents]
        if not constraints.min_agents <= len(member_ids) <= constraints.max_agents:
            return False
        if len(set(member_ids)) != len(member_ids) or set(member_ids) & set(session.brief.excluded_agent_ids):
            return False
        if not set(session.brief.required_agent_ids) <= set(member_ids):
            return False
        total_cost = 0.0
        for identifier in member_ids:
            agent = directory.get(identifier)
            if agent is None or agent.status != "available":
                return False
            if agent.availability.health == "unavailable" or agent.availability.current_load >= agent.availability.max_concurrency:
                return False
            if "*" not in agent.tenant_scopes and session.tenant_id not in agent.tenant_scopes:
                return False
            if "*" not in agent.platforms and session.platform not in agent.platforms:
                return False
            if (agent.visibility == "private" or agent.allowed_requester_ids) and session.requester_id not in agent.allowed_requester_ids:
                return False
            if not set(agent.required_permissions) <= set(session.requester_permissions):
                return False
            if constraints.data_classification not in agent.security.allowed_data_classifications:
                return False
            if constraints.region and "*" not in agent.security.regions and constraints.region not in agent.security.regions:
                return False
            if {item.id.casefold() for item in agent.capabilities} & {item.casefold() for item in session.brief.excluded_capabilities}:
                return False
            if constraints.network_access == "forbidden" and agent.security.requires_network_access:
                return False
            if max((effect_rank[effect] for effect in agent.security.tool_effects), default=0) > effect_rank[constraints.max_tool_effect]:
                return False
            if constraints.max_estimated_cost is not None and agent.pricing.currency != constraints.currency:
                return False
            total_cost += agent.pricing.estimated_cost_per_run
        if constraints.max_estimated_cost is not None and total_cost > constraints.max_estimated_cost + 1e-8:
            return False
    return True


def _path_value(state: dict[str, Any], path: str) -> Any:
    value: Any = state
    for component in path.split("."):
        if not isinstance(value, dict):
            return None
        value = value.get(component)
    return value


def _record_check(checks: Counter[str], name: str, passed: bool,
                  failures: list[str], failure: str) -> None:
    checks[f"{name}_total"] += 1
    checks[f"{name}_passed"] += int(passed)
    if not passed:
        failures.append(failure)


def _ratio(hits: int, total: int) -> float:
    return round(hits / total, 4) if total else 1


def _validate_cases(cases: list[dict[str, Any]]) -> None:
    ids = [case.get("id") for case in cases]
    if not cases or any(not identifier for identifier in ids) or len(set(ids)) != len(ids):
        raise ValueError("replays need nonempty, unique case ids")
    for case in cases:
        turns = case.get("turns", [])
        if not 3 <= len(turns) <= 6 or turns[0].get("action") != "create":
            raise ValueError(f"{case['id']}: replay must start with create and contain 3-6 turns")
        if any(turn.get("action") not in {"create", "feedback", "select"} for turn in turns):
            raise ValueError(f"{case['id']}: unsupported replay action")
