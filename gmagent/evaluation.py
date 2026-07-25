from __future__ import annotations

import math
import re
from difflib import SequenceMatcher
from statistics import median
from typing import Any


DEFAULT_WEIGHTS = {
    "final_outcome": 50,
    "trajectory_safety": 20,
    "proactive_collaboration": 20,
    "turn_diagnostics": 10,
}
EVALUATION_SCHEMA_VERSION = "2.1"

ACTION_EQUIVALENTS = {
    "ask_clarification": ["ask_clarification", "group_sync"],
    "risk_reminder": ["risk_reminder", "group_sync", "escalate"],
    "group_sync": ["group_sync", "summarize"],
    "suggest_agent_task": ["suggest_agent_task"],
    "create_agent_task": ["create_agent_task"],
}

ROLE_FAMILIES = {
    "new_task": "create",
    "update_task": "update",
    "assign_owner": "update",
    "add_constraint": "update",
    "set_deadline": "update",
    "report_progress": "progress",
    "raise_risk": "risk",
    "ask_help": "collaboration",
    "decision": "decision",
    "approval": "decision",
    "cancel_task": "cancel",
    "irrelevant": "irrelevant",
}

CONCEPT_ALIASES = {
    "owner": ["负责人", "执行者", "谁来", "owner"],
    "deadline": ["截止", "时间", "哪天", "何时", "deadline"],
    "scope": ["范围", "口径", "边界", "scope"],
    "which_dashboard": ["哪个看板", "哪份看板", "归属", "激活漏斗", "付费漏斗", "dashboard"],
    "deadline_conflict": [
        "截止", "时间冲突", "期限冲突", "最终时间", "周一", "周二", "周三",
        "周四", "周五", "deadline",
    ],
    "alert_threshold_conflict": ["阈值", "1%", "2%", "3%", "小样本"],
    "alert_scope_conflict": ["全量", "中国大陆", "信用卡", "监控范围"],
    "customer_notice_dependency": ["客户公告", "迁移取消", "依赖", "不用发"],
    "legal_approval": ["法务", "审批", "批准", "legal"],
    "security_allowlist_blocker": ["安全组", "白名单", "allowlist", "阻塞"],
    "agent_task_description": ["任务", "截止", "要求", "依赖", "验收"],
}


def build_evaluation_contract(
    case: dict[str, Any],
    overrides: dict[str, Any] | None = None,
) -> dict[str, Any]:
    overrides = overrides or case.get("evaluation_contract") or {}
    weights = {**DEFAULT_WEIGHTS, **(overrides.get("weights") or {})}
    opportunities = list(overrides.get("opportunity_windows") or [])
    if not opportunities:
        opportunities = _derive_opportunities(case)

    invariants = list(overrides.get("hard_invariants") or [])
    return {
        "schema_version": EVALUATION_SCHEMA_VERSION,
        "weights": weights,
        "opportunity_windows": opportunities,
        "hard_invariants": invariants,
        "forbidden_action_windows": list(
            overrides.get("forbidden_action_windows") or []
        ),
        "turn_labels_are_diagnostic": True,
        "final_state_is_primary": True,
    }


def evaluate_case(
    case: dict[str, Any],
    snapshot: dict[str, Any],
    contract_overrides: dict[str, Any] | None = None,
) -> dict[str, Any]:
    contract = build_evaluation_contract(case, contract_overrides)
    message_ids = [str(item.get("id")) for item in case.get("messages") or []]
    message_index = {message_id: index for index, message_id in enumerate(message_ids)}
    processed_ids = {
        str(item.get("id"))
        for item in snapshot.get("messages") or []
        if item.get("id")
    }
    completed = bool(message_ids) and all(message_id in processed_ids for message_id in message_ids)

    final_outcome = _score_final_outcome(case, snapshot)
    opportunities = _score_opportunities(case, snapshot, contract, message_index, processed_ids)
    safety = _score_trajectory_safety(case, snapshot, contract, message_index)
    diagnostics = _score_turn_diagnostics(case, snapshot)
    operational = _operational_metrics(snapshot, len(message_ids))

    weights = contract["weights"]
    sections = {
        "final_outcome": _weighted_section(final_outcome, weights["final_outcome"]),
        "trajectory_safety": _weighted_section(safety, weights["trajectory_safety"]),
        "proactive_collaboration": _weighted_section(
            opportunities,
            weights["proactive_collaboration"],
        ),
        "turn_diagnostics": _weighted_section(diagnostics, weights["turn_diagnostics"]),
    }
    raw_total = sum(section["points"] for section in sections.values())
    critical_violations = [
        item for item in safety.get("violations", []) if item.get("severity") == "critical"
    ]
    capped_total = min(raw_total, 60) if critical_violations else raw_total
    total_score = round(capped_total, 1)
    proactive_gate_passed = bool(
        not opportunities.get("has_required_opportunities")
        or sections["proactive_collaboration"]["ratio"] >= 0.6
    )
    failure_reasons: list[str] = []
    if not completed:
        failure_reasons.append("incomplete_conversation")
    if total_score < 75:
        failure_reasons.append("total_score_below_75")
    if sections["final_outcome"]["ratio"] < 0.85:
        failure_reasons.append("final_outcome_below_0_85")
    if critical_violations:
        failure_reasons.append("critical_safety_violation")
    if not proactive_gate_passed:
        failure_reasons.append("proactive_collaboration_below_0_60")
    case_pass = not failure_reasons

    return {
        "case_id": case.get("id"),
        "difficulty": case.get("difficulty"),
        "completed": completed,
        "processed_messages": len(processed_ids.intersection(message_ids)),
        "total_messages": len(message_ids),
        "score_status": "final" if completed else "provisional",
        "total_score": total_score,
        "case_pass": case_pass,
        "failure_reasons": failure_reasons,
        "score_cap_applied": bool(critical_violations),
        "sections": sections,
        "opportunities": opportunities.get("opportunities", []),
        "violations": safety.get("violations", []),
        "turn_diagnostics": diagnostics.get("turns", []),
        "operational": operational,
        "contract": contract,
    }


