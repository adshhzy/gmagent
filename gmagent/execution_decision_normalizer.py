from __future__ import annotations

from typing import Any


_DIRECT_AGENT_ADDRESSING_BASES = {
    "explicit_agent_mention",
    "agent_vocative",
    "explicit_assistant_request",
    "active_agent_followup",
}

_EXECUTION_KINDS = {
    "none",
    "advice",
    "query",
    "one_shot",
    "durable",
    "scheduled",
    "task_update",
}


def normalize_model_execution_decision(
    decision: Any,
    message_acts: Any,
    *,
    repairs: list[str] | None = None,
    evidence_id: str = "unknown",
    has_task_events: bool = False,
) -> str:
    """Normalize one redundant model execution projection, fail-closed.

    Provider schemas reduce syntax drift but cannot guarantee cross-field
    meaning.  This is the single compatibility boundary shared by lightweight
    MessageAct and full Intent parsing.  It can complete an already explicit
    execution verdict or demote an unsupported one; it never upgrades ``skip``.
    The returned value is the normalized action.
    """

    if not isinstance(decision, dict):
        return "skip"
    acts = message_acts if isinstance(message_acts, list) else []
    action = str(decision.get("action") or "skip").strip()
    target = str(decision.get("request_target") or "unspecified").strip()
    basis = str(decision.get("addressing_basis") or "none").strip()
    kind = str(decision.get("kind") or "none").strip()

    if basis == "group_human_question":
        if (action, target, kind) != ("skip", "human_group", "none"):
            decision.update({
                "action": "skip",
                "request_target": "human_group",
                "kind": "none",
            })
            _record(repairs, f"normalized_group_human_execution_decision:{evidence_id}")
        action, target, kind = "skip", "human_group", "none"

    if action == "execute_agent" and kind == "advice":
        if target == "agent" and basis in _DIRECT_AGENT_ADDRESSING_BASES:
            decision["action"] = "skip"
            action = "skip"
            _record(repairs, f"demoted_execution_advice_to_control_plane:{evidence_id}")
        else:
            decision.update({
                "action": "skip",
                "request_target": "unspecified",
                "addressing_basis": "none",
                "kind": "none",
            })
            _record(repairs, f"demoted_unsubstantiated_execution_advice:{evidence_id}")
            return "skip"

    if action == "skip" and kind == "advice":
        if target == "agent" and basis in _DIRECT_AGENT_ADDRESSING_BASES:
            return "skip"
        decision.update({
            "request_target": "unspecified",
            "addressing_basis": "none",
            "kind": "none",
        })
        _record(repairs, f"cleared_unsubstantiated_execution_advice:{evidence_id}")
        return "skip"

    if action == "skip" and kind != "none":
        decision["kind"] = "none"
        kind = "none"
        _record(repairs, f"cleared_execution_kind_for_skip:{evidence_id}")

    if action != "execute_agent":
        return "skip"

    if basis not in _DIRECT_AGENT_ADDRESSING_BASES:
        decision.update({
            "action": "skip",
            "request_target": "unspecified",
            "addressing_basis": "none",
            "kind": "none",
        })
        _record(repairs, f"demoted_unsubstantiated_agent_execution:{evidence_id}")
        return "skip"

    if target != "agent":
        decision["request_target"] = "agent"
        _record(repairs, f"filled_agent_execution_target:{evidence_id}")
    # Some compatible providers copy the action vocabulary (for example
    # ``suggest_agent``) into ``kind``.  Do not guess a string alias: infer the
    # execution duration from the independently parsed MessageActs/TaskEvents,
    # which is the same evidence path used when the field is omitted.
    if kind not in _EXECUTION_KINDS or kind == "none":
        decision["kind"] = _execution_kind(acts, has_task_events=has_task_events)
        repair = (
            "replaced_invalid_agent_execution_kind"
            if kind not in _EXECUTION_KINDS
            else "inferred_agent_execution_kind"
        )
        _record(repairs, f"{repair}:{evidence_id}")
    return "execute_agent"


def _execution_kind(acts: list[Any], *, has_task_events: bool) -> str:
    semantic_kinds = {
        str(act.get("semantic_kind") or "none")
        for act in acts
        if isinstance(act, dict)
    }
    if "scheduled_action" in semantic_kinds:
        return "scheduled"
    if "task_update" in semantic_kinds:
        return "task_update"
    if has_task_events or semantic_kinds.intersection({"durable_work", "coordination"}):
        return "durable"
    if semantic_kinds.intersection({"one_shot_action", "transformation_request"}):
        return "one_shot"
    return "query"


def _record(repairs: list[str] | None, repair: str) -> None:
    if repairs is not None and repair not in repairs:
        repairs.append(repair)


__all__ = ["normalize_model_execution_decision"]
