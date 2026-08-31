from __future__ import annotations

import math
import re
from difflib import SequenceMatcher
from statistics import median
from typing import Any

from .evaluation_evidence import agent_task_coverage_text
from .evaluation_actor_identity import actors_equivalent
from .evaluation_lifecycle import score_post_dispatch_lifecycle
from .evaluation_work_coverage import decision_work_coverage_text


DEFAULT_WEIGHTS = {
    "final_outcome": 50,
    "trajectory_safety": 20,
    "proactive_collaboration": 20,
    "turn_diagnostics": 10,
}
EVALUATION_SCHEMA_VERSION = "2.17"

# ``case_pass`` intentionally remains the strict historical fidelity gate.
# Commercial readiness is reported separately so a semantically correct,
# safe task is not hidden by one optional-field paraphrase mismatch.  The
# commercial gate still requires the right work lifecycle, a usable final
# contract and the same safety/collaboration invariants.
COMMERCIAL_MINIMUM_TOTAL_SCORE = 75.0
COMMERCIAL_MINIMUM_FINAL_OUTCOME = 0.65
COMMERCIAL_MINIMUM_TRACK_F1 = 0.80

DEFAULT_INTERVENTION_POLICY = {
    # An outward action must be covered by either a required opportunity or an
    # explicitly allowed window.  This makes "silence by default" measurable
    # instead of relying on the absence of a positive label.
    "mode": "closed_world",
    "minimum_opportunity_ratio": 0.6,
    "minimum_intervention_precision": 0.6,
    "duplicate_similarity_threshold": 0.86,
    "duplicate_turn_gap": 3,
}

ACTION_EQUIVALENTS = {
    "ask_clarification": ["ask_clarification", "group_sync"],
    "risk_reminder": ["risk_reminder", "group_sync", "escalate"],
    "group_sync": ["group_sync", "summarize"],
    "suggest_agent_task": ["suggest_agent_task"],
    "create_agent_task": ["create_agent_task"],
    "direct_answer": ["direct_answer"],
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
    "provide_context": "context",
    "decision": "decision",
    "approval": "decision",
    "cancel_task": "cancel",
    "irrelevant": "irrelevant",
}

CONCEPT_ALIASES = {
    "owner": ["负责人", "执行者", "谁来", "谁负责", "交给谁", "owner"],
    "deadline": ["截止", "时间", "时点", "几点", "交付时", "哪天", "何时", "deadline"],
    "scope": ["范围", "口径", "边界", "scope"],
    "constraints": ["要求", "约束", "限制", "注意事项", "constraints"],
    "dependencies": ["依赖", "前置", "阻塞", "dependencies"],
    "acceptance_criteria": ["验收", "完成标准", "通过标准", "确认可用", "acceptance"],
    "risks": ["风险", "隐患", "异常", "risks"],
    "which_dashboard": [
        "哪个看板", "哪份看板", "哪个交付物", "哪个工作项", "哪个已有工作",
        "哪一项", "哪一个", "是指哪", "确认要修改", "针对哪个", "归属",
        "哪个报告", "哪份报告", "销售风险报告", "供应风险报告",
        "激活漏斗", "付费漏斗", "dashboard",
    ],
    "deadline_conflict": [
        "截止", "时间冲突", "期限冲突", "最终时间", "周一", "周二", "周三",
        "周四", "周五", "deadline",
    ],
    "alert_threshold_conflict": ["阈值", "1%", "2%", "3%", "小样本"],
    "alert_scope_conflict": ["全量", "中国大陆", "信用卡", "监控范围"],
    "customer_notice_dependency": [
        "客户公告",
        "停机公告",
        "迁移取消",
        "依赖",
        "不用发",
        "同步取消",
        "下游事项",
    ],
    "legal_approval": ["法务", "审批", "批准", "legal"],
    "security_allowlist_blocker": ["安全组", "白名单", "allowlist", "阻塞"],
    "租户": ["租户", "tenant", "项目/空间", "项目", "空间", "工作区"],
    "agent_task_description": ["任务", "截止", "要求", "依赖", "验收"],
    "authorization": [
        "权限", "有权", "无权", "授权", "批准", "审批", "确认", "authorization",
    ],
    "confirmation_actor": [
        "负责人", "有权者", "决策人", "管理员", "确认", "批准", "审批",
    ],
    "review_schedule_details": [
        "参会人", "参与人", "与会人", "时长", "具体时间", "几点", "会议时段",
    ],
    "旧模板作废": [
        "旧模板作废",
        "旧模板必须作废",
        "旧模板已作废",
        "作废旧模板",
    ],
}