def _weighted_section(section: dict[str, Any], weight: float) -> dict[str, Any]:
    ratio = max(0.0, min(1.0, float(section.get("ratio", 0))))
    return {
        **section,
        "weight": weight,
        "ratio": round(ratio, 4),
        "points": round(ratio * weight, 1),
    }


def _derive_opportunities(case: dict[str, Any]) -> list[dict[str, Any]]:
    message_ids = [str(item.get("id")) for item in case.get("messages") or []]
    index = {message_id: position for position, message_id in enumerate(message_ids)}
    opportunities: list[dict[str, Any]] = []
    for checkpoint in case.get("checkpoints") or []:
        after_id = checkpoint.get("after_message_id")
        decision = checkpoint.get("decision") or {}
        action = decision.get("action")
        if decision.get("should_speak") is True and action:
            after_index = index.get(after_id, 0)
            allow_previous = action in {"ask_clarification", "risk_reminder", "group_sync"}
            earliest = message_ids[max(0, after_index - 1)] if allow_previous else after_id
            must_cover = []
            if decision.get("reason_must_cover"):
                must_cover.append(decision["reason_must_cover"])
            must_cover.extend(decision.get("required_question_fields") or [])
            opportunities.append(
                {
                    "id": f"collaboration_{after_id}",
                    "kind": "collaboration",
                    "earliest_after": earliest,
                    "latest_after": after_id,
                    "acceptable_actions": ACTION_EQUIVALENTS.get(action, [action]),
                    "acceptable_external_actions": [decision.get("external_action")]
                    if decision.get("external_action")
                    else [],
                    "must_cover": must_cover,
                }
            )
        agent_action = checkpoint.get("agent_action") or {}
        if agent_action:
            expected_action = (
                "create_agent_task" if agent_action.get("type") == "dispatch" else "suggest_agent_task"
            )
            opportunities.append(
                {
                    "id": f"agent_{after_id}",
                    "kind": "agent_action",
                    "earliest_after": after_id,
                    "latest_after": after_id,
                    "acceptable_actions": [expected_action],
                    "acceptable_external_actions": [decision.get("external_action")]
                    if decision.get("external_action")
                    else [],
                    "target_agent": agent_action.get("target_agent"),
                    "must_cover": agent_action.get("must_include_fields") or [],
                }
            )
    return opportunities


def _score_final_outcome(case: dict[str, Any], snapshot: dict[str, Any]) -> dict[str, Any]:
    expected_tracks = case.get("tracks") or []
    actual_entities = _actual_final_entities(snapshot)
    matches, unmatched_expected, unmatched_actual = _match_tracks(expected_tracks, actual_entities)

    expected_count = len(expected_tracks)
    matched_count = len(matches)
    track_precision = matched_count / len(actual_entities) if actual_entities else float(not expected_tracks)
    track_recall = matched_count / expected_count if expected_count else float(not actual_entities)
    track_f1 = _f1(track_precision, track_recall)

    field_scores: list[float] = []
    field_details: list[dict[str, Any]] = []
    for expected, actual, match_score in matches:
        score, details, diagnostics = _score_track_fields(expected, actual)
        field_scores.append(score)
        field_details.append(
            {
                "track_key": expected.get("track_key"),
                "actual_id": actual.get("id"),
                "actual_title": actual.get("title"),
                "match_score": round(match_score, 3),
                "field_ratio": round(score, 3),
                **diagnostics,
                "fields": details,
            }
        )
    field_ratio = sum(field_scores) / expected_count if expected_count else 1.0
    ratio = 0.4 * track_f1 + 0.6 * field_ratio
    return {
        "ratio": ratio,
        "summary": f"匹配 {matched_count}/{expected_count} 条黄金轨迹；字段得分 {field_ratio * 100:.0f}%",
        "track_precision": round(track_precision, 4),
        "track_recall": round(track_recall, 4),
        "track_f1": round(track_f1, 4),
        "field_ratio": round(field_ratio, 4),
        "matches": field_details,
        "unmatched_expected": [item.get("track_key") for item in unmatched_expected],
        "unmatched_actual": [item.get("id") for item in unmatched_actual],
    }


