from __future__ import annotations

"""Small data-only schemas for V6.6 collaboration timing semantics."""


def interaction_purpose_schema() -> dict:
    return {
        "type": "string",
        "enum": [
            "answer_request", "clarify_missing_information",
            "request_authority", "coordinate_blocker", "warn_risk",
            "recommend_capability", "confirm_execution",
            "preview_execution_plan",
        ],
        "description": (
            "Why this visible interaction is useful now. Agent recommendation "
            "and execution confirmation are distinct purposes."
        ),
    }


def collaboration_state_schema() -> dict:
    return {
        "type": "string",
        "enum": [
            "not_applicable", "insufficient", "provisional",
            "actionable", "human_closing", "executing",
        ],
        "description": (
            "Whether a GM action adds collaboration value now, not merely "
            "whether the work has an executor. An executing work item can "
            "still be actionable when an unresolved conflict or blocker "
            "needs GM coordination."
        ),
    }


__all__ = ["collaboration_state_schema", "interaction_purpose_schema"]
