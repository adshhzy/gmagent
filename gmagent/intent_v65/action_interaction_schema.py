from __future__ import annotations

"""Cross-field JSON-Schema constraints for visible interactions."""

from typing import Any


_PURPOSES = {
    "direct_answer": ["answer_request"],
    "ask_clarification": ["clarify_missing_information"],
    "request_authorization": ["request_authority"],
    "notify_coordination": ["coordinate_blocker"],
    "risk_reminder": ["warn_risk"],
    "suggest_agent_task": ["recommend_capability", "confirm_execution"],
    "propose_execution_plan": ["preview_execution_plan"],
}


def constrain_interaction_purposes(schema: dict[str, Any]) -> None:
    schema["allOf"] = [
        {
            "if": {
                "properties": {"action": {"const": action}},
                "required": ["action"],
            },
            "then": {"properties": {"purpose": {"enum": purposes}}},
        }
        for action, purposes in _PURPOSES.items()
    ]


__all__ = ["constrain_interaction_purposes"]