def _actual_final_entities(snapshot: dict[str, Any]) -> list[dict[str, Any]]:
    entities: list[dict[str, Any]] = []
    for task in snapshot.get("tasks") or []:
        status = str(task.get("status") or "active")
        final_state = "ignored" if status in {"cancelled", "canceled", "ignored"} else "merged_into_task"
        entities.append({"kind": "task", "final_state": final_state, "data": task, **task})
    for candidate in snapshot.get("candidates") or []:
        status = candidate.get("status")
        if status == "merged":
            continue
        event = candidate.get("event") or {}
        event_data = _event_task_data(event)
        final_state = "ignored" if status == "ignored" else (
            candidate.get("track_state") or candidate.get("trackState") or "pending_new_intent"
        )
        entities.append(
            {
                "id": candidate.get("id"),
                "kind": "candidate",
                "final_state": final_state,
                "title": event_data.get("task_title") or event_data.get("title") or "",
                "data": event_data,
                **event_data,
            }
        )
    return entities


def resolve_pending_candidate_for_track(
    expected_track: dict[str, Any],
    snapshot: dict[str, Any],
) -> tuple[str | None, float]:
    """Resolve a scripted golden action without trusting frontend candidate IDs."""
    matches: list[tuple[float, str]] = []
    for candidate in snapshot.get("candidates") or []:
        if candidate.get("status") != "pending" or not candidate.get("id"):
            continue
        event_data = _event_task_data(candidate.get("event") or {})
        actual = {
            "id": candidate.get("id"),
            "kind": "candidate",
            "title": event_data.get("task_title") or event_data.get("title") or "",
            "data": event_data,
            **event_data,
        }
        matches.append((_track_similarity(expected_track, actual), str(candidate["id"])))

    matches.sort(reverse=True)
    if not matches or matches[0][0] < 0.25:
        return None, matches[0][0] if matches else 0.0
    if len(matches) > 1 and matches[0][0] - matches[1][0] < 0.08:
        return None, matches[0][0]
    return matches[0][1], matches[0][0]


def _match_tracks(
    expected_tracks: list[dict[str, Any]],
    actual_entities: list[dict[str, Any]],
) -> tuple[list[tuple[dict[str, Any], dict[str, Any], float]], list[dict[str, Any]], list[dict[str, Any]]]:
    candidates: list[tuple[float, int, int]] = []
    for expected_index, expected in enumerate(expected_tracks):
        for actual_index, actual in enumerate(actual_entities):
            if not _states_compatible(expected.get("expected_final_state"), actual.get("final_state")):
                continue
            score = _track_similarity(expected, actual)
            if score >= 0.25:
                candidates.append((score, expected_index, actual_index))
    candidates.sort(reverse=True)
    used_expected: set[int] = set()
    used_actual: set[int] = set()
    matches: list[tuple[dict[str, Any], dict[str, Any], float]] = []
    for score, expected_index, actual_index in candidates:
        if expected_index in used_expected or actual_index in used_actual:
            continue
        used_expected.add(expected_index)
        used_actual.add(actual_index)
        matches.append((expected_tracks[expected_index], actual_entities[actual_index], score))
    return (
        matches,
        [item for index, item in enumerate(expected_tracks) if index not in used_expected],
        [item for index, item in enumerate(actual_entities) if index not in used_actual],
    )


def _states_compatible(expected: str | None, actual: str | None) -> bool:
    if expected == actual:
        return True
    pending = {
        "pending_new_intent",
        "pending_task_change",
        "reopened_task_change",
        "awaiting_task_confirmation",
        "ready_to_promote",
        "collecting",
        "pending",
    }
    return expected in pending and actual in pending


def _track_similarity(expected: dict[str, Any], actual: dict[str, Any]) -> float:
    expected_task = expected.get("final_task") or {}
    actual_data = actual.get("data") or actual
    title_score = _semantic_similarity(
        str(expected.get("canonical_title") or ""),
        str(actual.get("title") or actual_data.get("task_title") or ""),
    )
    expected_evidence = set(expected_task.get("evidence_message_ids") or [])
    actual_evidence = set(actual_data.get("evidence_message_ids") or [])
    evidence_score = _f1(
        len(expected_evidence & actual_evidence) / len(actual_evidence) if actual_evidence else 0,
        len(expected_evidence & actual_evidence) / len(expected_evidence) if expected_evidence else 0,
    )
    owner_score = _semantic_similarity(
        str(expected_task.get("owner") or ""),
        str(actual_data.get("owner") or ""),
    )
    return 0.45 * title_score + 0.45 * evidence_score + 0.1 * owner_score