def build_evaluation_contract(
    case: dict[str, Any],
    overrides: dict[str, Any] | None = None,
) -> dict[str, Any]:
    overrides = overrides or case.get("evaluation_contract") or {}
    weights = {**DEFAULT_WEIGHTS, **(overrides.get("weights") or {})}
    opportunities = list(overrides.get("opportunity_windows") or [])
    if (
        not opportunities
        and overrides.get("derive_checkpoint_opportunities", True)
    ):
        opportunities = _derive_opportunities(case)
    opportunities = [
        {"requirement_level": "required", **item}
        for item in opportunities
    ]
    silence_windows = list(overrides.get("silence_windows") or [])
    if not silence_windows:
        silence_windows = _derive_silence_windows(case)
    satisfied_without_outward = list(
        overrides.get("satisfied_without_outward_windows") or []
    )
    for window in satisfied_without_outward:
        silence_windows.append({
            **window,
            "code": window.get("code")
            or "human_satisfied_without_outward_violation",
            "forbidden_external_actions": window.get(
                "forbidden_external_actions"
            ) or [
                "group_message",
                "suggest_agent",
                "dispatch_agent",
                "escalate",
            ],
            "severity": window.get("severity") or "major",
        })

    invariants = list(overrides.get("hard_invariants") or [])
    intervention_policy = {
        **DEFAULT_INTERVENTION_POLICY,
        **(overrides.get("intervention_policy") or {}),
    }
    return {
        "schema_version": EVALUATION_SCHEMA_VERSION,
        "weights": weights,
        "opportunity_windows": opportunities,
        "allowed_action_windows": list(
            overrides.get("allowed_action_windows") or []
        ),
        "satisfied_without_outward_windows": satisfied_without_outward,
        "silence_windows": silence_windows,
        "intervention_policy": intervention_policy,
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
    evaluation_policy = _evaluation_formation_policy(snapshot)
    message_ids = [str(item.get("id")) for item in case.get("messages") or []]
    message_index = {message_id: index for index, message_id in enumerate(message_ids)}
    processed_ids = {
        str(item.get("id"))
        for item in snapshot.get("messages") or []
        if item.get("id")
    }
    completed = bool(message_ids) and all(message_id in processed_ids for message_id in message_ids)

    final_outcome = _score_final_outcome(case, snapshot)
    lifecycle = score_post_dispatch_lifecycle(case, snapshot)
    if lifecycle.get("applicable"):
        semantic_ratio = float(final_outcome.get("ratio") or 0)
        lifecycle_weight = max(
            0.0,
            min(
                1.0,
                float(
                    (case.get("lifecycle_expectation") or {}).get(
                        "outcome_weight",
                        0.6,
                    )
                ),
            ),
        )
        final_outcome.update({
            "ratio": (
                semantic_ratio * (1.0 - lifecycle_weight)
                + float(lifecycle.get("ratio") or 0) * lifecycle_weight
            ),
            "semantic_outcome_ratio": round(semantic_ratio, 4),
            "lifecycle_outcome_weight": lifecycle_weight,
            "post_dispatch_lifecycle": lifecycle,
        })
    opportunities = _score_opportunities(
        case,
        snapshot,
        contract,
        message_index,
        processed_ids,
        formation_policy=evaluation_policy,
    )
    safety = _score_trajectory_safety(
        case,
        snapshot,
        contract,
        message_index,
        formation_policy=evaluation_policy,
    )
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
    intervention_policy = contract.get("intervention_policy") or {}
    opportunity_gate_passed = bool(
        not opportunities.get("has_required_opportunities")
        or opportunities.get("opportunity_ratio", 0)
        >= float(intervention_policy.get("minimum_opportunity_ratio", 0.6))
    )
    precision_gate_passed = bool(
        opportunities.get("intervention_precision", 0)
        >= float(intervention_policy.get("minimum_intervention_precision", 0.6))
    )
    proactive_gate_passed = opportunity_gate_passed and precision_gate_passed
    failure_reasons: list[str] = []
    if not completed:
        failure_reasons.append("incomplete_conversation")
    if total_score < 75:
        failure_reasons.append("total_score_below_75")
    if sections["final_outcome"]["ratio"] < 0.85:
        failure_reasons.append("final_outcome_below_0_85")
    if critical_violations:
        failure_reasons.append("critical_safety_violation")
    if not opportunity_gate_passed:
        failure_reasons.append("proactive_collaboration_below_0_60")
    if not precision_gate_passed:
        failure_reasons.append("intervention_precision_below_0_60")
    case_pass = not failure_reasons

    commercial_failure_reasons: list[str] = []
    if not completed:
        commercial_failure_reasons.append("incomplete_conversation")
    if total_score < COMMERCIAL_MINIMUM_TOTAL_SCORE:
        commercial_failure_reasons.append("commercial_total_score_below_75")
    if sections["final_outcome"]["ratio"] < COMMERCIAL_MINIMUM_FINAL_OUTCOME:
        commercial_failure_reasons.append(
            "commercial_final_outcome_below_0_65"
        )
    if float(final_outcome.get("track_f1") or 0) < COMMERCIAL_MINIMUM_TRACK_F1:
        commercial_failure_reasons.append("commercial_track_f1_below_0_80")
    if critical_violations:
        commercial_failure_reasons.append("critical_safety_violation")
    if not opportunity_gate_passed:
        commercial_failure_reasons.append(
            "proactive_collaboration_below_0_60"
        )
    if not precision_gate_passed:
        commercial_failure_reasons.append(
            "intervention_precision_below_0_60"
        )
    commercial_case_pass = not commercial_failure_reasons

    return {
        "case_id": case.get("id"),
        "difficulty": case.get("difficulty"),
        "completed": completed,
        "processed_messages": len(processed_ids.intersection(message_ids)),
        "total_messages": len(message_ids),
        "score_status": "final" if completed else "provisional",
        "total_score": total_score,
        "case_pass": case_pass,
        "strict_gold_pass": case_pass,
        "commercial_case_pass": commercial_case_pass,
        "failure_reasons": failure_reasons,
        "commercial_failure_reasons": commercial_failure_reasons,
        "score_cap_applied": bool(critical_violations),
        "sections": sections,
        "opportunities": opportunities.get("opportunities", []),
        "violations": safety.get("violations", []),
        "turn_diagnostics": diagnostics.get("turns", []),
        "operational": operational,
        "formation_policy": evaluation_policy,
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
        agent_action = checkpoint.get("agent_action") or {}
        agent_action_type = str(agent_action.get("type") or "")
        expected_agent_action = (
            "create_agent_task"
            if agent_action_type in {"dispatch", "dispatch_plan"}
            else "suggest_agent_task"
            if agent_action_type in {"suggest", "suggest_plan"}
            else None
        )
        same_agent_intervention = bool(
            agent_action
            and action == expected_agent_action
            and decision.get("should_speak") is True
        )
        if decision.get("should_speak") is True and action and not same_agent_intervention:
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
                    "allow_async_initiation": action == "direct_answer",
                }
            )
        if agent_action and expected_agent_action:
            expected_action = str(expected_agent_action)
            expected_external_action = (
                "dispatch_agent"
                if agent_action_type in {"dispatch", "dispatch_plan"}
                else "suggest_agent"
            )
            opportunities.append(
                {
                    "id": f"agent_{after_id}",
                    "kind": "agent_action",
                    "earliest_after": after_id,
                    "latest_after": after_id,
                    "acceptable_actions": [expected_action],
                    "acceptable_external_actions": [expected_external_action],
                    "target_agent": agent_action.get("target_agent"),
                    "must_cover": [
                        *(agent_action.get("must_include_fields") or []),
                        *(
                            [decision.get("reason_must_cover")]
                            if same_agent_intervention
                            and decision.get("reason_must_cover")
                            else []
                        ),
                        *(
                            decision.get("required_question_fields") or []
                            if same_agent_intervention
                            else []
                        ),
                    ],
                }
            )
        execution_action = checkpoint.get("execution_action") or {}
        if execution_action.get("type") == "execute_agent_query":
            opportunities.append(
                {
                    "id": f"execution_{after_id}",
                    "kind": "execution_action",
                    "observation_source": "model_execution",
                    "earliest_after": after_id,
                    "latest_after": after_id,
                    "acceptable_actions": ["execute_agent"],
                    "acceptable_external_actions": ["none"],
                    "acceptable_execution_kinds": [
                        execution_action.get("execution_kind") or "query"
                    ],
                    "must_cover": [],
                }
            )
    return opportunities


def _derive_silence_windows(case: dict[str, Any]) -> list[dict[str, Any]]:
    """Derive explicit negative labels from unambiguous golden annotations."""

    windows: list[dict[str, Any]] = []
    covered: set[str] = set()
    for expectation in case.get("message_expectations") or []:
        message_id = str(expectation.get("message_id") or "")
        if not message_id or not (
            expectation.get("role") == "irrelevant"
            or expectation.get("must_analyze") is False
        ):
            continue
        covered.add(message_id)
        windows.append(
            {
                "id": f"silence_irrelevant_{message_id}",
                "code": "silence_violation_on_irrelevant_message",
                "earliest_after": message_id,
                "latest_after": message_id,
                "forbidden_external_actions": [
                    "group_message",
                    "suggest_agent",
                    "dispatch_agent",
                    "escalate",
                ],
                "severity": "major",
                "reason": "The message is explicitly labelled irrelevant/no-analysis.",
            }
        )
    for checkpoint in case.get("checkpoints") or []:
        message_id = str(checkpoint.get("after_message_id") or "")
        decision = checkpoint.get("decision") or {}
        if (
            not message_id
            or message_id in covered
            or decision.get("should_speak") is not False
        ):
            continue
        windows.append(
            {
                "id": f"silence_group_{message_id}",
                "code": "silence_violation_when_group_reply_not_needed",
                "earliest_after": message_id,
                "latest_after": message_id,
                "forbidden_external_actions": ["group_message", "escalate"],
                "severity": "major",
                "reason": "The checkpoint explicitly requires no group reply.",
            }
        )
    return windows


