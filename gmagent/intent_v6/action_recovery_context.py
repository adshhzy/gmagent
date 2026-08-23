from __future__ import annotations

"""Mechanical recovery affordances for rejected V6 action proposals."""

from typing import Any


_RECOVERY_OPTIONS: dict[str, tuple[str, ...]] = {
    "AGENT_DISPATCH_REQUIRES_EXECUTION_AUTHORITY": (
        "suggest_agent_task",
        "defer",
        "wait_human",
        "silence",
    ),
    "DECOMPOSITION_REQUIRES_EXECUTION_AUTHORITY": (
        "request_approval",
        "defer",
        "wait_human",
        "silence",
    ),
    "APPROVAL_REQUEST_REQUIRES_VISIBLE_INTERACTION": (
        "dispatch_if_already_authorized",
        "request_approval_with_visible_question_if_authority_missing",
        "defer",
        "wait_human",
    ),
    "GRAPH_DISPATCH_REQUIRES_APPROVAL": (
        "suggest_agent_task_with_exact_directory_targets",
        "ask_clarification",
        "request_approval",
        "defer",
        "silence",
    ),
    "USER_GRAPH_REQUIRES_GRAPH_DISPATCH": (
        "dispatch_execution_graph_preserving_user_topology",
        "suggest_agent_task_with_exact_directory_targets",
        "defer",
    ),
    "USER_DEFINED_GRAPH_REQUIRES_GRAPH_DISPATCH": (
        "dispatch_execution_graph_preserving_user_topology",
        "suggest_agent_task_with_exact_directory_targets",
        "defer",
    ),
    "USER_GUIDED_PLAN_REQUIRES_DECOMPOSITION": (
        "decompose_task_preserving_user_topology",
        "request_approval",
        "defer",
    ),
    "STOP_REQUIRES_AUTHORITY": (
        "ask_clarification",
        "request_approval",
        "defer",
        "silence",
    ),
    "EXECUTION_NOT_READY": (
        "ask_clarification",
        "defer",
        "wait_human",
        "silence",
    ),
    "AGENT_SUGGESTION_TARGET_REQUIRED": (
        "suggest_agent_task_with_exact_directory_target",
        "ask_clarification",
        "defer",
        "silence",
    ),
    "AGENT_SUGGESTION_WORK_REQUIRED": (
        "direct_answer", "invoke_agent", "defer", "silence",
    ),
}


def build_action_recovery_context(plan: Any) -> dict[str, Any]:
    rejected: list[dict[str, Any]] = []
    forbidden_repeats: list[dict[str, Any]] = []
    for verdict in plan.verdicts:
        if (
            verdict.proposal_kind not in {"interaction", "execution"}
            or verdict.verdict == "ACCEPT"
        ):
            continue
        codes = [item.code for item in verdict.violations]
        options = list(dict.fromkeys(
            option
            for code in codes
            for option in _RECOVERY_OPTIONS.get(code, ())
        ))
        rejected.append({
            "proposal_kind": verdict.proposal_kind,
            "rejected_action": verdict.action,
            "violation_codes": codes,
            "legal_alternatives_to_consider": options,
        })
        forbidden_repeats.append({
            "action": verdict.action,
            "while_violation_codes_remain": codes,
        })
    return {
        "rejected_actions": rejected,
        "forbidden_unchanged_repeats": forbidden_repeats,
        "instruction": (
            "Choose among legal alternatives by semantic value. Do not repeat "
            "a rejected action unless the immutable facts that caused its "
            "violation are different."
        ),
    }


__all__ = ["build_action_recovery_context"]