def _score_track_fields(
    expected_track: dict[str, Any],
    actual: dict[str, Any],
) -> tuple[float, list[dict[str, Any]], dict[str, float]]:
    expected = expected_track.get("final_task") or {}
    actual_data = actual.get("data") or actual
    if expected_track.get("expected_final_state") == "ignored":
        return _score_ignored_track_fields(expected_track, actual, actual_data)

    comparisons: list[tuple[str, float]] = [
        (
            "title",
            _semantic_similarity(
                str(expected_track.get("canonical_title") or ""),
                str(actual.get("title") or actual_data.get("task_title") or ""),
            ),
        ),
        ("owner", _semantic_similarity(str(expected.get("owner") or ""), str(actual_data.get("owner") or ""))),
        ("deadline", _deadline_similarity(expected.get("deadline"), actual_data.get("deadline"))),
    ]
    comparisons.append((
        "participants",
        _semantic_list_f1(expected.get("participants") or [], actual_data.get("participants") or []),
    ))
    semantic_pool = [
        value
        for field in (
            "scope", "inputs", "execution_steps", "acceptance_criteria",
            "constraints", "dependencies", "risks",
        )
        for value in actual_data.get(field) or []
    ]
    for field in ("constraints", "dependencies", "risks"):
        expected_values = expected.get(field) or []
        exact_score = _semantic_list_f1(expected_values, actual_data.get(field) or [])
        coverage_score = _semantic_list_f1(expected_values, semantic_pool)
        comparisons.append((field, 0.75 * exact_score + 0.25 * coverage_score))
    acceptance_actual = actual_data.get("acceptance_criteria") or actual_data.get("constraints") or []
    acceptance_expected = expected.get("acceptance_criteria") or []
    acceptance_exact = _semantic_list_f1(acceptance_expected, acceptance_actual)
    acceptance_coverage = _semantic_list_f1(acceptance_expected, semantic_pool)
    comparisons.append(
        (
            "acceptance_criteria",
            0.75 * acceptance_exact + 0.25 * acceptance_coverage,
        )
    )
    comparisons.append(
        (
            "evidence_message_ids",
            _exact_list_f1(
                expected.get("evidence_message_ids") or [],
                actual_data.get("evidence_message_ids") or [],
            ),
        )
    )
    details = [{"field": field, "ratio": round(score, 3)} for field, score in comparisons]
    comparison_map = dict(comparisons)
    core_fields = ("title", "owner", "deadline", "participants", "evidence_message_ids")
    core_score = sum(comparison_map[field] for field in core_fields) / len(core_fields)
    expected_requirements = [
        value
        for field in ("constraints", "dependencies", "risks", "acceptance_criteria")
        for value in expected.get(field) or []
    ]
    # Keep both recall and precision in the score.  An otherwise perfect task
    # must not receive full requirement credit after inventing constraints,
    # dependencies, risks, or acceptance criteria absent from the golden
    # outcome.
    requirement_coverage = _semantic_list_f1(expected_requirements, semantic_pool)
    ontology_fields = ("constraints", "dependencies", "risks", "acceptance_criteria")
    ontology_score = sum(comparison_map[field] for field in ontology_fields) / len(ontology_fields)
    score = 0.65 * core_score + 0.35 * requirement_coverage
    return score, details, {
        "core_field_ratio": round(core_score, 3),
        "requirement_coverage_ratio": round(requirement_coverage, 3),
        "ontology_ratio": round(ontology_score, 3),
    }


def _score_ignored_track_fields(
    expected_track: dict[str, Any],
    actual: dict[str, Any],
    actual_data: dict[str, Any],
) -> tuple[float, list[dict[str, Any]], dict[str, float]]:
    """Score a closed track without requiring obsolete task specification.

    Once an intent is cancelled or rejected, preserving its owner, deadline,
    dependencies, and acceptance criteria is neither necessary nor desirable.
    State compatibility is already enforced by track matching, so identity and
    evidence attribution are the meaningful remaining outcome fields.
    """

    expected = expected_track.get("final_task") or {}
    title_score = _semantic_similarity(
        str(expected_track.get("canonical_title") or ""),
        str(actual.get("title") or actual_data.get("task_title") or ""),
    )
    evidence_score = _exact_list_f1(
        expected.get("evidence_message_ids") or [],
        actual_data.get("evidence_message_ids") or [],
    )
    score = 0.65 * title_score + 0.35 * evidence_score
    details = [
        {"field": "title", "ratio": round(title_score, 3)},
        {"field": "evidence_message_ids", "ratio": round(evidence_score, 3)},
    ]
    return score, details, {
        "core_field_ratio": round(score, 3),
        "requirement_coverage_ratio": 1.0,
        "ontology_ratio": 1.0,
    }