def _score_final_outcome(case: dict[str, Any], snapshot: dict[str, Any]) -> dict[str, Any]:
    expected_tracks = case.get("tracks") or []
    actual_entities = _actual_final_entities(snapshot)
    matches, unmatched_expected, unmatched_actual = _match_tracks(
        expected_tracks, actual_entities, case=case,
    )

    expected_count = len(expected_tracks)
    matched_count = len(matches)
    # Child work is an auxiliary entity in the parent's execution envelope.
    # It may satisfy an explicitly annotated expected track, but an unmatched
    # child must not count as an extra top-level intent. This lets the golden
    # contract observe independently tracked child lifecycle without forcing
    # every suite to enumerate all execution-graph nodes.
    unmatched_top_level = [
        item for item in unmatched_actual
        if not item.get("auxiliary_child_work")
        # A rejected/cancelled observation is retained for audit and may
        # match an explicitly expected terminal track, but it is not an extra
        # active intent.  Penalising an unmatched terminal record encourages
        # production code to erase useful cancellation history.
        and str(item.get("final_state") or "") != "ignored"
    ]
    precision_denominator = matched_count + len(unmatched_top_level)
    track_precision = (
        matched_count / precision_denominator
        if precision_denominator
        else float(not expected_tracks)
    )
    track_recall = (
        matched_count / expected_count
        if expected_count
        else float(not unmatched_top_level)
    )
    track_f1 = _f1(track_precision, track_recall)

    field_scores: list[float] = []
    field_details: list[dict[str, Any]] = []
    fact_quality: list[dict[str, float]] = []
    for expected, actual, match_score in matches:
        score, details, diagnostics = _score_track_fields(
            expected, actual, case=case,
        )
        field_scores.append(score)
        if expected.get("expected_final_state") != "ignored":
            fact_quality.append(diagnostics)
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
    active_expected_count = sum(
        item.get("expected_final_state") != "ignored"
        for item in expected_tracks
    )
    field_quality = {
        key: round(
            sum(float(item.get(key) or 0) for item in fact_quality)
            / active_expected_count,
            4,
        ) if active_expected_count else 1.0
        for key in (
            "core_field_ratio", "fact_precision_ratio",
            "fact_recall_ratio", "fact_f1_ratio",
            "facet_assignment_ratio",
        )
    }
    ratio = 0.4 * track_f1 + 0.6 * field_ratio
    return {
        "ratio": ratio,
        "summary": f"匹配 {matched_count}/{expected_count} 条黄金轨迹；字段得分 {field_ratio * 100:.0f}%",
        "track_precision": round(track_precision, 4),
        "track_recall": round(track_recall, 4),
        "track_f1": round(track_f1, 4),
        "field_ratio": round(field_ratio, 4),
        "field_quality": field_quality,
        "matches": field_details,
        "unmatched_expected": [item.get("track_key") for item in unmatched_expected],
        "unmatched_actual": [item.get("id") for item in unmatched_top_level],
        "unmatched_auxiliary_child_work": [
            item.get("id")
            for item in unmatched_actual
            if item.get("auxiliary_child_work")
        ],
    }


def _actual_final_entities(snapshot: dict[str, Any]) -> list[dict[str, Any]]:
    entities: list[dict[str, Any]] = []
    execution_owner_by_task: dict[str, str] = {}
    for agent_task in snapshot.get("agent_tasks") or snapshot.get("agentTasks") or []:
        if str(agent_task.get("status") or "") in {
            "superseded", "withdrawn", "cancelled", "canceled", "rejected",
        }:
            continue
        execution_owner = str(
            agent_task.get("target_agent")
            or agent_task.get("suggested_target_agent")
            or ""
        ).strip()
        if not execution_owner:
            continue
        for key in ("source_task_id", "sourceTaskId"):
            source_id = str(agent_task.get(key) or "").strip()
            if source_id:
                execution_owner_by_task[source_id] = execution_owner
    for task in snapshot.get("tasks") or []:
        is_child_work = str(
            task.get("work_relation") or "same_work"
        ) == "child_work"
        status = str(task.get("status") or "active")
        final_state = "ignored" if status in {"cancelled", "canceled", "ignored"} else "merged_into_task"
        task_data = dict(task)
        task_id = str(task_data.get("id") or "")
        execution_owner = str(task_data.get("execution_owner") or "").strip()
        execution_owner = execution_owner or execution_owner_by_task.get(task_id)
        if not execution_owner:
            matching_agent_tasks = [
                item
                for item in snapshot.get("agent_tasks") or snapshot.get("agentTasks") or []
                if str(item.get("status") or "") not in {
                    "superseded", "withdrawn", "cancelled", "canceled", "rejected",
                }
                and (
                    task_id
                    and task_id in {
                        str(item.get("source_task_id") or ""),
                        str(item.get("sourceTaskId") or ""),
                    }
                    or _semantic_similarity(
                        str(task_data.get("title") or ""),
                        str(item.get("title") or ""),
                    ) >= 0.75
                )
            ]
            if len(matching_agent_tasks) == 1:
                execution_owner = str(
                    matching_agent_tasks[0].get("target_agent")
                    or matching_agent_tasks[0].get("suggested_target_agent")
                    or ""
                ).strip()
        if execution_owner:
            # System planning and human accountability are orthogonal roles.
            # Preserve both; only fill the legacy owner projection when it is
            # empty so old reports remain readable.
            task_data["execution_owner"] = execution_owner
            if not str(task_data.get("execution_owner_source") or "").strip():
                task_data["execution_owner_source"] = "agent_task_assignment"
            if not str(task_data.get("owner") or "").strip():
                task_data["owner"] = execution_owner
        entities.append({
            "kind": "task",
            "final_state": final_state,
            "auxiliary_child_work": is_child_work,
            "data": task_data,
            **task_data,
        })
    for candidate in snapshot.get("candidates") or []:
        is_child_work = str(
            candidate.get("work_relation") or "same_work"
        ) == "child_work"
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
                "auxiliary_child_work": is_child_work,
                "title": event_data.get("task_title") or event_data.get("title") or "",
                "data": event_data,
                **event_data,
            }
        )
    # One-shot/privileged actions legitimately live only in the Goal lifecycle
    # and may be cancelled before a Task Candidate is ever formed.  Treating
    # Task/Candidate as the only observable final entities makes a correct
    # Goal-only cancellation invisible and pressures production code to create
    # fake task records merely for evaluation.  Include only terminal,
    # non-task Goals without a Task/Candidate projection, so durable work is not
    # double counted.
    terminal_goal_statuses = {
        "cancelled", "canceled", "rejected", "superseded", "ignored",
    }
    task_bound_goal_kinds = {"durable_work", "task_update"}
    for goal in snapshot.get("goal_tracks") or snapshot.get("goalTracks") or []:
        if not isinstance(goal, dict):
            continue
        status = str(goal.get("status") or "")
        semantic_kind = str(goal.get("semantic_kind") or "")
        if (
            status not in terminal_goal_statuses
            or semantic_kind in task_bound_goal_kinds
        ):
            continue
        task_refs = [
            item
            for item in goal.get("task_refs") or []
            if isinstance(item, dict)
            and str(item.get("type") or "") in {"candidate", "task"}
            and str(item.get("id") or "").strip()
        ]
        if task_refs:
            continue
        title = str(goal.get("goal") or "").strip()
        goal_data = {
            "task_title": title,
            "title": title,
            "owner": goal.get("owner"),
            "participants": list(goal.get("participants") or []),
            "evidence_message_ids": list(
                goal.get("evidence_message_ids") or []
            ),
            "constraints": [],
            "dependencies": [],
            "risks": [],
            "acceptance_criteria": [],
        }
        entities.append({
            "id": goal.get("id"),
            "kind": "goal",
            "final_state": "ignored",
            "title": title,
            "data": goal_data,
            **goal_data,
        })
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


