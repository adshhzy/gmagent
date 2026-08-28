from __future__ import annotations

"""Safe single-Agent downgrade for a rejected autonomous dispatch."""

from typing import Any

from .action_schema_access import copy_interaction_variant


def requires_safe_suggestion(payload: dict[str, Any]) -> bool:
    decision = payload.get("current_action_decision") or {}
    participation = decision.get("participation") or {}
    ready = any(
        item.get("status") == "ready"
        for item in decision.get("work_readiness") or []
        if isinstance(item, dict)
    )
    confirmed = any(
        item.get("formation_signal") == "task_confirmed"
        for item in (payload.get("semantic_observation") or {}).get(
            "task_deltas", []
        )
        if isinstance(item, dict)
    )
    return bool(
        ready and confirmed and participation.get("human_coverage") == "none"
        and _rejected_targets(payload)
    )


def constrain_safe_suggestion(
    schema: dict[str, Any], payload: dict[str, Any],
) -> None:
    interaction = copy_interaction_variant(schema)
    if interaction is None:
        return
    interaction["properties"]["action"]["enum"] = ["suggest_agent_task"]
    interaction["properties"]["purpose"]["enum"] = ["confirm_execution"]
    interaction["properties"]["timing_basis"]["enum"] = [
        "mature_unowned_work",
    ]
    interaction["properties"]["source_delta_indexes"]["minItems"] = 1
    targets = _rejected_targets(payload)
    interaction["properties"]["target_agent_refs"]["minItems"] = 1
    interaction["properties"]["target_agent_refs"]["items"]["enum"] = targets
    interaction["properties"]["message_draft"] = {
        "type": "string", "minLength": 1,
    }
    schema["properties"]["interaction"] = {"anyOf": [interaction]}
    schema["properties"]["execution"]["maxItems"] = 0
    participation = schema["properties"]["participation"]["properties"]
    participation["disposition"]["enum"] = ["act_now"]
    participation["basis"]["enum"] = ["handoff_ready"]
    participation["human_coverage"]["enum"] = ["none"]


def _rejected_targets(payload: dict[str, Any]) -> list[str]:
    return list(dict.fromkeys(
        str(target)
        for verdict in payload.get("rejected_verdicts") or []
        if verdict.get("action") == "dispatch_agent"
        and any(
            item.get("code") == "AGENT_DISPATCH_REQUIRES_EXECUTION_AUTHORITY"
            for item in verdict.get("violations") or []
        )
        for target in verdict.get("resolved_agent_refs") or []
        if str(target or "").strip()
    ))


__all__ = ["constrain_safe_suggestion", "requires_safe_suggestion"]