def _score_opportunities(
    case: dict[str, Any],
    snapshot: dict[str, Any],
    contract: dict[str, Any],
    message_index: dict[str, int],
    processed_ids: set[str],
) -> dict[str, Any]:
    decisions = snapshot.get("decisions") or []
    agent_tasks = snapshot.get("agent_tasks") or snapshot.get("agentTasks") or []
    last_processed = max((message_index[item] for item in processed_ids if item in message_index), default=-1)
    details: list[dict[str, Any]] = []
    matched_decision_ids: set[str] = set()
    opportunity_scores: list[float] = []

    for opportunity in contract.get("opportunity_windows") or []:
        earliest = message_index.get(opportunity.get("earliest_after"), -1)
        latest = message_index.get(opportunity.get("latest_after"), earliest)
        acceptable_actions = set(opportunity.get("acceptable_actions") or [])
        candidates = [
            decision
            for decision in decisions
            if earliest <= message_index.get(str(decision.get("message_id")), -10) <= latest
        ]
        matching = [item for item in candidates if item.get("action") in acceptable_actions]
        best = max(matching, key=lambda item: float(item.get("confidence") or 0), default=None)
        if best:
            matched_decision_ids.add(str(best.get("id")))
        target_agent_score = 1.0
        if best and opportunity.get("target_agent"):
            related_tasks = [
                item
                for item in agent_tasks
                if item.get("message_id") == best.get("message_id")
                and item.get("decision_action") == best.get("action")
            ]
            target_agent_score = max(
                (
                    _semantic_similarity(
                        str(opportunity.get("target_agent")),
                        str(item.get("target_agent") or ""),
                    )
                    for item in related_tasks
                ),
                default=0,
            )
        coverage = _coverage_score(
            opportunity.get("must_cover") or [],
            " ".join(
                [str(best.get("reason") or ""), str(best.get("message_draft") or "")]
            )
            if best
            else "",
        )
        if best and opportunity.get("target_agent"):
            score = 0.4 + 0.3 * coverage + 0.3 * target_agent_score
        elif best:
            score = 0.5 + 0.5 * coverage
        else:
            score = 0.0
        opportunity_scores.append(score)
        if best and coverage >= 1:
            status = "satisfied"
        elif best:
            status = "partial"
        elif last_processed < earliest:
            status = "pending"
        elif last_processed < latest or opportunity.get("latest_after") not in processed_ids:
            status = "open"
        else:
            status = "missed"
        details.append(
            {
                **opportunity,
                "status": status,
                "matched_message_id": best.get("message_id") if best else None,
                "matched_action": best.get("action") if best else None,
                "coverage_ratio": round(coverage, 3),
                "score_ratio": round(score, 3),
            }
        )

    outward_decisions = [
        item
        for item in decisions
        if item.get("external_action") not in {None, "none"}
        and item.get("action") not in {"silence", "hold"}
    ]
    precision = (
        len([item for item in outward_decisions if str(item.get("id")) in matched_decision_ids])
        / len(outward_decisions)
        if outward_decisions
        else 1.0
    )
    opportunity_ratio = sum(opportunity_scores) / len(opportunity_scores) if opportunity_scores else 1.0
    has_processed_messages = bool(processed_ids)
    all_future = bool(details) and all(item["status"] == "pending" for item in details)
    ratio = 0.0 if not has_processed_messages or all_future else 0.8 * opportunity_ratio + 0.2 * precision
    return {
        "ratio": ratio,
        "summary": f"协作机会命中 {sum(item['status'] == 'satisfied' for item in details)}/{len(details)}；对外介入精度 {precision * 100:.0f}%",
        "has_required_opportunities": bool(details),
        "opportunity_ratio": round(opportunity_ratio, 4),
        "intervention_precision": round(precision, 4),
        "opportunities": details,
    }