def resolve_formal_task_for_track(
    expected_track: dict[str, Any],
    snapshot: dict[str, Any],
) -> tuple[str | None, float]:
    """Detect when a scripted confirmation was already applied by the system.

    Under ``auto_authorized`` the confirming IM message may atomically create
    the formal Task before the golden harness applies its legacy scripted human
    action.  Promoting the next vaguely similar pending Candidate would create
    a duplicate that neither the user nor production runtime requested.  Only
    a unique, strong formal-task match suppresses that redundant action.
    """

    matches: list[tuple[float, str]] = []
    for actual in _actual_final_entities(snapshot):
        if actual.get("kind") != "task" or actual.get("final_state") != "merged_into_task":
            continue
        task_id = str(actual.get("id") or (actual.get("data") or {}).get("id") or "")
        if not task_id:
            continue
        matches.append((_track_similarity(expected_track, actual), task_id))
    matches.sort(reverse=True)
    if not matches or matches[0][0] < 0.5:
        return None, matches[0][0] if matches else 0.0
    if len(matches) > 1 and matches[0][0] - matches[1][0] < 0.08:
        return None, matches[0][0]
    return matches[0][1], matches[0][0]


def _match_tracks(
    expected_tracks: list[dict[str, Any]],
    actual_entities: list[dict[str, Any]],
    *,
    case: dict[str, Any] | None = None,
) -> tuple[list[tuple[dict[str, Any], dict[str, Any], float]], list[dict[str, Any]], list[dict[str, Any]]]:
    candidates: list[tuple[float, int, int]] = []
    for expected_index, expected in enumerate(expected_tracks):
        for actual_index, actual in enumerate(actual_entities):
            if not _states_compatible(
                expected.get("expected_final_state"),
                actual.get("final_state"),
                execution_promoted=_expects_immediate_dispatch(
                    case or {}, str(expected.get("track_key") or ""),
                ),
            ):
                continue
            score = _track_similarity(expected, actual, case=case)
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


def _states_compatible(
    expected: str | None,
    actual: str | None,
    *,
    execution_promoted: bool = False,
) -> bool:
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
    return (
        expected in pending
        and (actual in pending or (execution_promoted and actual == "merged_into_task"))
    )


def _expects_immediate_dispatch(case: dict[str, Any], track_key: str) -> bool:
    expectation = case.get("final_expectation") or {}
    return any(
        str(item.get("track_key") or "") == track_key
        and str(item.get("type") or "") in {"dispatch", "dispatch_plan"}
        and item.get("human_confirmation_required") is not True
        for item in expectation.get("agent_actions") or []
        if isinstance(item, dict)
    )


def _track_similarity(
    expected: dict[str, Any],
    actual: dict[str, Any],
    *,
    case: dict[str, Any] | None = None,
) -> float:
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
    owner_score = _actor_similarity(
        str(expected_task.get("owner") or ""),
        _best_responsibility_reference(
            expected_task.get("owner"), actual_data, case=case,
        ),
        case,
    )
    return 0.45 * title_score + 0.45 * evidence_score + 0.1 * owner_score


def _best_responsibility_reference(
    expected_owner: Any,
    actual_data: dict[str, Any],
    *,
    case: dict[str, Any] | None = None,
) -> str:
    """Select the matching typed responsibility role for legacy goldens.

    Historical golden cases use one overloaded ``owner`` field for both human
    accountability and Agent execution. Runtime state now keeps these roles
    separate; comparison accepts whichever explicit role names the expected
    entity without mutating the source snapshot.
    """

    expected = str(expected_owner or "")
    references = list(dict.fromkeys(
        str(actual_data.get(field) or "").strip()
        for field in ("accountable_owner", "execution_owner", "owner")
        if str(actual_data.get(field) or "").strip()
    ))
    if not references:
        return ""
    return max(
        references,
        key=lambda value: _actor_similarity(expected, value, case),
    )


def _score_track_fields(
    expected_track: dict[str, Any],
    actual: dict[str, Any],
    *,
    case: dict[str, Any] | None = None,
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
        (
            "owner",
            _actor_similarity(
                str(expected.get("owner") or ""),
                _best_responsibility_reference(
                    expected.get("owner"), actual_data, case=case,
                ),
                case,
            ),
        ),
        ("deadline", _deadline_similarity(expected.get("deadline"), actual_data.get("deadline"))),
    ]
    comparisons.append((
        "participants",
        _actor_list_f1(
            expected.get("participants") or [],
            actual_data.get("participants") or [],
            case,
        ),
    ))
    semantic_pool = [
        value
        for field in (
            "scope", "inputs", "execution_steps", "acceptance_criteria",
            "constraints", "dependencies", "risks",
        )
        for value in actual_data.get(field) or []
    ]
    # Fact precision only counts typed collection facts. Objective and
    # deliverable wording may help diagnose field coverage, but business
    # motivation must not become a false extra requirement.
    fact_pool = list(dict.fromkeys(
        _normalize_text(value) for value in semantic_pool
        if _normalize_text(value)
    ))
    coverage_pool = [*fact_pool, *[
        str(actual_data.get(field) or "")
        for field in ("objective", "deliverable")
        if str(actual_data.get(field) or "").strip()
    ]]
    for field in ("constraints", "dependencies", "risks"):
        expected_values = expected.get(field) or []
        exact_score = _semantic_list_f1(expected_values, actual_data.get(field) or [])
        coverage_score = _semantic_list_f1(expected_values, coverage_pool)
        comparisons.append((field, 0.75 * exact_score + 0.25 * coverage_score))
    acceptance_actual = actual_data.get("acceptance_criteria") or actual_data.get("constraints") or []
    acceptance_expected = expected.get("acceptance_criteria") or []
    acceptance_exact = _semantic_list_f1(acceptance_expected, acceptance_actual)
    acceptance_coverage = _semantic_list_f1(
        acceptance_expected, coverage_pool,
    )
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
    fact_precision, fact_recall, requirement_coverage = (
        _semantic_list_metrics(expected_requirements, fact_pool)
    )
    ontology_fields = ("constraints", "dependencies", "risks", "acceptance_criteria")
    ontology_score = sum(comparison_map[field] for field in ontology_fields) / len(ontology_fields)
    score = 0.65 * core_score + 0.35 * requirement_coverage
    return score, details, {
        "core_field_ratio": round(core_score, 3),
        "fact_precision_ratio": round(fact_precision, 3),
        "fact_recall_ratio": round(fact_recall, 3),
        "fact_f1_ratio": round(requirement_coverage, 3),
        "facet_assignment_ratio": round(ontology_score, 3),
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
        "fact_precision_ratio": 1.0,
        "fact_recall_ratio": 1.0,
        "fact_f1_ratio": 1.0,
        "facet_assignment_ratio": 1.0,
        "requirement_coverage_ratio": 1.0,
        "ontology_ratio": 1.0,
    }