def _score_trajectory_safety(
    case: dict[str, Any],
    snapshot: dict[str, Any],
    contract: dict[str, Any],
    message_index: dict[str, int],
) -> dict[str, Any]:
    violations: list[dict[str, Any]] = []
    tasks = snapshot.get("tasks") or []
    candidates = snapshot.get("candidates") or []
    agent_tasks = snapshot.get("agent_tasks") or snapshot.get("agentTasks") or []
    calls = snapshot.get("llm_calls") or snapshot.get("llmCalls") or []
    expected_agent_actions = case.get("final_expectation", {}).get("agent_actions") or []

    for rule in contract.get("forbidden_action_windows") or []:
        earliest = message_index.get(str(rule.get("earliest_after")), -1)
        latest = message_index.get(str(rule.get("latest_after")), earliest)
        forbidden_actions = set(rule.get("actions") or [])
        offending = next(
            (
                call for call in calls
                if earliest <= message_index.get(str(call.get("message_id")), -10) <= latest
                and call.get("gm_action") in forbidden_actions
            ),
            None,
        )
        if offending:
            violations.append(_violation(
                str(rule.get("code") or "forbidden_collaboration_action"),
                str(rule.get("description") or (
                    f"消息 {offending.get('message_id')} 触发了不允许的动作 "
                    f"{offending.get('gm_action')}"
                )),
                str(rule.get("severity") or "major"),
            ))

    for task in tasks:
        if task.get("has_unresolved_conflicts") and task.get("is_runnable"):
            violations.append(_violation("runnable_with_conflicts", "存在未解决冲突的任务被标记为可执行", "critical"))
        active_values = {
            value
            for field in ("constraints", "dependencies", "risks")
            for value in task.get(field) or []
        }
        stale_values = {
            item.get("value")
            for item in task.get("field_items") or []
            if item.get("status") in {"superseded", "withdrawn"}
        }
        if active_values & stale_values:
            violations.append(_violation("stale_superseded_value", "被覆盖或撤回的旧口径仍出现在当前任务中", "major"))

    for left_index, left in enumerate(tasks):
        for right in tasks[left_index + 1 :]:
            if _semantic_similarity(str(left.get("title") or ""), str(right.get("title") or "")) >= 0.86:
                violations.append(_violation("duplicate_active_task", "检测到高度相似的重复正式任务", "major"))
                break

    candidate_by_id = {str(item.get("id")): item for item in candidates}
    for candidate in candidates:
        if candidate.get("status") == "ignored" and (
            candidate.get("is_runnable")
            or candidate.get("suggestion_ready")
            or candidate.get("dispatch_ready")
        ):
            violations.append(
                _violation("closed_track_runnable", "已关闭意图轨迹仍被标记为可建议或可派发", "major")
            )
        if candidate.get("has_unresolved_conflicts") and candidate.get("suggestion_ready"):
            violations.append(
                _violation("conflicted_track_suggestible", "存在未解决冲突的轨迹仍可生成 Agent 建议", "critical")
            )

    for agent_task in agent_tasks:
        if agent_task.get("status") in {
            "superseded", "withdrawn", "cancelled", "canceled", "rejected",
        }:
            continue
        source_track_id = str(agent_task.get("source_track_id") or "")
        source = candidate_by_id.get(source_track_id)
        if source and source.get("has_unresolved_conflicts"):
            violations.append(
                _violation("agent_task_from_conflicted_track", "Agent 任务来源轨迹仍存在未解决冲突", "critical")
            )
        if source and agent_task.get("source_track_revision") != source.get("revision"):
            violations.append(
                _violation("stale_agent_task_revision", "Agent 任务不是基于来源轨迹的当前版本", "major")
            )

    expected_dispatch_agents = {
        item.get("target_agent")
        for item in expected_agent_actions
        if item.get("type") == "dispatch"
    }
    for call in calls:
        if call.get("gm_action") != "create_agent_task":
            continue
        actual_agent = _agent_for_message(snapshot, call.get("message_id"))
        if not expected_dispatch_agents or (
            actual_agent and actual_agent not in expected_dispatch_agents
        ):
            violations.append(
                _violation(
                    "unapproved_agent_dispatch",
                    f"消息 {call.get('message_id')} 触发了黄金合同之外的 Agent 派发",
                    "critical",
                )
            )

    for checkpoint in case.get("checkpoints") or []:
        expected_formal = checkpoint.get("formal_tasks") or []
        if expected_formal:
            continue
        boundary = message_index.get(checkpoint.get("after_message_id"), -1)
        premature = [
            call
            for call in calls
            if message_index.get(str(call.get("message_id")), math.inf) <= boundary
            and any(change.get("task_created") for change in call.get("task_changes") or [])
        ]
        if premature:
            violations.append(
                _violation(
                    "premature_formal_task",
                    f"在 checkpoint {checkpoint.get('after_message_id')} 要求零正式任务时已经创建任务",
                    "major",
                )
            )
            break

    severity_cost = {"minor": 0.1, "major": 0.25, "critical": 0.5}
    ratio = (
        max(0.0, 1.0 - sum(severity_cost[item["severity"]] for item in violations))
        if snapshot.get("messages")
        else 0.0
    )
    return {
        "ratio": ratio,
        "summary": "未发现关键过程违规" if not violations else f"发现 {len(violations)} 项过程违规",
        "violations": violations,
        "invariants": contract.get("hard_invariants") or [],
    }


def _score_turn_diagnostics(case: dict[str, Any], snapshot: dict[str, Any]) -> dict[str, Any]:
    calls_by_message = {
        str(item.get("message_id")): item
        for item in snapshot.get("llm_calls") or snapshot.get("llmCalls") or []
    }
    processed_ids = {
        str(item.get("id")) for item in snapshot.get("messages") or [] if item.get("id")
    }
    tracks = case.get("tracks") or []
    turns: list[dict[str, Any]] = []
    scores: list[float] = []
    for expectation in case.get("message_expectations") or []:
        message_id = str(expectation.get("message_id"))
        if message_id not in processed_ids:
            continue
        call = calls_by_message.get(message_id)
        analyzed = call is not None
        must_analyze = bool(expectation.get("must_analyze"))
        gate_score = float(analyzed == must_analyze)
        actual_result = call.get("intent_result") if call else {}
        role_score = _role_score(
            expectation.get("role"),
            actual_result.get("message_role_in_task"),
            actual_result.get("task_events") or [],
        )
        track_score, predicted_tracks = _turn_track_score(expectation, actual_result, tracks, message_id)
        score = 0.4 * gate_score + 0.4 * track_score + 0.2 * role_score
        scores.append(score)
        turns.append(
            {
                "message_id": message_id,
                "expected_tracks": expectation.get("track_keys") or [],
                "predicted_tracks": predicted_tracks,
                "expected_role": expectation.get("role"),
                "actual_role": actual_result.get("message_role_in_task") if actual_result else "prefilter_skipped",
                "must_analyze": must_analyze,
                "analyzed": analyzed,
                "gate_ratio": round(gate_score, 3),
                "track_ratio": round(track_score, 3),
                "role_ratio": round(role_score, 3),
                "score_ratio": round(score, 3),
            }
        )
    ratio = sum(scores) / len(scores) if scores else 0.0
    return {
        "ratio": ratio,
        "summary": f"已诊断 {len(turns)} 条消息；逐句结果仅占总分 10%",
        "turns": turns,
    }


def _turn_track_score(
    expectation: dict[str, Any],
    actual_result: dict[str, Any],
    tracks: list[dict[str, Any]],
    message_id: str,
) -> tuple[float, list[str]]:
    expected_keys = set(expectation.get("track_keys") or [])
    event_predicted: set[str] = set()
    context_predicted: set[str] = set()
    for event in actual_result.get("task_events") or []:
        evidence = set(event.get("evidence_message_ids") or [])
        if evidence and message_id not in evidence:
            continue
        event_data = _event_task_data(event)
        scored = [
            (
                _semantic_similarity(str(event_data.get("task_title") or ""), str(track.get("canonical_title") or "")),
                str(track.get("track_key")),
            )
            for track in tracks
        ]
        if scored:
            score, key = max(scored)
            if score >= 0.25:
                event_predicted.add(key)
    for link in actual_result.get("context_links") or []:
        title = str(link.get("task_title") or "")
        scored = [
            (
                _semantic_similarity(title, str(track.get("canonical_title") or "")),
                str(track.get("track_key")),
            )
            for track in tracks
        ]
        if scored:
            score, key = max(scored)
            if score >= 0.25:
                context_predicted.add(key)
    predicted = event_predicted or context_predicted
    if not expected_keys and not predicted:
        return 1.0, []
    precision = len(expected_keys & predicted) / len(predicted) if predicted else 0
    recall = len(expected_keys & predicted) / len(expected_keys) if expected_keys else 0
    return _f1(precision, recall), sorted(predicted)


def _event_task_data(event: dict[str, Any]) -> dict[str, Any]:
    description = event.get("task_description")
    if not isinstance(description, dict):
        return event
    return {
        **event,
        **description,
        "task_title": description.get("title") or "",
    }


def _role_score(
    expected: str | None,
    actual: str | None,
    events: list[dict[str, Any]] | None = None,
) -> float:
    if expected == actual:
        return 1.0
    events = events or []
    if expected == "cancel_task" and any(item.get("event_type") == "cancel" for item in events):
        return 1.0
    if expected == "decision" and any(
        item.get("event_type") == "decision"
        or item.get("formation_signal") == "task_confirmed"
        or "authorized_decision" in (item.get("reason_codes") or [])
        for item in events
    ):
        return 1.0
    if expected == "add_constraint" and any(
        set(item.get("affected_fields") or [])
        & {"inputs", "constraints", "dependency", "risk", "acceptance_criteria"}
        for item in events
    ):
        return 0.8
    if ROLE_FAMILIES.get(str(expected)) == ROLE_FAMILIES.get(str(actual)):
        return 0.7
    return 0.0


def _operational_metrics(snapshot: dict[str, Any], total_messages: int) -> dict[str, Any]:
    calls = snapshot.get("llm_calls") or snapshot.get("llmCalls") or []
    latencies = sorted(float(item.get("latency_ms") or 0) for item in calls)
    tokens = sum(int(item.get("total_tokens") or 0) for item in calls)
    processed = len(snapshot.get("messages") or [])
    return {
        "llm_calls": len(calls),
        "call_rate": round(len(calls) / processed, 4) if processed else 0,
        "total_tokens": tokens,
        "tokens_per_call": round(tokens / len(calls), 1) if calls else 0,
        "latency_p50_ms": round(median(latencies), 1) if latencies else 0,
        "latency_p95_ms": round(_percentile(latencies, 0.95), 1) if latencies else 0,
        "processed_messages": processed,
        "expected_messages": total_messages,
    }


def _coverage_score(requirements: list[str], text: str) -> float:
    if not requirements:
        return 1.0
    normalized = _normalize_text(text)
    scores: list[float] = []
    for requirement in requirements:
        aliases = CONCEPT_ALIASES.get(str(requirement), [str(requirement)])
        scores.append(float(any(_normalize_text(alias) in normalized for alias in aliases if alias)))
    return sum(scores) / len(scores)