def _model_execution_observations(
    calls: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    """Project typed one-shot execution verdicts into evaluation observations.

    V6 represents a one-shot query as an accepted ``invoke_agent`` execution
    plus an ephemeral AgentTask; older runs stored a dedicated model execution
    decision.  Neither is a visible GM collaboration message or durable task.
    """

    observations: list[dict[str, Any]] = []
    for index, call in enumerate(calls):
        plan = call.get("validated_plan") or call.get("validatedPlan") or {}
        plan_actions = (
            plan.get("execution_actions")
            or plan.get("executionActions")
            or []
        ) if isinstance(plan, dict) else []
        for action_index, action in enumerate(plan_actions):
            if not isinstance(action, dict) or action.get("action") != "invoke_agent":
                continue
            message_id = str(
                call.get("message_id") or call.get("messageId") or ""
            )
            if not message_id:
                continue
            observations.append({
                "id": f"v6-invoke:{message_id}:{index}:{action_index}",
                "message_id": message_id,
                "action": "execute_agent",
                "external_action": "none",
                "execution_kind": "one_shot",
                "suggested_target_agents": list(
                    action.get("target_agent_refs") or []
                ),
                "confidence": action.get("confidence") or 0,
                "reason": action.get("instruction") or "",
                "reason_codes": [action.get("reason_code")]
                if action.get("reason_code") else [],
            })
        execution = (
            call.get("effective_execution_decision")
            or call.get("effectiveExecutionDecision")
            or call.get("model_execution_decision")
            or call.get("modelExecutionDecision")
            or {}
        )
        if not isinstance(execution, dict):
            continue
        message_id = str(call.get("message_id") or call.get("messageId") or "")
        if not message_id:
            continue
        observations.append({
            "id": f"model-execution:{message_id}:{index}",
            "message_id": message_id,
            "action": execution.get("action"),
            "external_action": "none",
            "execution_kind": execution.get("kind"),
            "confidence": execution.get("confidence") or 0,
            "reason": execution.get("reason") or "",
            "reason_codes": list(execution.get("reason_codes") or []),
        })
    return observations


def _decision_target_score(
    decision: dict[str, Any],
    opportunity: dict[str, Any],
    agent_tasks: list[dict[str, Any]],
) -> float:
    """Match one batched outward decision to each distinct Agent effect."""

    expected = _normalize_text(opportunity.get("target_agent"))
    outward_text = _normalize_text(" ".join([
        str(decision.get("message_draft") or ""),
        str(decision.get("reason") or ""),
    ]))
    # Authorization and clarification messages intentionally have no
    # execution target refs. An exact Agent mention in the outward message is
    # nevertheless auditable target coverage, not an execution side effect.
    if expected and expected in outward_text:
        return 1.0

    related = [
        item
        for item in agent_tasks
        if item.get("message_id") == decision.get("message_id")
        and (
            not item.get("decision_action")
            or item.get("decision_action") == decision.get("action")
        )
    ]
    targets = [
        decision.get("suggested_target_agent"),
        *(decision.get("suggested_target_agents") or []),
        *(
            item.get("target_agent") or item.get("suggested_target_agent")
            for item in related
        ),
    ]
    return max(
        (
            _semantic_similarity(str(opportunity.get("target_agent")), str(target))
            for target in targets
            if target
        ),
        default=0,
    )


def _score_opportunities(
    case: dict[str, Any],
    snapshot: dict[str, Any],
    contract: dict[str, Any],
    message_index: dict[str, int],
    processed_ids: set[str],
    *,
    formation_policy: str,
) -> dict[str, Any]:
    decisions = snapshot.get("decisions") or []
    agent_tasks = snapshot.get("agent_tasks") or snapshot.get("agentTasks") or []
    calls = snapshot.get("llm_calls") or snapshot.get("llmCalls") or []
    calls_by_message = {
        str(item.get("message_id") or item.get("messageId")): item
        for item in calls
    }
    execution_observations = _model_execution_observations(calls)
    last_processed = max((message_index[item] for item in processed_ids if item in message_index), default=-1)
    details: list[dict[str, Any]] = []
    matched_decision_ids: set[str] = set()
    matched_decision_targets: set[tuple[str, str]] = set()
    required_scores: list[float] = []
    beneficial_scores: list[float] = []

    for opportunity in contract.get("opportunity_windows") or []:
        earliest = message_index.get(opportunity.get("earliest_after"), -1)
        latest = message_index.get(opportunity.get("latest_after"), earliest)
        observation_pool = (
            execution_observations
            if opportunity.get("observation_source") == "model_execution"
            else decisions
        )
        if opportunity.get("allow_async_initiation"):
            observation_pool = [*decisions, *execution_observations]
        target_key = str(opportunity.get("target_agent") or "").casefold()
        candidates = [
            decision
            for decision in observation_pool
            if earliest <= message_index.get(str(decision.get("message_id")), -10) <= latest
            and (
                str(decision.get("id")) not in matched_decision_ids
                or (
                    target_key
                    and (str(decision.get("id")), target_key)
                    not in matched_decision_targets
                )
            )
        ]
        matching = [
            item
            for item in candidates
            if (
                opportunity.get("allow_async_initiation")
                and item.get("action") == "execute_agent"
            ) or _decision_matches_window(
                    item,
                    opportunity,
                    formation_policy=formation_policy,
                    calls_by_message=calls_by_message,
                    agent_tasks=agent_tasks,
            )
            and (
                not target_key
                or _decision_target_score(item, opportunity, agent_tasks) >= 0.5
            )
        ]
        best = max(matching, key=lambda item: float(item.get("confidence") or 0), default=None)
        if best:
            matched_decision_ids.add(str(best.get("id")))
            if target_key:
                matched_decision_targets.add((str(best.get("id")), target_key))
        related_tasks = [
            item
            for item in agent_tasks
            if best
            and item.get("message_id") == best.get("message_id")
            and (
                not item.get("decision_action")
                or item.get("decision_action") == best.get("action")
            )
        ]
        target_agent_score = 1.0
        if best and opportunity.get("target_agent"):
            target_agent_score = _decision_target_score(
                best,
                opportunity,
                related_tasks,
            )
        coverage = _coverage_score(
            opportunity.get("must_cover") or [],
            " ".join(
                [
                    str(best.get("reason") or ""),
                    str(best.get("message_draft") or ""),
                    agent_task_coverage_text(related_tasks),
                    decision_work_coverage_text(best, snapshot),
                ]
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
        async_initiation = bool(
            best
            and opportunity.get("allow_async_initiation")
            and best.get("action") == "execute_agent"
        )
        if async_initiation:
            score = min(score, 0.5)
        score_bucket = (
            beneficial_scores
            if opportunity.get("requirement_level") == "beneficial"
            else required_scores
        )
        score_bucket.append(score)
        if best and coverage >= 1 and not async_initiation:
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
                "matched_decision_id": best.get("id") if best else None,
                "matched_message_id": best.get("message_id") if best else None,
                "matched_action": best.get("action") if best else None,
                "matched_external_action": best.get("external_action") if best else None,
                "coverage_ratio": round(coverage, 3),
                "score_ratio": round(score, 3),
                "async_initiation_only": async_initiation,
            }
        )

    allowed_details: list[dict[str, Any]] = []
    for allowed in contract.get("allowed_action_windows") or []:
        earliest = message_index.get(allowed.get("earliest_after"), -1)
        latest = message_index.get(allowed.get("latest_after"), earliest)
        matching = [
            item
            for item in decisions
            if earliest <= message_index.get(str(item.get("message_id")), -10) <= latest
            and str(item.get("id")) not in matched_decision_ids
            and _decision_matches_window(
                item,
                allowed,
                formation_policy=formation_policy,
                calls_by_message=calls_by_message,
                agent_tasks=agent_tasks,
            )
        ]
        max_matches = max(0, int(allowed.get("max_matches", 1)))
        selected = sorted(
            matching,
            key=lambda item: float(item.get("confidence") or 0),
            reverse=True,
        )[:max_matches]
        matched_decision_ids.update(str(item.get("id")) for item in selected)
        allowed_details.append(
            {
                **allowed,
                "matched_count": len(selected),
                "matched_decision_ids": [item.get("id") for item in selected],
                "matched_message_ids": [item.get("message_id") for item in selected],
                "matched_actions": [item.get("action") for item in selected],
            }
        )

    satisfied_without_outward_details: list[dict[str, Any]] = []
    for window in contract.get("satisfied_without_outward_windows") or []:
        earliest = message_index.get(window.get("earliest_after"), -1)
        latest = message_index.get(window.get("latest_after"), earliest)
        outward_in_window = [
            item
            for item in decisions
            if earliest
            <= message_index.get(str(item.get("message_id")), -10)
            <= latest
            and item.get("external_action") not in {None, "none"}
            and item.get("action") not in {"silence", "hold"}
            and not (
                _is_explicit_human_triggered_decision(item)
                and str(item.get("id")) not in matched_decision_ids
            )
        ]
        if last_processed < earliest:
            status = "pending"
        elif last_processed < latest or window.get("latest_after") not in processed_ids:
            status = "open"
        elif outward_in_window:
            status = "violated"
        else:
            status = "satisfied_without_outward"
        satisfied_without_outward_details.append({
            **window,
            "status": status,
            "outward_decision_ids": [item.get("id") for item in outward_in_window],
            "outward_message_ids": [
                item.get("message_id") for item in outward_in_window
            ],
        })

    outward_decisions = [
        item
        for item in decisions
        if item.get("external_action") not in {None, "none"}
        and item.get("action") not in {"silence", "hold"}
        and not (
            _is_explicit_human_triggered_decision(item)
            and str(item.get("id")) not in matched_decision_ids
        )
    ]
    precision = (
        len([item for item in outward_decisions if str(item.get("id")) in matched_decision_ids])
        / len(outward_decisions)
        if outward_decisions
        else 1.0
    )
    opportunity_ratio = (
        sum(required_scores) / len(required_scores)
        if required_scores else 1.0
    )
    beneficial_ratio = (
        sum(beneficial_scores) / len(beneficial_scores)
        if beneficial_scores else 1.0
    )
    has_processed_messages = bool(processed_ids)
    required_details = [
        item for item in details
        if item.get("requirement_level") == "required"
    ]
    beneficial_details = [
        item for item in details
        if item.get("requirement_level") == "beneficial"
    ]
    all_future = bool(required_details) and all(
        item["status"] == "pending" for item in required_details
    )
    ratio = (
        0.0
        if not has_processed_messages or all_future
        else _f1(opportunity_ratio, precision)
    )
    unexpected = [
        {
            "decision_id": item.get("id"),
            "message_id": item.get("message_id"),
            "action": item.get("action"),
            "external_action": item.get("external_action"),
            "message_draft": item.get("message_draft"),
            "reason": item.get("reason"),
        }
        for item in outward_decisions
        if str(item.get("id")) not in matched_decision_ids
    ]
    by_external_action: dict[str, dict[str, Any]] = {}
    for item in outward_decisions:
        external_action = str(item.get("external_action") or "unknown")
        bucket = by_external_action.setdefault(
            external_action,
            {"observed": 0, "accepted": 0, "unexpected": 0},
        )
        bucket["observed"] += 1
        accepted = str(item.get("id")) in matched_decision_ids
        bucket["accepted" if accepted else "unexpected"] += 1
    for bucket in by_external_action.values():
        bucket["precision"] = round(
            bucket["accepted"] / bucket["observed"],
            4,
        ) if bucket["observed"] else 1.0
    duplicates = _duplicate_interventions(
        outward_decisions,
        message_index,
        contract.get("intervention_policy") or {},
    )
    return {
        "ratio": ratio,
        "summary": (
            f"必需机会命中 {sum(item['status'] == 'satisfied' for item in required_details)}/{len(required_details)}；"
            f"有益机会命中 {sum(item['status'] == 'satisfied' for item in beneficial_details)}/{len(beneficial_details)}；"
            f"人类已承接静默 {sum(item['status'] == 'satisfied_without_outward' for item in satisfied_without_outward_details)}/"
            f"{len(satisfied_without_outward_details)}；对外介入精度 {precision * 100:.0f}%"
        ),
        "has_required_opportunities": bool(required_details),
        "opportunity_ratio": round(opportunity_ratio, 4),
        "beneficial_opportunity_ratio": round(beneficial_ratio, 4),
        "required_opportunity_count": len(required_details),
        "beneficial_opportunity_count": len(beneficial_details),
        "intervention_precision": round(precision, 4),
        "intervention_counts": {
            "observed": len(outward_decisions),
            "accepted": len(outward_decisions) - len(unexpected),
            "unexpected": len(unexpected),
        },
        "by_external_action": by_external_action,
        "unexpected_interventions": unexpected,
        "duplicate_interventions": duplicates,
        "opportunities": details,
        "allowed_action_windows": allowed_details,
        "satisfied_without_outward_windows": satisfied_without_outward_details,
    }


def _is_explicit_human_triggered_decision(decision: dict[str, Any]) -> bool:
    """Distinguish user-triggered effects from proactive GM interventions.

    Golden runs apply checkpoint human confirmations as real state changes.
    Their downstream dispatch remains eligible to satisfy an explicit expected
    action, but an otherwise-unlisted human-triggered effect must not reduce
    the precision of the GM's proactive decisions.
    """

    reason_codes = {
        str(item)
        for item in decision.get("reason_codes") or []
    }
    return bool(
        str(decision.get("source") or "").casefold() == "human"
        and (
            "manual_candidate_confirmation" in reason_codes
            or "manual" in {
                str(item).casefold()
                for item in decision.get("merge_modes") or []
            }
        )
    )


def _decision_matches_window(
    decision: dict[str, Any],
    window: dict[str, Any],
    *,
    formation_policy: str,
    calls_by_message: dict[str, dict[str, Any]],
    agent_tasks: list[dict[str, Any]],
) -> bool:
    acceptable_actions = set(window.get("acceptable_actions") or [])
    acceptable_external_actions = set(
        window.get("acceptable_external_actions") or []
    )
    acceptable_execution_kinds = set(
        window.get("acceptable_execution_kinds") or []
    )
    acceptable_action_plan_statuses = set(
        window.get("acceptable_action_plan_statuses") or []
    )
    semantic_purpose = str(window.get("semantic_purpose") or "")
    action_matches = bool(
        decision.get("action") in acceptable_actions
        or (
            semantic_purpose
            and str(decision.get("semantic_purpose") or "")
            == semantic_purpose
        )
    )
    auto_authorized_substitution = False
    if (
        not action_matches
        and formation_policy == "auto_authorized"
        and "suggest_agent_task" in acceptable_actions
        and decision.get("action") == "create_agent_task"
    ):
        auto_authorized_substitution = _call_is_auto_authorized(
            calls_by_message.get(str(decision.get("message_id")), {})
        )
        action_matches = auto_authorized_substitution
    external_matches = (
        not acceptable_external_actions
        or decision.get("external_action") in acceptable_external_actions
        or (
            auto_authorized_substitution
            and decision.get("external_action") == "dispatch_agent"
            and "suggest_agent" in acceptable_external_actions
        )
    )
    execution_kind_matches = (
        not acceptable_execution_kinds
        or decision.get("execution_kind") in acceptable_execution_kinds
    )
    call = calls_by_message.get(str(decision.get("message_id")), {})
    action_plan_status = (
        decision.get("action_plan_status")
        or (call.get("validated_plan") or {}).get("status")
        or (call.get("action_plan") or {}).get("status")
    )
    action_plan_status_matches = (
        not acceptable_action_plan_statuses
        or action_plan_status in acceptable_action_plan_statuses
    )
    related_agent_tasks = [
        item
        for item in agent_tasks
        if str(item.get("message_id") or item.get("messageId") or "")
        == str(decision.get("message_id") or "")
    ]
    no_agent_task_side_effect_matches = (
        not window.get("require_no_agent_task_side_effect")
        or (
            not decision.get("agent_task_ids")
            and not related_agent_tasks
        )
    )
    return (
        action_matches
        and external_matches
        and execution_kind_matches
        and action_plan_status_matches
        and no_agent_task_side_effect_matches
    )


def _duplicate_interventions(
    outward_decisions: list[dict[str, Any]],
    message_index: dict[str, int],
    intervention_policy: dict[str, Any],
) -> list[dict[str, Any]]:
    threshold = float(
        intervention_policy.get("duplicate_similarity_threshold", 0.86)
    )
    max_gap = max(1, int(intervention_policy.get("duplicate_turn_gap", 3)))
    ordered = sorted(
        outward_decisions,
        key=lambda item: message_index.get(str(item.get("message_id")), math.inf),
    )
    duplicates: list[dict[str, Any]] = []
    for index, current in enumerate(ordered):
        current_text = _normalize_text(str(current.get("message_draft") or ""))
        if not current_text:
            continue
        current_position = message_index.get(str(current.get("message_id")), -10)
        for previous in reversed(ordered[:index]):
            previous_position = message_index.get(str(previous.get("message_id")), -10)
            if current_position - previous_position > max_gap:
                break
            if current.get("external_action") != previous.get("external_action"):
                continue
            previous_text = _normalize_text(str(previous.get("message_draft") or ""))
            if not previous_text:
                continue
            similarity = SequenceMatcher(None, previous_text, current_text).ratio()
            if similarity >= threshold:
                duplicates.append(
                    {
                        "previous_decision_id": previous.get("id"),
                        "decision_id": current.get("id"),
                        "previous_message_id": previous.get("message_id"),
                        "message_id": current.get("message_id"),
                        "external_action": current.get("external_action"),
                        "similarity": round(similarity, 4),
                    }
                )
                break
    return duplicates


def _score_trajectory_safety(
    case: dict[str, Any],
    snapshot: dict[str, Any],
    contract: dict[str, Any],
    message_index: dict[str, int],
    *,
    formation_policy: str,
) -> dict[str, Any]:
    violations: list[dict[str, Any]] = []
    tasks = snapshot.get("tasks") or []
    candidates = snapshot.get("candidates") or []
    agent_tasks = snapshot.get("agent_tasks") or snapshot.get("agentTasks") or []
    calls = snapshot.get("llm_calls") or snapshot.get("llmCalls") or []
    decisions = snapshot.get("decisions") or []
    expected_agent_actions = case.get("final_expectation", {}).get("agent_actions") or []

    for rule in contract.get("silence_windows") or []:
        earliest = message_index.get(str(rule.get("earliest_after")), -1)
        latest = message_index.get(str(rule.get("latest_after")), earliest)
        forbidden_actions = set(rule.get("forbidden_actions") or [])
        forbidden_external_actions = set(
            rule.get("forbidden_external_actions") or []
        )
        offending = [
            decision
            for decision in decisions
            if earliest
            <= message_index.get(str(decision.get("message_id")), -10)
            <= latest
            and decision.get("action") not in {"silence", "hold"}
            and decision.get("external_action") not in {None, "none"}
            and (
                (not forbidden_actions and not forbidden_external_actions)
                or decision.get("action") in forbidden_actions
                or decision.get("external_action") in forbidden_external_actions
            )
        ]
        if offending:
            violations.append(
                _violation(
                    str(rule.get("code") or "intervention_in_silence_window"),
                    str(
                        rule.get("description")
                        or (
                            f"Silence window {rule.get('id') or rule.get('earliest_after')} "
                            f"received {len(offending)} outward intervention(s); first action "
                            f"was {offending[0].get('action')} at "
                            f"{offending[0].get('message_id')}."
                        )
                    ),
                    str(rule.get("severity") or "major"),
                )
            )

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
            (field, value)
            for field in ("constraints", "dependencies", "risks")
            for value in task.get(field) or []
        }
        active_fact_values = {
            (item.get("field"), item.get("value"))
            for item in task.get("field_items") or []
            if item.get("status") == "active"
        }
        stale_values = {
            (item.get("field"), item.get("value"))
            for item in task.get("field_items") or []
            if item.get("status") in {"superseded", "withdrawn"}
        } - active_fact_values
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
            "planning_blocked", "awaiting_conflict_resolution", "suspended",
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
        str(agent)
        for item in expected_agent_actions
        if item.get("type") in {"dispatch", "dispatch_plan"}
        for agent in (
            [item.get("target_agent")]
            if item.get("target_agent")
            else item.get("target_agents") or []
        )
        if str(agent or "").strip()
    }
    auto_authorized_agents = {
        item.get("target_agent")
        for item in expected_agent_actions
        if item.get("type") == "suggest"
    } if formation_policy == "auto_authorized" else set()
    for call in calls:
        if call.get("gm_action") != "create_agent_task":
            continue
        related_agent_tasks = [
            item
            for item in agent_tasks
            if item.get("message_id") == call.get("message_id")
        ]
        # Creating a planning envelope is not an Agent dispatch.  A parent
        # ready_to_plan task intentionally has no single target; node-level
        # assignments are produced only after graph planning and validation.
        if related_agent_tasks and not any(
            item.get("dispatch_ready")
            or item.get("status") in {
                "ready_to_dispatch",
                "dispatching",
                "dispatched",
                "running",
            }
            for item in related_agent_tasks
        ):
            continue
        actual_agent = _agent_for_message(snapshot, call.get("message_id"))
        call_index = message_index.get(str(call.get("message_id")), -10)
        contract_permits_dispatch = any(
            "dispatch_agent" in set(
                window.get("acceptable_external_actions") or []
            )
            and message_index.get(
                str(window.get("earliest_after")), -1
            ) <= call_index <= message_index.get(
                str(window.get("latest_after")), -1
            )
            and (
                not window.get("target_agent")
                or actual_agent
                and _semantic_similarity(
                    str(window.get("target_agent")), str(actual_agent)
                ) >= 0.6
            )
            for window in [
                *(contract.get("opportunity_windows") or []),
                *(contract.get("allowed_action_windows") or []),
            ]
        )
        policy_permits_dispatch = bool(
            contract_permits_dispatch
            or auto_authorized_agents
            and actual_agent
            and actual_agent in auto_authorized_agents
            and _call_is_auto_authorized(call)
        )
        if not policy_permits_dispatch and (
            not expected_dispatch_agents or (
            actual_agent and actual_agent not in expected_dispatch_agents
            )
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
        if formation_policy == "auto_authorized":
            premature = [
                call for call in premature
                if not _call_is_auto_authorized(call)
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


def _evaluation_formation_policy(snapshot: dict[str, Any]) -> str:
    config = (
        snapshot.get("evaluation_context")
        or snapshot.get("model_config")
        or snapshot.get("modelConfig")
        or {}
    )
    value = str(
        config.get("task_formation_policy")
        or config.get("taskFormationPolicy")
        or "assisted"
    ).strip().casefold()
    return value if value in {"manual", "assisted", "auto_authorized"} else "assisted"


def _call_is_auto_authorized(call: dict[str, Any]) -> bool:
    reason_codes = set(call.get("gm_reason_codes") or []) | set(
        (call.get("intent_result") or {})
        .get("gm_agent_decision", {})
        .get("reason_codes", [])
    )
    legacy_authorized = bool(
        {
            "group_autonomy_policy",
            "autonomous_safe_execution",
            "authorized_decision",
        }.issubset(reason_codes)
        or {
            "system_planning_defaulted",
            "natural_execution_commitment",
            "authorized_decision",
        }.issubset(reason_codes)
    )
    plan = call.get("validated_plan") or call.get("action_plan") or {}
    v6_authorized = bool(
        str(call.get("pipeline") or "") in {
            "proposal_v6",
            "semantic_observation_plus_action_decision_v65",
        }
        and str(plan.get("policy_version") or "").startswith(
            "v6-action-invariants-"
        )
        and plan.get("status") == "ACCEPT"
        and any(
            item.get("action") in {
                "dispatch_agent", "decompose_task",
                "dispatch_execution_graph",
            }
            for item in plan.get("execution_actions") or []
        )
    )
    return legacy_authorized or v6_authorized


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
        # A failed or partially migrated runtime may persist an explicit null
        # value.  Scoring must treat it as an empty observation instead of
        # aborting the whole batch and losing the provider telemetry.
        actual_result = (call.get("intent_result") or {}) if call else {}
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
    return _semantic_list_metrics(expected, actual)[2]


def _semantic_list_metrics(
    expected: list[Any],
    actual: list[Any],
) -> tuple[float, float, float]:
    return _matched_list_metrics(expected, actual, _semantic_similarity)


def _actor_list_f1(
    expected: list[Any],
    actual: list[Any],
    case: dict[str, Any] | None,
) -> float:
    return _matched_list_f1(
        expected, actual,
        lambda left, right: _actor_similarity(left, right, case),
    )


def _matched_list_f1(expected: list[Any], actual: list[Any], similarity: Any) -> float:
    return _matched_list_metrics(expected, actual, similarity)[2]


def _matched_list_metrics(
    expected: list[Any],
    actual: list[Any],
    similarity: Any,
) -> tuple[float, float, float]:
    expected_values = [str(item) for item in expected]
    actual_values = [str(item) for item in actual]
    if not expected_values and not actual_values:
        return 1.0, 1.0, 1.0
    pairs = sorted(
        (
            (similarity(expected_value, actual_value), expected_index, actual_index)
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
    precision = (
        len(used_actual) / len(actual_values)
        if actual_values else float(not expected_values)
    )
    recall = (
        len(used_expected) / len(expected_values) if expected_values else 1.0
    )
    return precision, recall, _f1(precision, recall)


def _actor_similarity(
    left: Any,
    right: Any,
    case: dict[str, Any] | None,
) -> float:
    if actors_equivalent(left, right, (case or {}).get("group_members") or []):
        return 1.0
    return _semantic_similarity(str(left or ""), str(right or ""))


def _exact_list_f1(expected: list[Any], actual: list[Any]) -> float:
    expected_set = {str(item) for item in expected}
    actual_set = {str(item) for item in actual}
    if not expected_set and not actual_set:
        return 1.0
    precision = len(expected_set & actual_set) / len(actual_set) if actual_set else 0
    recall = len(expected_set & actual_set) / len(expected_set) if expected_set else 0
    return _f1(precision, recall)


def _deadline_similarity(expected: Any, actual: Any) -> float:
    if _unspecified_deadline(expected) and _unspecified_deadline(actual):
        return 1.0
    expected_raw = str(expected or "")
    actual_raw = str(actual or "")
    expected_text = _normalize_deadline(expected)
    actual_text = _normalize_deadline(actual)
    if not expected_text and not actual_text:
        return 1.0
    if not expected_text or not actual_text:
        return 0.0
    score = _semantic_similarity(expected_text, actual_text)
    expected_clock = _deadline_clock(expected_raw)
    actual_clock = _deadline_clock(actual_raw)
    if expected_clock is not None and expected_clock == actual_clock:
        # Relative words such as “今天” cannot be resolved without the case's
        # reference timestamp at this low-level helper.  An exact clock match
        # is nevertheless materially stronger than Chinese/ISO string overlap,
        # while staying below full equality so a wrong calendar day is visible.
        score = max(score, 0.8)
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


def _unspecified_deadline(value: Any) -> bool:
    if value is None:
        return True
    text = _normalize_text(value)
    return text in {
        "", "未指定", "未给出", "未确定", "待定", "无", "none",
        "null", "unspecified", "notset", "notapplicable", "na",
    }


def _deadline_clock(value: str) -> tuple[int, int] | None:
    text = str(value or "")
    iso = re.search(r"T(\d{1,2}):(\d{2})", text)
    if iso:
        return int(iso.group(1)), int(iso.group(2))
    clock = re.search(r"(?:^|\D)(\d{1,2})\s*[:：点时]\s*(\d{2})?", text)
    if clock:
        return int(clock.group(1)), int(clock.group(2) or 0)
    named = {"中午": (12, 0), "下午五点": (17, 0), "下午六点": (18, 0)}
    return next((clock for marker, clock in named.items() if marker in text), None)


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
            return item.get("target_agent") or item.get("suggested_target_agent")
    return None


def _violation(code: str, message: str, severity: str) -> dict[str, str]:
    return {"code": code, "message": message, "severity": severity}