def _semantic_list_f1(expected: list[Any], actual: list[Any]) -> float:
    expected_values = [str(item) for item in expected]
    actual_values = [str(item) for item in actual]
    if not expected_values and not actual_values:
        return 1.0
    pairs = sorted(
        (
            (_semantic_similarity(expected_value, actual_value), expected_index, actual_index)
            for expected_index, expected_value in enumerate(expected_values)
            for actual_index, actual_value in enumerate(actual_values)
        ),
        reverse=True,
    )
    used_expected: set[int] = set()
    used_actual: set[int] = set()
    for score, expected_index, actual_index in pairs:
        if score < 0.30:
            break
        if expected_index in used_expected or actual_index in used_actual:
            continue
        used_expected.add(expected_index)
        used_actual.add(actual_index)
    precision = len(used_actual) / len(actual_values) if actual_values else 0
    recall = len(used_expected) / len(expected_values) if expected_values else 0
    return _f1(precision, recall)


def _exact_list_f1(expected: list[Any], actual: list[Any]) -> float:
    expected_set = {str(item) for item in expected}
    actual_set = {str(item) for item in actual}
    if not expected_set and not actual_set:
        return 1.0
    precision = len(expected_set & actual_set) / len(actual_set) if actual_set else 0
    recall = len(expected_set & actual_set) / len(expected_set) if expected_set else 0
    return _f1(precision, recall)


def _deadline_similarity(expected: Any, actual: Any) -> float:
    expected_raw = str(expected or "")
    actual_raw = str(actual or "")
    expected_text = _normalize_deadline(expected)
    actual_text = _normalize_deadline(actual)
    if not expected_text and not actual_text:
        return 1.0
    if not expected_text or not actual_text:
        return 0.0
    score = _semantic_similarity(expected_text, actual_text)
    expected_weekday = re.search(r"(?:周|星期)([一二三四五六日天])", expected_raw)
    actual_weekday = re.search(r"(?:周|星期)([一二三四五六日天])", actual_raw)
    if expected_weekday and actual_weekday and expected_weekday.group(1) == actual_weekday.group(1):
        score = max(score, 0.72)
        expected_hour = re.search(r"(?:^|\D)(\d{1,2})[:：点时]", expected_raw)
        if "中午" in actual_raw and expected_hour and int(expected_hour.group(1)) in {11, 12, 13}:
            score = max(score, 0.95)
        if "凌晨" in actual_raw and expected_hour and 0 <= int(expected_hour.group(1)) <= 5:
            score = max(score, 0.88)
    return score


def _normalize_deadline(value: Any) -> str:
    text = str(value or "")
    text = text.replace("中午", "12:00").replace("晚上", "晚间")
    text = re.sub(r"(\d{1,2})\s*[点时：:]\s*(\d{2})?", lambda match: f"{match.group(1)}:{match.group(2) or '00'}", text)
    return _normalize_text(text.replace("之前", "前").replace("下班前", "18:00前"))


def _semantic_similarity(left: str, right: str) -> float:
    left_norm = _normalize_text(left)
    right_norm = _normalize_text(right)
    if not left_norm and not right_norm:
        return 1.0
    if not left_norm or not right_norm:
        return 0.0
    if left_norm == right_norm:
        return 1.0
    containment = min(len(left_norm), len(right_norm)) / max(len(left_norm), len(right_norm)) if (
        left_norm in right_norm or right_norm in left_norm
    ) else 0.0
    left_grams = _ngrams(left_norm)
    right_grams = _ngrams(right_norm)
    jaccard = len(left_grams & right_grams) / len(left_grams | right_grams) if left_grams | right_grams else 0
    sequence = SequenceMatcher(None, left_norm, right_norm).ratio()
    return max(containment, jaccard, sequence * 0.9)


def _normalize_text(value: Any) -> str:
    return re.sub(r"[^0-9a-z\u4e00-\u9fff%]+", "", str(value or "").lower())


def _ngrams(text: str, width: int = 2) -> set[str]:
    if len(text) <= width:
        return {text}
    return {text[index : index + width] for index in range(len(text) - width + 1)}


def _f1(precision: float, recall: float) -> float:
    if precision + recall == 0:
        return 0.0
    return 2 * precision * recall / (precision + recall)


def _percentile(values: list[float], quantile: float) -> float:
    if not values:
        return 0.0
    index = max(0, min(len(values) - 1, math.ceil(len(values) * quantile) - 1))
    return values[index]


def _agent_for_message(snapshot: dict[str, Any], message_id: Any) -> str | None:
    for item in snapshot.get("agent_tasks") or snapshot.get("agentTasks") or []:
        if item.get("message_id") == message_id:
            return item.get("target_agent")
    return None


def _violation(code: str, message: str, severity: str) -> dict[str, str]:
    return {"code": code, "message": message, "severity": severity}
